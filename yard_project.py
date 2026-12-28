"""Trusted local settings for a Yard runner that hosts another project."""

import argparse
import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

RESERVED = {b".git", b".yard", b".yard-runs", b".env", b".yard-runs-v1", b".yard-attempt-v1",
            b".yard-private-v1"}
TEMPLATE = b".env.example"


def reserved(leaf):
    return leaf in RESERVED or leaf.startswith(b".env.")


def approved(templates):
    """Check {raw relative path: sha256 hex} for exact .env.example paths."""
    result = {}
    for name, digest in (templates or {}).items():
        parts = name.split(b"/") if isinstance(name, bytes) else []
        if (not parts or parts[-1] != TEMPLATE or b"\0" in name
                or any(part in (b"", b".", b"..") or reserved(part) for part in parts[:-1])
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise SystemExit(f"dev: invalid environment template {name!r}")
        result[name] = digest
    return result


@dataclass(frozen=True)
class Project:
    root: Path
    git: bool
    runner: Path
    checks: list[Path]
    inputs: dict[str, Path]
    templates: dict[bytes, str]
    timeout: int
    offers: dict | None

    def capture(self, yard, store, tree):
        flags = [arg for name, digest in self.templates.items() for arg in ("--template", name, digest)]
        return yard("save", store, tree, *flags).decode().strip()


def unique(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError("duplicate project field")
        data[key] = value
    return data


def load(filename, *, needs_checks):
    """Only an explicit file outside the imported tree can select host code."""
    config = Path(filename).resolve(strict=True)
    if config.is_dir():
        config = (config / "project.json").resolve(strict=True)
    if not config.is_file() or config.stat().st_size > 65536:
        raise ValueError("expected a project file up to 64 KiB")
    data = json.loads(config.read_text(encoding="utf-8"), object_pairs_hook=unique)
    required = {"type", "runner", "checks"}
    if (not isinstance(data, dict) or not required <= data.keys()
            or data.keys() - required - {"source", "mirror", "templates", "check_timeout_seconds", "inputs", "offers"}
            or ("mirror" in data) == ("source" in data)
            or data["type"] != "yard.project.v1"):
        raise ValueError("expected yard.project.v1 with runner, checks and exactly one of source or mirror")

    def local(value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise ValueError("expected a nonempty local path")
        return (config.parent / value).resolve()

    git = "mirror" in data
    root = local(data["mirror" if git else "source"])
    runner = local(data["runner"])
    if root.is_relative_to(runner) or runner.is_relative_to(root):
        raise ValueError("keep the runner and source separate")
    if not runner.is_dir():
        raise ValueError("create a private runner directory first")
    # A vault's generation also has store/ and runs/. Never use it as a
    # mutable runner. Empty and interrupted initializations may be retried.
    for entry in runner.iterdir():
        if entry.name in ("store", "runs") and stat.S_ISDIR(entry.lstat().st_mode):
            continue
        if entry.name == "restore.json" and stat.S_ISREG(entry.lstat().st_mode):
            continue
        raise ValueError("expected an empty, initialized or restored runner directory")
    if not isinstance(data["checks"], list) or not data["checks"]:
        raise ValueError("supply at least one trusted local check")
    checks = [local(value) for value in data["checks"]]
    if len(set(checks)) != len(checks):
        raise ValueError("duplicate project checker")
    declared = data.get("inputs", {})
    if not isinstance(declared, dict) or any(
            not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,63}", key) for key in declared):
        raise ValueError("expected inputs mapping role names to files")
    inputs = {key: local(value) for key, value in declared.items()}
    for path in [config, *checks, *inputs.values()]:
        if path.is_relative_to(root) or path.is_relative_to(runner):
            raise ValueError("keep configuration, checkers and inputs outside the source and runner")
    if needs_checks:
        for path in checks:
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"missing or non-executable checker: {path}")
    templates = data.get("templates", {})
    if not isinstance(templates, dict):
        raise SystemExit("dev: templates must map paths to SHA-256 digests")
    pins = approved({os.fsencode(name): value for name, value in templates.items()})
    seconds = data.get("check_timeout_seconds", 30)
    if type(seconds) is not int or not 1 <= seconds <= 3600:
        raise ValueError("check_timeout_seconds must be an integer from 1 to 3600")
    policy = None
    if "offers" in data:
        import yard_offer

        policy = yard_offer.policy(data["offers"], local, root, runner)
    return Project(root, git, runner, checks, inputs, pins, seconds, policy)


def sync_directory(path):
    """Keep the names in a directory through a power loss. Syncing a file covers only its contents."""
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def create(args, yard, command="./dev"):
    """Prepare a local project beside the destination, then publish its profile last."""
    parser = argparse.ArgumentParser(prog=command + " create", allow_abbrev=False)
    parser.add_argument("directory", help="new private directory for this project")
    parser.add_argument("--source", required=True, help="plain folder to save as the initial input")
    parser.add_argument("--check", required=True, action="append", metavar="PROGRAM",
                        help="trusted executable outside the source (repeatable)")
    parser.add_argument("--input", default=[], action="append", metavar="NAME=PATH")
    parser.add_argument("--template", default=[], action="append", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--check-timeout-seconds", default=30, type=int)
    opts = parser.parse_args(args)

    def path(value):
        if not value:
            raise ValueError("expected a nonempty path")
        return Path(value).resolve(strict=True)

    source = path(opts.source)
    requested = Path(opts.directory)
    if not source.is_dir() or not opts.directory or os.path.lexists(requested):
        raise ValueError("expected a source directory and a new project destination")
    site = requested.parent.resolve(strict=True) / requested.name
    if site.is_relative_to(source):
        raise ValueError("choose a project destination outside the source")
    inputs = {}
    for pair in opts.input:
        name, sep, filename = pair.partition("=")
        if not sep or name in inputs:
            raise ValueError("expected distinct --input NAME=PATH pairs")
        file = path(filename)
        if not file.is_file():
            raise ValueError("expected a regular verification input")
        inputs[name] = str(file)
    templates = unique(opts.template)
    data = {"type": "yard.project.v1", "source": str(source), "runner": "runner",
            "checks": [str(path(value)) for value in opts.check], "inputs": inputs,
            "templates": templates, "check_timeout_seconds": opts.check_timeout_seconds}
    with tempfile.TemporaryDirectory(dir=site.parent, prefix=".yard-create-") as temporary:
        staging = Path(temporary)
        profile = staging / "project.json"
        with profile.open("x", encoding="utf-8") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(json.dumps(data, indent=2) + "\n")
            file.flush()
            os.fsync(file.fileno())
        (staging / "runner").mkdir(mode=0o700)
        project = load(profile, needs_checks=True)
        store = project.runner / "store"
        snapshot = project.capture(yard, store, source)
        decision = json.loads(yard("seed", store, project.runner / "runs", snapshot))
        # Only the winner of an exclusive mkdir can install this runner.
        # Never replace an existing destination, even an empty directory.
        site.mkdir(mode=0o700)
        project.runner.rename(site / "runner")
        sync_directory(site)
        os.link(profile, site / "project.json")
        sync_directory(site)
    sync_directory(site.parent)
    return {**decision, "project": str(site), "profile": str(site / "project.json")}

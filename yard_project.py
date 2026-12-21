"""Trusted local settings for a Yard runner that hosts another project."""

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from yard_git import approved


@dataclass(frozen=True)
class Project:
    mirror: Path
    runner: Path
    checks: list[Path]
    inputs: dict[str, Path]
    templates: dict[bytes, str]
    timeout: int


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
    if not config.is_file() or config.stat().st_size > 65536:
        raise ValueError("expected a project file up to 64 KiB")
    data = json.loads(config.read_text(encoding="utf-8"), object_pairs_hook=unique)
    required = {"type", "mirror", "runner", "checks"}
    if (not isinstance(data, dict) or not required <= data.keys()
            or data.keys() - required - {"templates", "check_timeout_seconds", "inputs"}
            or data["type"] != "yard.project.v1"):
        raise ValueError("expected yard.project.v1 with mirror, runner and checks")

    def local(value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise ValueError("expected a nonempty local path")
        return (config.parent / value).resolve()

    mirror = local(data["mirror"])
    runner = local(data["runner"])
    if mirror.is_relative_to(runner) or runner.is_relative_to(mirror):
        raise ValueError("keep the runner and Git mirror separate")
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
        if path.is_relative_to(mirror) or path.is_relative_to(runner):
            raise ValueError("keep configuration, checkers and inputs outside the mirror and runner")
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
    return Project(mirror, runner, checks, inputs, pins, seconds)

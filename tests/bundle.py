"""Exercise a trusted release on a separate path, outside a source checkout."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

from guides import commands, exercise, installed_guides

ROOT = Path(__file__).resolve().parents[1]
YARD = ROOT / "yard"
BINARIES = ("yard", "yard-io", "yard-recover", "yard-run")
DRIVER = {"yard-project", "yard_git.py", "yard_project.py", "yard_private.py", "yard_offer.py", "yard_doctor.py"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(tool, store, folder):
    return subprocess.check_output([tool, "save", store, folder], env={"PATH": ""}, text=True).strip()


def unpack(root, products, item):
    name = item["file"]
    assert re.fullmatch("yard-[a-zA-Z0-9_-]+[.]tar[.]gz", name), name
    path = products / name
    assert path.stat().st_size == item["bytes"] and sha(path) == item["sha256"]
    top = name.removesuffix(".tar.gz")
    with tarfile.open(path) as archive:
        entries = archive.getmembers()
        names = set()
        for member in entries:
            parts = Path(member.name).parts
            assert parts[0] == top and ".." not in parts
            assert not set(parts).intersection({".git", ".yard", ".yard-runs", "__pycache__", ".toolchain"})
            assert member.isfile() or member.isdir() or member.issym()
            assert member.uid == member.gid == member.mtime == 0
            assert member.name not in names
            names.add(member.name)
    # The full product ID was verified against the operator's input, before
    # opening either tar file. Extract only these locally trusted archives.
    subprocess.run(["tar", "-xzf", path, "-C", root], check=True)
    return root / top


def smoke(temp, binary, report):
    tools = binary / "bin"
    assert {p.name for p in tools.iterdir()} == set(BINARIES) | DRIVER
    checksums = "".join(f"{sha(tools / name)}  {name}\n" for name in BINARIES)
    assert hashlib.sha256(checksums.encode()).hexdigest() == report["runner"]
    # Give the helper its interpreter but no access to Git, Slop or a C
    # compiler. Run it from a directory that has no development files.
    host = temp / "host"
    host.mkdir()
    (host / "python3").symlink_to(Path(sys.executable).resolve())
    app = temp / "source"
    app.mkdir()
    (app / "value").write_text("old\n")
    check = temp / "check"
    check.write_text('#!/bin/sh\nset -eu\nread -r v < value\ntest "$v" = new\ntest ! -e scratch\n')
    check.chmod(0o700)
    site = temp / "project"
    driver = tools / "yard-project"

    def run(*args, fail=False):
        result = subprocess.run([driver, *args], cwd=temp, env={"PATH": str(host)}, capture_output=True,
                                timeout=30)
        if fail:
            assert result.returncode and not result.stdout, result
            return
        assert not result.returncode and not result.stderr, result
        return json.loads(result.stdout)

    def local(*args):
        return run("--project", site, *args)

    run("seed", fail=True)
    assert run("doctor", temp, "--expect", report["runner"])["ready"]
    run("create", site, "--source", app, "--check", check)
    initial = local("current")
    job = local("start", "answer", "value")
    work = site / "runner/runs" / job["workspace"]
    (work / "value").write_text("new\n")
    (work / "scratch").write_text("do not ship")
    planned = local("preview", "answer")
    assert local("finish", "answer", "--expect", planned["candidate"])["status"] == "passed"
    local("clean", "answer")
    assert local("queue", "--overlaps")["current"]["passed"] == ["answer"]
    candidate = local("review", "answer")
    changes = local("review", "answer", "--changed-after", "changed")
    assert changes["extraction"]["snapshot"] == candidate["candidate"]
    assert (temp / "changed/value").read_text() == "new\n"
    chosen = local("adopt", "answer")
    assert chosen["snapshot"] == candidate["candidate"]
    assert chosen["previous"] == initial["id"]
    original = local("extract", "original", "--decision", initial["id"], "--entry", "value")
    assert original["entries"] == 1 and (temp / "original/value").read_text() == "old\n"
    local("restore", "output")
    assert (temp / "output/value").read_text() == "new\n"
    assert not (temp / "output/scratch").exists()
    assert local("inspect")["complete"]
    assert {p.name for p in tools.iterdir()} == set(BINARIES) | DRIVER


def check(products, expected, rebuild):
    with tempfile.TemporaryDirectory(prefix="yard-archive-") as name:
        base = Path(name)
        store = base / "store"
        if snapshot(YARD, store, products) != expected:
            raise ValueError("release directory does not match the trusted package ID")
        before = json.loads((products / "release.json").read_text())
        assert before["type"] == "release.v1"
        assert {path.name for path in products.iterdir()} == {
            "SHA256SUMS", "release.json", before["runtime"]["file"], before["source"]["file"]}
        subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=products, check=True)
        source = unpack(base, products, before["source"])
        runtime = unpack(base, products, before["runtime"])
        native = runtime / "bin/yard"
        assert (source / "yard/slop.version").read_text().strip() == before["compiler_revision"]
        assert (source / "yard/slop.snapshot").read_text().strip() == before["compiler_snapshot"]
        assert (runtime / "LICENSE.slop").read_bytes() == (source / "slop/LICENSE").read_bytes()
        assert (runtime / "recover.c").read_bytes() == (source / "yard/native/recover.c").read_bytes()
        for kind, key in (("yard", "snapshot"), ("slop", "compiler_snapshot")):
            assert snapshot(native, store, source / kind) == before[key], kind
            subprocess.run([runtime / "bin/yard-recover", "verify", store, before[key]],
                           env={"PATH": ""}, check=True, stdout=subprocess.DEVNULL)
        print("The two source trees reproduce the selected Yard and Slop snapshots.", flush=True)
        smoke(base, runtime, before)
        guide = runtime / "README.md"
        install = commands(guide, start="Pick an archive", stop="Check a new host")
        exercise([install[-1], *commands(guide, start="Try a project", stop="Build from the source kit")],
                 cwd=runtime)
        print("The relocated project driver completed an assignment without Git.", flush=True)
        print("Installed guides passed for " + ", ".join(installed_guides(source / "yard", runtime)),
              flush=True)
        assert {p.name for p in (runtime / "bin").iterdir()} == set(BINARIES) | DRIVER
        # Recompile the standalone reader, independent of Slop and Yard.
        compiler = shlex.split(os.environ.get("CC", "cc"))
        pkg = shlex.split(os.environ.get("PKG_CONFIG", "pkg-config"))
        libs = subprocess.check_output([*pkg, "--cflags", "--libs", "libcrypto"], text=True)
        reader = base / "reader"
        subprocess.run([*compiler, "-std=c11", "-O2", runtime / "recover.c", *shlex.split(libs),
                        "-o", reader], check=True)
        copy = base / "independent"
        subprocess.run([reader, "restore", store, before["snapshot"], copy],
                       env={"PATH": ""}, check=True, stdout=subprocess.DEVNULL)
        assert snapshot(native, store, copy) == before["snapshot"]
        print("The standalone C reader restored the full source.", flush=True)
        if rebuild:
            env = {**os.environ, "SLOP_DIR": str(source / "slop")}
            for var in ("SLOPC", "MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES"):
                env.pop(var, None)
            subprocess.run(["make", "-C", source / "slop", "check", "verify-seed"], check=True, env=env,
                           stdout=subprocess.DEVNULL)
            subprocess.run(["make", "-C", source / "yard", "all"], check=True, env=env)
            for tool in BINARIES:
                assert sha(source / "yard" / tool) == sha(runtime / "bin" / tool), tool
            print("Rebuilding the extracted kit reproduced all four native executables.", flush=True)
        print(f"Verified release {expected}")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run without Python optimization so every assertion is active.")
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--expect", required=True, help="full package ID from the trusted build receipt")
    parser.add_argument("--rebuild", action="store_true")
    options = parser.parse_args()
    try:
        check(options.directory.resolve(), options.expect, options.rebuild)
    except ValueError as error:
        sys.exit(str(error))

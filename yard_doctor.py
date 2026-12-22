"""Exercise a trusted installation in an isolated, disposable directory."""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tempfile

PROGRAMS = ("yard", "yard-io", "yard-recover", "yard-run")
STAGES = {
    "installation": "Check the native executable set and its runner ID. Reinstall the complete bundle if needed.",
    "directory": "Choose an existing writable parent outside Yard data directories.",
    "store": "Check library compatibility, procfs, openat2, unnamed temporary files and hard links.",
    "workspace": "Check directory locking, symlinks and no-replace renames on this filesystem.",
    "checker": "Use an executable filesystem and check /bin/sh, /dev/fd and executable sealed memory files.",
    "adoption": "Check free space, file permissions and atomic directory operations.",
    "backup": "Check synchronization, hard links and free space on this filesystem.",
    "recovery": "Check the backup reader, file integrity and no-replace renames.",
    "cleanup": "Inspect any leftover .yard-doctor- directory and check its permissions.",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(tools):
    checksums = hashlib.sha256()
    for name in PROGRAMS:
        path = tools / name
        require(stat.S_ISREG(path.lstat().st_mode) and os.access(path, os.X_OK),
                f"expected an executable regular file for {name}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        checksums.update(f"{digest}  {name}\n".encode())
    return checksums.hexdigest()


def probe(root, directory, packaged, expected=None):
    report = {"type": "doctor.v1", "ready": False, "runner": None, "passed": [],
              "platform": platform.system().lower() + "-" + platform.machine(),
              "optional": {name: shutil.which(name) is not None
                           for name in ("age", "age-keygen", "ssh-keygen", "git")}}
    stage = "installation"

    def advance(name):
        nonlocal stage
        report["passed"].append(stage)
        stage = name

    try:
        # Resolve the source checkout's generation once. A concurrent
        # rebuild can replace the entry link without mixing the helpers.
        tools = root if packaged else (root / "yard").resolve(strict=True).parent
        report["runner"] = runner = identity(tools)
        if expected is not None:
            require(expected == runner, "expected a different runner ID")
        if packaged:
            meta = json.loads((root.parent / "runtime.json").read_bytes())
            require(isinstance(meta, dict) and meta.get("type") == "runtime.v1"
                    and meta.get("runner") == runner, "runtime.json does not match this executable set")
            require(meta.get("platform") == report["platform"], "runtime platform mismatch")
        elif tools.parent == root / "build/runners":
            require(tools.name == runner, "build directory does not match its executable set")

        advance("directory")
        parent = Path(directory).resolve(strict=True)
        require(directory and parent.is_dir(), "expected an existing parent directory")
        markers = (".yard-runs-v1", ".yard-attempt-v1", ".yard-private-v1", ".yard-pool-v1")
        for ancestor in [parent, *parent.parents]:
            if (any(os.path.lexists(ancestor / marker) for marker in markers)
                    or ((ancestor / "snapshots").is_dir() and (ancestor / "blobs").is_dir())
                    or ((ancestor / "store").is_dir() and (ancestor / "runs").is_dir())):
                raise ValueError("choose a parent outside the store, runner or vault")
        with tempfile.TemporaryDirectory(dir=parent, prefix=".yard-doctor-") as temp:
            work = Path(temp)
            store, runs = work / "store", work / "runs"
            source, vault, copy = work / "input", work / "vault", work / "copy"
            checker, wanted = work / "check", work / "wanted"

            def run(*args, reader=False):
                program = tools / ("yard-recover" if reader else "yard")
                result = subprocess.run([program, *args], cwd=work, stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=30,
                                        env={"PATH": "", "HOME": temp, "LC_ALL": "C",
                                             "YARD_CHECK_TIMEOUT_SECONDS": "5"})
                if result.returncode:
                    detail = result.stderr.decode(errors="replace").strip().replace(temp, "<trial>")
                    raise ValueError(f"{program.name} {args[0]} exited {result.returncode}. {detail[:512]}")
                return result.stdout

            def task(op, *args):
                return json.loads(run(op, store, runs, *args))

            advance("store")
            (source / "links").mkdir(parents=True)
            (source / "value").write_bytes(b"old\n")
            (source / "links/up").symlink_to("../value")
            snapshot = run("save", store, source).decode().strip()
            require(re.fullmatch("[a-f0-9]{64}", snapshot), "invalid snapshot ID")
            require(run("verify", store, snapshot, reader=True) == (snapshot + "\n").encode(),
                    "independent reader disagrees")

            advance("workspace")
            wanted.write_bytes(b"ok\n")
            checker.write_text('#!/bin/sh\nset -eu\nread -r v < links/up\n'
                               'read -r w < "$YARD_INPUT_wanted"\ntest "$v" = "$w"\ntest ! -e scratch\n')
            checker.chmod(0o700)
            seed = task("seed", snapshot)
            task("start", "trial", "doctor", snapshot, "--fixed", "value", "--check", checker,
                 "--input", f"wanted={wanted}")
            job = runs / "trial/work"
            (job / "value").write_bytes(wanted.read_bytes())
            (job / "scratch").write_bytes(b"draft")
            checkpoint = task("checkpoint", "trial")["checkpoint"]
            proposed = task("preview", "trial")["candidate"]
            require(proposed != checkpoint and proposed != snapshot, "workspace projection mismatch")

            advance("checker")
            trial = task("finish", "trial", "ready", "--expect", proposed)
            require(trial["status"] == "passed" and trial["candidate"] == proposed,
                    "verifier returned " + str(trial["checks"][0]["result"]))

            advance("adoption")
            choice = task("adopt", "trial", seed["id"])
            require(choice["snapshot"] == proposed, "selected unexpected source")
            task("clean", "trial")
            state = task("inspect")
            require(state["complete"] and state["snapshot"] == proposed, "incomplete trial runner")

            advance("backup")
            generation = state["generation"]
            backed = task("backup", vault, "--incremental", "--expect", generation)
            require(backed["generation"] == generation, "backup generation mismatch")

            advance("recovery")
            run("restore-runner", vault, generation, copy)
            restored = json.loads(run("inspect", copy / "store", copy / "runs", "--expect", generation))
            require(restored == state, "recovered history differs")
            result = work / "selected"
            run("restore", copy / "store", proposed, result, reader=True)
            require((result / "links/up").read_bytes() == b"ok\n" and not (result / "scratch").exists(),
                    "recovered source differs")
            advance("cleanup")
        report["passed"].append(stage)
        report["ready"] = True
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, KeyError, IndexError, TypeError) as error:
        report["failure"] = {"stage": stage, "reason": str(error), "hint": STAGES[stage]}
    return report

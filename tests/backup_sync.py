"""Run the real writer with faults at submission and completion of disk syncs."""

import json
import os
from pathlib import Path
import resource
import shlex
import shutil
import subprocess
import tempfile
import unittest

from backup import ROOT, YARD, record, run, sha, tree
from incremental import members

# Compile a separate helper so no production binary has a fault switch.
# Include the real implementation after defining the two test-call shims.
SHIM = r'''
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <aio.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int test_sync(int op, struct aiocb *job)
{
    const char *trial = getenv("TRIAL");
    static unsigned count;
    if (op != O_SYNC || !strcmp(trial, "forbid"))
        _exit(87);
    if (!strcmp(trial, "unavailable") || (!strcmp(trial, "busy") && ++count == 5)) {
        errno = !strcmp(trial, "busy") ? EAGAIN : ENOSYS;
        return -1;
    }
    return aio_fsync(op, job);
}

static ssize_t test_return(struct aiocb *job)
{
    const char *trial = getenv("TRIAL");
    static unsigned count;
    ssize_t result = aio_return(job);
    if (++count == 3) {
        if (!strcmp(trial, "interrupt"))
            kill(getpid(), SIGKILL);
        if (!strcmp(trial, "error")) {
            errno = EIO;
            return -1;
        }
    }
    return result;
}

#define aio_fsync test_sync
#define aio_return test_return
#include "io.c"
'''


class Sync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tools.cleanup)
        directory = Path(tools.name).resolve()
        for name in ("yard", "yard-run", "yard-recover"):
            shutil.copy2(ROOT / name, directory / name)
        cls.program = directory / "yard"
        compiler = shlex.split(os.environ.get("CC", "cc"))
        options = shlex.split(os.environ.get("YARD_TEST_CFLAGS", ""))
        libraries = shlex.split(os.environ.get("YARD_TEST_LDFLAGS", "-lcrypto"))
        subprocess.run([*compiler, "-std=c11", "-Wall", "-Wextra", *options, "-DYARD_WRITER",
                        "-Inative", "-x", "c", "-", "native/backup.c", "native/pool.c", "native/private.c",
                        "native/recover.c", *libraries, "-lrt", "-o", directory / "yard-io"],
                       input=SHIM.encode(), cwd=ROOT, check=True, timeout=90)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.store = self.base / "store"
        self.runs = self.base / "runs"
        self.src = self.base / "src"
        self.src.mkdir()
        for i in range(103):
            (self.src / f"data-{i:03d}").write_bytes(bytes([i]) * (i + 1))
        # Several outputs in one group can reference the same pending ID.
        for i in range(6):
            (self.src / f"repeated-{i}").write_bytes(b"same")
        self.oid = run(YARD, "save", self.store, self.src).decode().strip()
        record("seed", self.store, self.runs, self.oid)
        self.generation = record("inspect", self.store, self.runs)["generation"]

    def attempt(self, trial, *args, fail=False):
        def low_limit():
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

        done = subprocess.run([self.program, *args], cwd="/", env={"PATH": "", "TRIAL": trial},
                              preexec_fn=low_limit if trial == "forbid" else None,
                              capture_output=True, timeout=45)
        if fail:
            self.assertGreater(done.returncode, 0, done)
            self.assertEqual(done.stdout, b"")
            self.assertTrue(done.stderr)
            return
        self.assertEqual((done.returncode, done.stderr), (0, b""), done)
        return done.stdout

    def test_unavailable_busy_and_low_descriptor_limits_use_serial_sync(self):
        for trial in ("unavailable", "busy", "forbid"):
            with self.subTest(trial=trial):
                store = self.base / (trial + "-store")
                self.assertEqual(self.attempt(trial, "save", store, self.src).decode().strip(), self.oid)
                self.assertEqual(tree(store), tree(self.store))
                vault = self.base / trial
                result = self.attempt(trial, "backup", self.store, self.runs, vault, "--incremental")
                self.assertEqual(json.loads(result)["generation"], self.generation)
                record("verify-backup", vault, self.generation)
                dest = self.base / (trial + "-copy")
                self.attempt(trial, "restore-runner", vault, self.generation, dest)
                self.assertEqual(tree(dest / "store"), tree(self.store))

    def test_batch_save_never_publishes_a_manifest_after_failed_sync(self):
        dest = self.base / "failed-save"
        self.attempt("error", "save", dest, self.src, fail=True)
        self.assertEqual(list((dest / "snapshots").iterdir()), [])
        for item in (dest / "blobs").iterdir():
            self.assertEqual(item.name, sha(item.read_bytes()))
        self.assertEqual(run(YARD, "save", dest, self.src).decode().strip(), self.oid)

    def test_failed_acknowledgement_and_signal_leave_only_durable_prefix(self):
        for trial in ("error", "interrupt"):
            with self.subTest(trial=trial):
                vault = self.base / trial
                args = ("backup", self.store, self.runs, vault, "--incremental")
                self.attempt(trial, *args, fail=True)
                self.assertFalse((vault / self.generation).exists())
                saved = members(vault)
                self.assertEqual(len(saved), 2)
                for (_, name), data in saved.items():
                    self.assertEqual(name, sha(data))
                sent = record(*args)
                self.assertEqual(sent["reused_objects"], len(saved))
                self.assertEqual(sent["generation"], self.generation)
                record("verify-backup", vault, self.generation)
                peer = self.base / ("peer-" + trial)
                send = ("transfer", vault, self.generation, peer)
                self.attempt(trial, *send, fail=True)
                self.assertFalse((peer / self.generation).exists())
                self.assertEqual(record(*send)["reused_objects"], 2)
                self.assertEqual(members(peer), members(vault))

    def test_full_and_incremental_restores_require_all_syncs(self):
        for label, options in (("full", ()), ("pool", ("--incremental",))):
            with self.subTest(label=label):
                vault = self.base / label
                args = ("backup", self.store, self.runs, vault, *options)
                self.attempt("error", *args, fail=True)
                self.assertFalse((vault / self.generation).exists())
                record(*args)
                dest = self.base / (label + "-restored")
                restore = ("restore-runner", vault, self.generation, dest)
                self.attempt("error", *restore, fail=True)
                self.assertFalse(dest.exists())
                self.assertEqual(record(*restore)["generation"], self.generation)
                self.assertEqual(tree(dest / "store"), tree(self.store))


if __name__ == "__main__":
    unittest.main()

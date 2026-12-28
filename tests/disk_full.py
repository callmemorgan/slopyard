"""Real ENOSPC during the commands in DiskFull.operations, on small disposable filesystems.

Each trial copies one prepared site onto its own tmpfs, leaves an exact number
of free pages or inodes and runs one command. A refusal must leave everything
older readable while the disk is still full. The next step in docs/storage.md
must then give the same answer as a run which never met a full disk. Offers,
received proposals, partial results, packs, plain restores and private vaults are
untested."""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ("yard", "yard-io", "yard-recover", "yard-run")
INSIDE = "YARD_DISK_FULL_NAMESPACE"
# Covered by a private filesystem, away from any /tmp that a test replaces.
HOME = next((p for p in map(Path, ("/mnt", "/media", "/srv", "/var/tmp"))
             if p.is_dir() and not ROOT.is_relative_to(p)), None)
REMOUNT, DETACH, ROOMY = 32, 2, 1 << 14
LIBC = ctypes.CDLL(None, use_errno=True)
# The status that a refused operation can leave in its own attempt. A combined
# proposal has no steps after its first record.
PROGRESS = {"start": "preparing", "resume": "preparing", "reconcile": "preparing", "finish": "checking",
            "settle": "checking", "recheck": "checking", "replay": "checking", "undo": "checking", "combine": None}
# These finish work that is already open. Every other one creates "fresh".
OPEN = {"finish": "open", "settle": "merge"}
# These new attempts take no second request once they are checking.
RETRY = ("recheck", "replay", "undo")
# A repeated transfer can reuse what the refused one installed.
VARYING = {"instance", "missing_objects", "missing_bytes", "copied_objects", "copied_bytes",
           "reused_objects", "reused_bytes"}


def mount(path, flags=0, *, pages=ROOMY, inodes=ROOMY):
    options = f"nr_blocks={pages},nr_inodes={inodes},mode=700".encode()
    if LIBC.mount(b"none", os.fsencode(path), b"tmpfs", flags, options):
        raise OSError(ctypes.get_errno(), "mount tmpfs")


def unmount(path):
    # Another thread's child can hold a descriptor here until it calls exec.
    if LIBC.umount2(os.fsencode(path), DETACH):
        raise OSError(ctypes.get_errno(), "unmount tmpfs")


def used(path):
    disk = os.statvfs(path)
    return {"pages": disk.f_blocks - disk.f_bfree, "inodes": disk.f_files - disk.f_ffree}


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


def visible(root):
    return sorted(p.name for p in root.iterdir() if not p.name.startswith("."))


def attempt(site, *args):
    return subprocess.run([HOME / "bin/yard", *args], cwd=site, env={"PATH": ""}, capture_output=True,
                          timeout=60, check=False)


def call(site, *args):
    done = attempt(site, *args)
    if done.returncode or done.stderr:
        raise AssertionError((args, done.returncode, done.stdout[:300], done.stderr[:600]))
    return done.stdout


def record(site, *args):
    return json.loads(call(site, *args))


def reply(raw):
    if not raw.startswith(b"{"):
        return raw
    return {key: value for key, value in json.loads(raw).items() if key not in VARYING}


class DiskFull(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        if os.environ.get(INSIDE) != "yes":
            raise unittest.SkipTest("no user namespace with a private mount")
        mount(HOME)
        cls.addClassCleanup(unmount, HOME)
        (HOME / "bin").mkdir()
        for name in TOOLS:
            shutil.copy2(ROOT / name, HOME / "bin" / name)
        cls.master = HOME / "master"
        cls.prepare(cls.master)
        cls.vaults = {name: tree(cls.master / name) for name in ("vault", "peer", "archive")}
        cls.before = record(cls.master, "inspect", "store", "runs")
        assert cls.before["generation"] == cls.new
        cls.expected = {name: cls.control(name) for name in cls.operations()}

    @classmethod
    def prepare(cls, site):
        """An adopted result, passing ones, unfinished work and three vaults."""
        site.mkdir()
        # The first workspace is larger than the room reserved for a record.
        for name, size in (("input", 14000), ("next", 4000)):
            folder = site / name
            (folder / "nested/empty").mkdir(parents=True)
            (folder / "value").write_text("base\n")
            (folder / "large").write_bytes(name.encode() * size)
            (folder / "nested/link").symlink_to("../value")
            for i in range(6):
                (folder / f"nested/{i}").write_text(f"{name} {i}\n")
        pair = ("store", "runs")
        cls.base = call(site, "save", "store", "input").decode().strip()
        first = record(site, "seed", *pair, cls.base)

        def finish(key, base, text, name="value"):
            record(site, "start", *pair, key, "job", base, "--fixed", name, "--check", "/bin/true")
            (site / "runs" / key / "work" / name).write_text(text)
            return record(site, "finish", *pair, key, "ready")

        finish("done", cls.base, "adopted\n")
        cls.decision = record(site, "adopt", *pair, "done", first["id"])
        cls.base = cls.decision["snapshot"]
        finish("ready", cls.base, "candidate\n")
        finish("beside", cls.base, "separate\n", "added")
        # These disagree about "value", so the reconciliation starts from the base.
        finish("rival", cls.base, "other\n")
        record(site, "reconcile", *pair, "merge", "job", cls.base, "ready", "rival", "--check", "/bin/true")
        # A later version, on which "done" can be undone and "ready" replayed.
        (site / "input/value").write_text("adopted\n")
        (site / "input/later").write_text("later\n")
        cls.later = call(site, "save", "store", "input").decode().strip()
        record(site, "start", *pair, "open", "job", cls.base, "--allow", "value", "--allow", "large",
               "--allow", "new", "--check", "/bin/true")
        record(site, "checkpoint", *pair, "open", "--note", "first")
        cls.old = record(site, "backup", *pair, "vault", "--incremental")["generation"]
        record(site, "transfer", "vault", cls.old, "peer")
        record(site, "backup", *pair, "archive")
        work = site / "runs/open/work"
        (work / "value").write_text("draft\n")
        record(site, "checkpoint", *pair, "open", "--note", "second")
        cls.new = record(site, "backup", *pair, "vault", "--incremental")["generation"]
        record(site, "pack", "vault", cls.old, cls.new, "update.pack")
        (work / "value").write_text("final\n")
        (work / "large").write_bytes(b"larger" * 3000)
        (work / "new").mkdir()
        (work / "scratch").write_bytes(b"unselected" * 1000)
        (site / "runs/merge/work/value").write_text("settled\n")

    @classmethod
    def operations(cls):
        pair = ("store", "runs")
        return {
            "save": ("save", "store", "next"),
            "seed": ("seed", "store", "second", cls.base),
            "start": ("start", *pair, "fresh", "job", cls.base, "--fixed", "value", "--check", "/bin/true"),
            "checkpoint": ("checkpoint", *pair, "open", "--note", "third"),
            "finish": ("finish", *pair, "open", "ready", "--output", "value", "--output", "large",
                       "--output", "new"),
            "resume": ("resume", *pair, "fresh", "open"),
            "reconcile": ("reconcile", *pair, "fresh", "job", cls.base, "ready", "beside", "--check", "/bin/true"),
            "settle": ("finish", *pair, "merge", "ready", "--output", "value", "--note", "both"),
            "recheck": ("recheck", *pair, "fresh", "ready"),
            "replay": ("replay", *pair, "fresh", "ready", "job", cls.later),
            "undo": ("undo", *pair, "fresh", "done", "job", cls.later),
            "combine": ("combine", *pair, "fresh", "job", cls.base, "ready", "beside"),
            "adopt": ("adopt", *pair, "ready", cls.decision["id"]),
            "backup": ("backup", *pair, "archive"),
            "incremental": ("backup", *pair, "peer", "--incremental"),
            "transfer": ("transfer", "vault", cls.new, "peer"),
            "unpack": ("unpack", "update.pack", cls.new, "peer"),
            "copy-vault": ("copy-vault", "vault", "copy", "--keep", cls.old, "--keep", cls.new),
            "restore-runner": ("restore-runner", "vault", cls.new, "restored"),
        }

    @classmethod
    def disk(cls):
        """One fresh filesystem holding a copy of the site."""
        path = Path(tempfile.mkdtemp(dir=HOME, prefix="disk-"))
        mount(path)
        shutil.copytree(cls.master, path / "site", symlinks=True)
        return path

    @classmethod
    def outcome(cls, site, raw):
        """Everything that must match a run which never met a full disk."""
        report = record(site, "inspect", "store", "runs")
        for area in ("source", "checkpoints"):
            for field in ("loose_blobs", "unreferenced_snapshots"):
                report[area].pop(field)
        result = {"reply": reply(raw), "runner": report, "snapshots": call(site, "list", "store"),
                  "work": tree(site / "runs")}
        for name in list(result["work"]):
            if "/work" not in name:
                result["work"].pop(name)
        for vault in ("vault", "peer", "copy", "archive"):
            if (site / vault).exists() and tree(site / vault) != cls.vaults.get(vault):
                if vault == "archive":
                    result[vault] = [record(site, "verify-backup", vault, name) for name in visible(site / vault)]
                else:
                    kept = record(site, "retention", vault)
                    result[vault] = [kept["generations"], kept["reachable"], kept["unreferenced"]["objects"]]
        if (site / "second").exists():
            result["second"] = record(site, "current", "store", "second")
        if (site / "restored").exists():
            result["restored"] = record(site, "inspect", "restored/store", "restored/runs")
        return result

    @classmethod
    def control(cls, name):
        path = cls.disk()
        before = used(path)
        raw = call(path / "site", *cls.operations()[name])
        after = used(path)
        result = cls.outcome(path / "site", raw)
        unmount(path)
        return result, {kind: after[kind] - before[kind] for kind in after}

    def intact(self, site, name):
        """The state after a refusal, read while the disk is still full."""
        for vault, ids in (("vault", [self.old, self.new]), ("peer", [self.old]), ("archive", [self.old])):
            if tree(site / vault) == self.vaults[vault]:
                continue
            self.assertEqual(visible(site / vault), sorted(ids))
            for generation in ids:
                found = record(site, "verify-backup", vault, generation)
                self.assertEqual((found["status"], found["generation"]), ("verified", generation))
        for absent in ("copy", "restored"):
            self.assertFalse((site / absent).exists())
        self.assertNotEqual(attempt(site, "current", "store", "second").returncode, 0)
        now = record(site, "inspect", "store", "runs")
        self.assertTrue(now["complete"])
        self.assertEqual(now["decision"], self.decision["id"])
        record(site, "usage", "store", "runs")
        rows = {row["attempt"]: row for row in now["attempts"]}
        saved = {row["attempt"]: row for row in self.before["attempts"]}
        if name in PROGRESS:
            # These record their progress before the workspace or the checks.
            key = OPEN.get(name, "fresh")
            own, previous = rows.pop(key, None), saved.pop(key, None)
            if own != previous:
                self.assertEqual(own["status"], PROGRESS[name])
            work = site / "runs/fresh/work"
            if work.exists():
                # Complete, but not yet handed to a worker.
                self.assertEqual({"fresh/work/" + path: data for path, data in tree(work).items()},
                                 {path: data for path, data in self.expected[name][0]["work"].items()
                                  if path.startswith("fresh/work/")})
            self.assertLessEqual(set(self.before["source"]["snapshots"]), set(now["source"]["snapshots"]))
        else:
            self.assertEqual(now["generation"], self.new)
            self.assertEqual(now["source"]["snapshots"], self.before["source"]["snapshots"])
        self.assertEqual(rows, saved)

    def repeat(self, site, name):
        """Take the next step that docs/storage.md gives for a refused operation."""
        command = self.operations()[name]
        if name in RETRY and (site / "runs/fresh").exists():
            refused = attempt(site, *command)
            self.assertEqual((refused.returncode, refused.stdout), (1, b""), refused)
            self.assertIn(b"attempt exists, use retry", refused.stderr)
            command = ("retry", "store", "runs", "fresh")
        return call(site, *command)

    def trial(self, name, path, limit, command):
        """Return the diagnostics of a refusal, or nothing on success."""
        site = path / "site"
        try:
            limit()
            done = command(site)
            if done.returncode:
                self.assertEqual((done.returncode, done.stdout), (1, b""), done)
                self.assertTrue(done.stderr)
                self.intact(site, name)
            mount(path, REMOUNT)
            raw = self.repeat(site, name) if done.returncode else done.stdout
            self.assertEqual(self.outcome(site, raw), self.expected[name][0])
            return done.stderr.decode()
        finally:
            unmount(path)

    def fill(self, name, kind, free):
        path = self.disk()
        try:
            return self.trial(name, path, lambda: mount(path, REMOUNT, **{kind: used(path)[kind] + free}),
                              lambda site: attempt(site, *self.operations()[name]))
        except Exception as error:
            raise AssertionError(f"{name} with {free} free {kind}: {error}") from error

    def sweep(self, job):
        """Give each run a little more space until the first one succeeds."""
        name, kind = job
        need = self.expected[name][1][kind]
        # A new check restores a whole tree and then removes it again.
        stride = 5 if name in RETRY else 1 + need // 10
        reasons = []
        # Checks and staging use more than the space finally kept.
        for free in range(0, need + 40, stride):
            reason = self.fill(name, kind, free)
            if not reason:
                break
            reasons.append(reason)
        else:
            self.fail(f"{name} still refused with {free} free {kind}")
        # The last few points include the index and the publication. The first
        # few decide whether a new check has a name, a record and a candidate.
        near = {*range(free - stride + 1, free), *range(1, stride if name in RETRY else 1)}
        return reasons + [reason for free in near if (reason := self.fill(name, kind, free))]

    def each(self, work, check):
        """Run one job per operation and resource, and check each list of diagnostics."""
        jobs = [(name, kind) for name in self.expected for kind in ("pages", "inodes")]
        with ThreadPoolExecutor(16) as pool:
            for job, future in [(job, pool.submit(work, job)) for job in jobs]:
                with self.subTest(job=job):
                    reasons = future.result()
                    if os.environ.get("YARD_DISK_FULL_REPORT"):
                        print(*job, len(reasons), "refused", file=sys.stderr)
                        for text in sorted(set(reasons)):
                            print("   ", text.replace("\n", " | "), file=sys.stderr)
                    check(reasons)

    def test_operations_recover_from_a_nearly_full_disk(self):
        def check(reasons):
            self.assertGreaterEqual(len(reasons), 2)
            self.assertTrue(any("No space left" in text for text in reasons), reasons)

        self.each(self.sweep, check)

    def test_a_full_temporary_directory_refuses_the_operation(self):
        """Each helper reads its request from an unnamed file under /tmp."""
        fill = ('mount -t tmpfs -o "nr_blocks=1,nr_inodes=$0" none /tmp && '
                'if test "$0" != 1; then head -c 4096 /dev/zero > /tmp/filled; fi && exec "$@"')

        def without_tmp(job):
            name, kind = job

            def command(site):
                # The mount itself needs one inode. A file takes the only page.
                return subprocess.run(
                    ["unshare", "-m", "sh", "-c", fill, "1" if kind == "inodes" else "9", HOME / "bin/yard",
                     *self.operations()[name]], cwd=site, capture_output=True, timeout=60,
                    env={"PATH": os.defpath + ":/usr/sbin:/sbin"}, check=False)

            return [self.trial(name, self.disk(), lambda: None, command)]

        # The disk itself has room, so this is the only possible refusal.
        self.each(without_tmp, lambda reasons: self.assertIn("cannot launch helper for ", *reasons))

    def test_a_check_that_needs_space_records_its_own_failure(self):
        path = self.disk()
        self.addCleanup(unmount, path)
        site, pair = path / "site", ("store", "runs")
        program = site / "writes"
        program.write_text("#!/bin/sh\nprintf '%0200000d' 0 > output\n")
        program.chmod(0o700)
        flags = ("--rebind", program)
        record(site, "start", *pair, "big", "job", self.base, "--fixed", "value", "--check", program)
        (site / "runs/big/work/value").write_text("fine\n")
        mount(path, REMOUNT, pages=used(path)["pages"] + 40)
        first = record(site, "finish", *pair, "big", "ready")
        self.assertEqual(first["status"], "failed")
        mount(path, REMOUNT)
        again = record(site, "recheck", *pair, "roomy", "big", *flags)
        self.assertEqual((again["status"], again["candidate"]), ("passed", first["candidate"]))
        self.assertEqual(record(site, "status", *pair, "big")["status"], "failed")


def namespace():
    """An empty string if this account can mount a private tmpfs."""
    try:
        probe = subprocess.run(["unshare", "-Urm", "mount", "-t", "tmpfs", "none", HOME or ""],
                               capture_output=True, timeout=20, check=False)
    except OSError as error:
        return str(error)
    return probe.stderr.decode().strip() or "unshare failed" if probe.returncode else ""


if __name__ == "__main__":
    if os.environ.get(INSIDE) != "yes":
        reason = namespace()
        if not reason:
            os.execvpe("unshare", ["unshare", "-Urm", sys.executable, *sys.argv],
                       {**os.environ, INSIDE: "yes"})
        print("disk_full.py: SKIPPED, no user namespace with a private mount:", reason, file=sys.stderr)
    unittest.main()

"""Backup and restore of stopped generations at their crash boundaries."""

import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YARD = ROOT / "yard"
UNIT = 'read -r value < file\ntest "$value" != bad'
# STOP=VERB:before|after kills the helper around a real VERB. ADVANCE runs
# after a real backup-stage, before the runner inspects its sources again.
SHIM = """\
verb=${STOP%:*} when=${STOP#*:}
if [ "$1" = pool-stage ] && [ -n "${LIMIT-}" ]; then ulimit -c 0; ulimit -f 64; fi
if [ "$1" = "$verb" ] && [ "$when" = before ]; then kill -KILL $$; fi
"$IO" "$@"
case "$1" in
    backup-stage|pool-stage) if [ -n "${ADVANCE-}" ]; then "$ADVANCE" >/dev/null; fi ;;
esac
if [ "$1" = "$verb" ] && [ "$when" = after ]; then kill -KILL $$; fi"""


def executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o700)
    return path


def tree(root):
    """Every name, type and file byte below ROOT, without timestamps."""
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() and not p.is_symlink()
            else ("dir" if p.is_dir() else "other") for p in sorted(root.rglob("*"))}


def visible(directory):
    """Published names. Hidden sibling stages and an absent vault show none."""
    if not directory.exists():
        return []
    return sorted(p.name for p in directory.iterdir() if not p.name.startswith("."))


class BackupCrash(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.site = self.root / "site"  # The disposable original root.
        self.store, self.runs = self.site / "store", self.site / "runs"
        self.vault, self.kept = self.root / "vault", self.root / "kept"
        unit = executable(self.site / "tools/unit", UNIT)
        self.kept.mkdir()
        self.relocated = Path(shutil.copy2(unit, self.kept / "unit"))
        source = self.site / "input"
        source.mkdir()
        (source / "file").write_text("base\n")
        self.base = self.cli("save", self.store, source).strip().decode()
        self.seed = self.call("seed", self.base)
        self.call("start", "a", "edit", self.base, "--fixed", "file", "--check", unit)
        (self.runs / "a/work/file").write_text("new\n")
        self.assertEqual(self.call("finish", "a", "ready")["status"], "passed")
        self.call("start", "w", "draft", self.base, "--allow", "file", "--check", unit)
        (self.runs / "w/work/file").write_text("first\n")
        self.frozen = self.call("checkpoint", "w")["checkpoint"]
        (self.runs / "w/work/scratch").write_text("never exported\n")
        self.ga = self.call("inspect")["generation"]
        # A copied bundle whose writer is wrapped; the real one does the work.
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("yard", "yard-recover", "yard-run"):
            shutil.copy2(ROOT / tool, self.bin / tool)
        executable(self.bin / "yard-io", SHIM)

    def cli(self, *args, fail=False, yard=YARD, env=()):
        done = subprocess.run([yard, *args], capture_output=True, cwd=self.root, timeout=60,
                              check=False, env={"PATH": "", **dict(env)})
        if fail:
            self.assertGreater(done.returncode, 0, (args, done.stdout))
            self.assertEqual(done.stdout, b"", args)
            self.assertTrue(done.stderr, args)
        else:
            self.assertEqual((done.returncode, done.stderr), (0, b""), (args, done))
            self.assertTrue(done.stdout.endswith(b"\n") and done.stdout.count(b"\n") == 1)
        return done.stdout

    def call(self, op, *args, store=None, runs=None, **kw):
        raw = self.cli(op, store or self.store, runs or self.runs, *args, **kw)
        return json.loads(raw) if raw else None

    def backup(self, generation, **kw):
        return self.call("backup", self.vault, "--expect", generation, **kw)

    def stopped(self, stop, *args, **extra):
        env = {"IO": str(ROOT / "yard-io"), "STOP": stop, **extra}
        self.cli(*args, fail=True, yard=self.bin / "yard", env=env)

    def test_interrupted_pack_transfer_preserves_the_previous_generation(self):
        self.call("backup", self.vault, "--incremental")
        target = self.root / "peer"
        self.cli("transfer", self.vault, self.ga, target)
        (self.runs / "w/work/file").write_text("second checkpoint\n")
        self.call("checkpoint", "w")
        gb = self.call("backup", self.vault, "--incremental")["generation"]
        pack = self.root / "delivery.pack"
        self.stopped("pack-write:before", "pack", self.vault, self.ga, gb, pack)
        self.assertFalse(pack.exists())
        self.stopped("pack-write:after", "pack", self.vault, self.ga, gb, pack)
        shutil.rmtree(self.vault)
        shutil.rmtree(self.site)
        args = ("unpack", pack, gb, target)
        for stop in ("pool-put:after", "pool-index:after", "pool-publish:before"):
            self.stopped(stop, *args)
            self.assertEqual(visible(target), [self.ga])
            self.cli("verify-backup", target, self.ga)
        self.stopped("pool-publish:after", *args)
        self.assertEqual(visible(target), sorted([self.ga, gb]))
        self.assertEqual(json.loads(self.cli(*args))["status"], "existing")
        self.cli("verify-backup", target, gb)

    def restore(self, dest, generation=None, **kw):
        raw = self.cli("restore-runner", self.vault, generation or self.ga, dest, **kw)
        return json.loads(raw) if raw else None

    def assert_backup(self, record, status):
        self.assertEqual((record["type"], record["status"]), ("backup.v1", status))
        self.assertEqual(record["generation"], self.ga)
        self.assertEqual(record["decision"], self.seed["id"])
        self.assertEqual(record["snapshot"], self.base)

    def assert_restored(self, dest, record):
        self.assertEqual((record["type"], record["status"]), ("restore.v1", "restored"))
        self.assertRegex(record["instance"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual(json.loads((dest / "restore.json").read_bytes()), record)
        self.assertEqual(visible(dest), ["restore.json", "runs", "store"])
        found = self.call("inspect", "--expect", self.ga, store=dest / "store",
                          runs=dest / "runs")
        self.assertTrue(found["complete"])
        self.assertFalse((dest / "runs/w/work").exists())

    def test_partial_pool_writes_are_reused_after_a_failed_copy(self):
        self.call("backup", self.vault, "--incremental")
        (self.runs / "w/work/file").write_bytes(b"x" * 200000)
        self.call("checkpoint", "w")
        gb = self.call("inspect")["generation"]
        args = (self.vault, "--incremental", "--expect", gb)
        initial = self.call("backup", *args, "--dry-run")
        # Limit only the writer. Its first new record fits, but its copy of
        # the checkpoint blob dies midway through a real filesystem write.
        self.stopped("none:after", "backup", self.store, self.runs, *args, LIMIT="yes")
        self.assertEqual(visible(self.vault), [self.ga])
        report = json.loads(self.cli("retention", self.vault))
        self.assertEqual(report["unreferenced"]["objects"], 1)
        self.assertEqual(report["stages"], 1)
        dest = self.root / "earlier"
        self.assert_restored(dest, self.restore(dest))
        remaining = self.call("backup", *args, "--dry-run")
        self.assertGreater(remaining["missing_bytes"], 0)
        self.assertEqual(remaining["missing_bytes"] + report["unreferenced"]["bytes"],
                         initial["missing_bytes"])
        resumed = self.call("backup", *args)
        self.assertEqual(resumed["copied_objects"], initial["missing_objects"] - 1)
        self.assertEqual(resumed["copied_bytes"], remaining["missing_bytes"])
        self.assertEqual(json.loads(self.cli("retention", self.vault))["unreferenced"]["objects"], 0)
        self.assertEqual(visible(self.vault), sorted([self.ga, gb]))

    def test_incremental_publication_and_restore_crash_boundaries(self):
        args = ("backup", self.store, self.runs, self.vault, "--incremental")
        for stop in ("pool-stage:after", "pool-publish:before"):
            self.stopped(stop, *args)
            self.assertEqual(visible(self.vault), [])
            plan = json.loads(self.cli(*args, "--dry-run"))
            self.assertEqual(plan["missing_objects"], 0)
        self.stopped("pool-publish:after", *args)
        self.assertEqual(visible(self.vault), [self.ga])
        archived = tree(self.vault)
        existing = json.loads(self.cli(*args))
        self.assertEqual((existing["status"], existing["copied_bytes"]), ("existing", 0))
        shutil.rmtree(self.site)
        dest = self.root / "runner"
        for stop in ("restore-pool:after", "restore-publish:before"):
            self.stopped(stop, "restore-runner", self.vault, self.ga, dest)
            self.assertFalse(dest.exists())
        self.stopped("restore-publish:after", "restore-runner", self.vault, self.ga, dest)
        self.assert_restored(dest, json.loads((dest / "restore.json").read_bytes()))
        self.restore(dest, fail=True)
        self.assertEqual(archived, tree(self.vault))

    def test_pool_rejects_a_changed_source_before_publication(self):
        extra = self.root / "extra"
        extra.mkdir()
        advance = executable(self.root / "advance", '"$YARD" save "$STORE" "$EXTRA"')
        self.stopped("none:after", "backup", self.store, self.runs, self.vault, "--incremental",
                     ADVANCE=advance, YARD=YARD, STORE=self.store, EXTRA=extra)
        self.assertEqual(visible(self.vault), [])
        self.call("backup", self.vault, "--incremental", "--expect", self.ga, fail=True)
        moved = self.call("backup", self.vault, "--incremental")
        self.assertEqual(moved["copied_objects"], 1)  # Only the new standalone manifest.
        self.assertNotEqual(moved["generation"], self.ga)

    def test_concurrent_incremental_transfers_share_each_scoped_object_once(self):
        def publish(_):
            return self.call("backup", self.vault, "--incremental")
        with ThreadPoolExecutor(4) as workers:
            replies = list(workers.map(publish, range(4)))
        self.assertEqual(sorted(r["status"] for r in replies), ["created"] + 3 * ["existing"])
        self.assertEqual(visible(self.vault), [self.ga])
        report = json.loads(self.cli("retention", self.vault))
        self.assertEqual(report["stages"], 0)
        self.assertEqual(report["pool"], report["reachable"])
        for field in ("objects", "bytes"):
            self.assertEqual(sum(r["copied_" + field] for r in replies), report["pool"][field])

    def test_loss_drill_restores_previous_generation_and_resumes(self):
        sources = tree(self.site)
        self.assert_backup(self.backup(self.ga), "created")
        self.assertEqual(tree(self.site), sources)
        self.assertEqual(visible(self.vault), [self.ga])
        self.assertEqual(visible(self.vault / self.ga), ["manifest", "runs", "store"])
        # B advances the stopped runner. Its export dies before publication.
        (self.runs / "w/work/file").write_text("second\n")
        self.assertNotEqual(self.call("checkpoint", "w")["checkpoint"], self.frozen)
        gb = self.call("inspect")["generation"]
        self.assertNotEqual(gb, self.ga)
        self.stopped("backup-publish:before", "backup", self.store, self.runs, self.vault,
                     "--expect", gb)
        self.assertEqual(visible(self.vault), [self.ga])
        # The machine is lost, including the original checker path.
        shutil.rmtree(self.site)
        archived = tree(self.vault / self.ga)
        verified = json.loads(self.cli("verify-backup", self.vault, self.ga))
        self.assertEqual(verified["status"], "verified")
        dest = self.root / "restored"
        self.assert_restored(dest, self.restore(dest))
        self.assertEqual(tree(self.vault / self.ga), archived)
        here = {"store": dest / "store", "runs": dest / "runs"}
        work = dest / "runs/w2/work"
        resumed = self.call("resume", "w2", "w", "--rebind", self.relocated, **here)
        self.assertEqual((resumed["status"], resumed["resumed_from"]), ("working", self.frozen))
        self.assertEqual(sorted(p.name for p in work.iterdir()), ["file"])
        self.assertEqual((work / "file").read_text(), "first\n")
        (work / "file").write_text("final\n")
        done = self.call("finish", "w2", "ready", "--output", "file", **here)
        self.assertEqual(done["status"], "passed")
        self.assertEqual(done["checks"][0]["program"], str(self.relocated))
        stale = self.call("recheck", "stale", "a", **here)
        self.assertEqual(stale["status"], "unverified")
        again = self.call("recheck", "r", "a", "--rebind", self.relocated, **here)
        self.assertEqual(again["status"], "passed")
        adopted = self.call("adopt", "r", self.seed["id"], **here)
        self.assertEqual(adopted["snapshot"], again["candidate"])

    def test_lost_backup_acknowledgement_is_revalidated(self):
        for stop in ("backup-stage:after", "backup-publish:before"):
            self.stopped(stop, "backup", self.store, self.runs, self.vault, "--expect", self.ga)
            self.assertEqual(visible(self.vault), [])
        self.stopped("backup-publish:after", "backup", self.store, self.runs, self.vault,
                     "--expect", self.ga)
        self.assertEqual(visible(self.vault), [self.ga])
        published = tree(self.vault / self.ga)
        self.assert_backup(self.backup(self.ga), "existing")
        self.assertEqual(tree(self.vault / self.ga), published)
        self.backup("0" * 64, fail=True)
        self.call("backup", self.vault, "--require", "f" * 64, fail=True)

    def test_export_refuses_observed_writers(self):
        for directory in (self.runs, self.runs / ".adoptions", self.runs / "w"):
            with self.subTest(directory=directory):
                lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self.backup(self.ga, fail=True)
                    self.assertFalse(self.vault.exists())
                finally:
                    os.close(lock)
        self.assert_backup(self.backup(self.ga), "created")

    def test_loose_checker_is_reported_and_excluded(self):
        program = self.relocated.read_bytes()
        pin = sha256(program).hexdigest()
        (self.store / "blobs" / pin).write_bytes(program)
        saved = self.backup(self.ga)
        self.assertEqual(saved["external_checkers"], [{"sha256": pin, "reason": "loose"}])
        dest = self.root / "replacement"
        restored = self.restore(dest)
        self.assertEqual(restored["external_checkers"], [{"sha256": pin, "reason": "absent"}])
        self.assertFalse((dest / "store/blobs" / pin).exists())
        # A standalone save includes the bytes in the next generation.
        tool = self.cli("save", self.store, self.kept).decode().strip()
        second = self.call("backup", self.vault, "--require", tool)
        self.assertNotEqual(second["generation"], self.ga)
        self.assertEqual(second["external_checkers"], [])
        blob = self.vault / second["generation"] / "store/blobs" / pin
        self.assertEqual(blob.read_bytes(), program)

    def test_destination_cannot_pollute_a_runner_or_generation(self):
        original = tree(self.site)
        for target in (self.store, self.runs, self.store / "nest", self.runs / "w/nest"):
            self.call("backup", target, fail=True)
        self.assertEqual(tree(self.site), original)
        self.backup(self.ga)
        archived = tree(self.vault)
        for parent in (self.store, self.store / "blobs", self.store / "snapshots",
                       self.runs, self.runs / ".adoptions", self.runs / "w",
                       self.vault, self.vault / self.ga):
            with self.subTest(destination=parent):
                self.restore(parent / "nest", fail=True)
        self.assertEqual(tree(self.site), original)
        self.assertEqual(tree(self.vault), archived)

    def test_source_advance_during_export_is_not_published(self):
        (self.root / "extra").mkdir()
        advance = executable(self.root / "advance", ': > "$EXTRA/new"\n"$YARD" save "$STORE" "$EXTRA"')
        env = {"ADVANCE": str(advance), "YARD": str(YARD), "STORE": str(self.store),
               "EXTRA": str(self.root / "extra")}
        self.stopped("none:after", "backup", self.store, self.runs, self.vault, "--expect",
                     self.ga, **env)
        self.assertEqual(visible(self.vault), [])
        moved = self.call("inspect")["generation"]
        self.assertNotEqual(moved, self.ga)
        self.backup(self.ga, fail=True)
        self.assertEqual(self.backup(moved)["status"], "created")
        self.assertEqual(visible(self.vault), [moved])

    def test_interrupted_and_acknowledged_restores(self):
        self.backup(self.ga)
        archived = tree(self.vault)
        dest = self.root / "target"
        for stop in ("restore-stage:before", "restore-stage:after", "restore-publish:before"):
            self.stopped(stop, "restore-runner", self.vault, self.ga, dest)
            self.assertFalse(dest.exists())
            self.assertEqual(visible(self.root), ["bin", "kept", "site", "vault"])
        first = self.restore(dest)
        self.assert_restored(dest, first)
        # A lost acknowledgement leaves an installed destination. A retry
        # leaves the installed runner and its receipt intact.
        lost = self.root / "lost"
        self.stopped("restore-publish:after", "restore-runner", self.vault, self.ga, lost)
        receipt = json.loads((lost / "restore.json").read_bytes())
        self.assert_restored(lost, receipt)
        installed = tree(lost)
        self.restore(lost, fail=True)
        self.restore(dest, fail=True)
        self.assertEqual(tree(lost), installed)
        self.assertNotEqual(receipt["instance"], first["instance"])
        self.assertEqual(tree(self.vault), archived)

    def test_concurrent_equal_backups_publish_once(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            raw = list(pool.map(lambda _: self.cli("backup", self.store, self.runs, self.vault,
                                                   "--expect", self.ga), range(4)))
        records = [json.loads(line) for line in raw]
        self.assertEqual(sorted(r["status"] for r in records), ["created"] + ["existing"] * 3)
        for record in records:
            self.assert_backup(record, record["status"])
        # Successful concurrent backups must not leave full duplicate stages.
        self.assertEqual(list(self.vault.iterdir()), [self.vault / self.ga])
        self.assertEqual(json.loads(self.cli("verify-backup", self.vault, self.ga))["status"],
                         "verified")


if __name__ == "__main__":
    unittest.main()

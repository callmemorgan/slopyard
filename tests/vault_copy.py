"""Copy only a verified union of generation roots into a fresh vault."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from backup import ABSENT, RECOVER, ROOT, YARD, flip, record, run, sha, tree
from incremental import POOL, amounts, inode_map, members


class VaultCopy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.TemporaryDirectory()
        cls.addClassCleanup(home.cleanup)
        root = Path(home.name).resolve()
        source, store, runs = root / "src", root / "store", root / "runs"
        cls.original = root / "vault"
        (source / "sub").mkdir(parents=True)
        (source / "sub/up").symlink_to("../file")
        (source / "file").write_bytes(b"initial")
        base = run(YARD, "save", store, source).decode().strip()
        record("seed", store, runs, base)
        record("start", store, runs, "edit", "task", base, "--fixed", "file")
        cls.snapshots, cls.states = {}, {}
        for value in (b"first", b"second", b"third"):
            (runs / "edit/work/file").write_bytes(value)
            cp = record("checkpoint", store, runs, "edit")["checkpoint"]
            gen = record("backup", store, runs, cls.original, "--incremental")["generation"]
            cls.snapshots[gen] = (cp, value)
            # The live runner can still have unreferenced checkpoint
            # files. Compare to recovery directly from the source index.
            reference = root / gen
            record("restore-runner", cls.original, gen, reference)
            cls.states[gen] = record("inspect", reference / "store", reference / "runs", "--expect", gen)
        cls.full = root / "full"
        record("backup", store, runs, cls.full)
        cls.first, cls.second, cls.third = cls.snapshots

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "old"
        self.dest = self.root / "kept set"
        shutil.copytree(self.original, self.vault)
        self.flags = ("--keep", self.first, "--keep", self.third)

    def copy(self, *flags):
        return record("copy-vault", self.vault, self.dest, *flags)

    def test_exact_union_and_independent_recovery(self):
        loose = self.vault / POOL / "store/blobs" / sha(b"loose")
        loose.write_bytes(b"loose")
        before = inode_map(self.vault)
        expected = record("retention", self.vault, *self.flags)
        plan = self.copy("--dry-run", "--keep", self.third, "--keep", self.first)
        self.assertFalse(self.dest.exists())
        self.assertEqual(plan, {"type": "vault-copy.v1", "status": "planned",
                                "payload": expected["retained"],
                                "generations": [g for g in expected["generations"] if g["keep"]]})
        receipt = self.copy(*self.flags)
        self.assertEqual(receipt, {**plan, "status": "created"})
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)
        self.assertEqual(set(p.name for p in self.dest.iterdir()), {POOL, self.first, self.third})
        self.assertEqual(inode_map(self.vault), before)
        actual = members(self.dest)
        self.assertEqual(amounts(actual), plan["payload"])
        self.assertNotIn(("b", sha(b"loose")), actual)
        self.assertNotIn(("c", sha(b"second")), actual)
        self.assertFalse({v[0] for v in before.values()} & {v[0] for v in inode_map(self.dest).values()})
        self.vault.rename(self.root / "offline")
        for gen in (self.first, self.third):
            copy = self.root / gen
            record("restore-runner", self.dest, gen, copy)
            self.assertEqual(record("inspect", copy / "store", copy / "runs"), self.states[gen])
            oid, data = self.snapshots[gen]
            run(RECOVER, "restore", copy / "runs/.checkpoints", oid, copy / "work")
            self.assertEqual((copy / "work/sub/up").read_bytes(), data)
        self.assertEqual(record("retention", self.dest)["unreferenced"], {"objects": 0, "bytes": 0})

    def test_select_only_known_good_generations(self):
        flip(self.vault / self.second / "index")
        run(YARD, "retention", self.vault, *self.flags, code=1)
        for extra in ((), ("--dry-run",)):
            run(YARD, "copy-vault", self.vault, self.dest, *self.flags, "--keep", self.second, *extra, code=1)
            self.assertEqual(list(self.root.iterdir()), [self.vault])
        self.assertEqual(self.copy(*self.flags)["status"], "created")
        run(YARD, "verify-backup", self.dest, self.first)
        run(YARD, "verify-backup", self.dest, self.third)

    def test_reject_damaged_selected_bytes_before_creating_any_stage(self):
        flip(self.vault / POOL / "checkpoints/blobs" / sha(b"third"))
        initial = tree(self.vault)
        for extra in ((), ("--dry-run",)):
            run(YARD, "copy-vault", self.vault, self.dest, *self.flags, *extra, code=1)
            self.assertEqual(list(self.root.iterdir()), [self.vault])
            self.assertEqual(tree(self.vault), initial)

    def test_refuse_existing_or_nested_destinations_and_malformed_selections(self):
        self.dest.mkdir()
        symlink = self.root / "alias"
        symlink.symlink_to(self.root)
        fresh = self.root / "absent"
        private = self.root / "personal"
        private.mkdir()
        (private / ".yard-private-v1").touch()
        initial = tree(self.root)
        for path in (self.dest, symlink / "new", self.vault, self.vault / "sub",
                     self.vault / POOL / "sub", self.vault / self.third / "sub",
                     private / "sub", fresh / "child"):
            for flags in (self.flags, (*self.flags, "--dry-run")):
                run(YARD, "copy-vault", self.vault, path, *flags, code=1)
        for flags in ([], ["--dry-run"], ["--keep"], ["--keep", ABSENT], ["--drop", self.first],
                      ["--keep", "bad"], [*self.flags, "--keep", self.first],
                      [*self.flags, "--dry-run", "--dry-run"]):
            run(YARD, "copy-vault", self.vault, fresh, *flags, code=1)
        run(YARD, "copy-vault", self.full, fresh, "--keep", self.third, code=1)
        self.assertEqual(tree(self.root), initial)

    def test_crashes_and_damaged_stage_do_not_publish_half_a_copy(self):
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("yard", "yard-recover", "yard-run"):
            shutil.copy2(ROOT / name, tools / name)
        bridge = tools / "yard-io"
        bridge.write_text("""#!/bin/sh
set -eu
if test "$1" = pool-send && test "$3" = "$LAST"; then
    case "$FAULT" in
        transfer) kill -KILL $$ ;;
        damage) /bin/chmod 600 "$4/$FIRST/index"; : > "$4/$FIRST/index" ;;
        extra) /bin/mkdir "$4/unselected" ;;
    esac
    : > "$MARK"
fi
if test "$1" = backup-vault-publish; then
    case "$FAULT" in
        before) kill -KILL $$ ;;
        after) "$REAL" "$@" >/dev/null; kill -KILL $$ ;;
    esac
fi
exec "$REAL" "$@"
""")
        bridge.chmod(0o700)
        before = tree(self.vault)
        for fault in ("transfer", "damage", "extra", "before", "after"):
            dest = self.root / fault
            first, last = sorted([self.first, self.third])
            witness = self.root / ("witness-" + fault)
            result = subprocess.run([tools / "yard", "copy-vault", self.vault, dest, *self.flags],
                                    cwd="/", env={"PATH": "", "REAL": str(ROOT / "yard-io"),
                                                  "FAULT": fault, "FIRST": first, "LAST": last,
                                                  "MARK": str(witness)},
                                    timeout=30, capture_output=True)
            self.assertGreater(result.returncode, 0, result)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(witness.exists(), fault != "transfer")
            self.assertTrue(self.vault.exists())
            self.assertEqual(tree(self.vault), before)
            if fault != "after":
                self.assertFalse(dest.exists(), fault)
                record("copy-vault", self.vault, dest, *self.flags)
            run(YARD, "verify-backup", dest, self.first)
            run(YARD, "verify-backup", dest, self.third)
            self.assertFalse((dest / self.second).exists())

    def test_concurrent_publishers_never_mix_different_selections(self):
        def attempt(gen):
            return subprocess.run([YARD, "copy-vault", self.vault, self.dest, "--keep", gen],
                                  env={"PATH": ""}, cwd="/", capture_output=True, timeout=30)
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies = list(pool.map(attempt, self.snapshots))
        winners = [json.loads(r.stdout) for r in replies if r.returncode == 0]
        self.assertEqual(len(winners), 1)
        self.assertTrue(all(r.returncode == 0 or r.returncode == 1 and not r.stdout for r in replies))
        gen = winners[0]["generations"][0]["generation"]
        self.assertEqual(set(p.name for p in self.dest.iterdir()), {POOL, gen})
        self.assertEqual(record("retention", self.dest)["generations"], winners[0]["generations"])


if __name__ == "__main__":
    unittest.main()

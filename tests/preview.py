"""Read-only selected projections and guarded submission of reviewed work."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from backup import ABSENT, RECOVER, ROOT, YARD, record, run, sha, tree


class Preview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store, self.runs = self.root / "store", self.root / "runs"
        self.original = self.root / "original"
        (self.original / "parent").mkdir(parents=True)
        (self.original / "parent/child").write_text("child\n")
        (self.original / "base").write_bytes(b"old")
        (self.original / "drop").write_bytes(b"remove")
        self.snapshot = run(YARD, "save", self.store, self.original).decode().strip()
        self.seed = record("seed", self.store, self.runs, self.snapshot)
        self.work = self.runs / "edit/work"
        self.check = self.root / "check"
        self.witness = self.root / "checks"
        self.check.write_text(f'#!/bin/sh\nset -eu\ntest ! -e scratch\ntest ! -e .env\necho run >> "{self.witness}"\n')
        self.check.chmod(0o700)

    def call(self, op, *args):
        return record(op, self.store, self.runs, "edit", *args)

    def refuse(self, op, *args):
        run(YARD, op, self.store, self.runs, "edit", *args, code=1)

    def start(self, *paths, fixed=True):
        flags = [v for name in paths for v in ("--fixed" if fixed else "--allow", name)]
        return self.call("start", "job", self.snapshot, *flags, "--check", self.check)

    def test_exact_candidate_without_a_write_or_check(self):
        raw = os.fsdecode(b"odd-\xff\n")
        added = [raw, "base", "parent/link", "empty"]
        self.start(*added, "drop", "unselected", fixed=False)
        (self.work / raw).write_bytes(b"\xff\0")
        (self.work / "base").write_bytes(b"reviewed payload")
        (self.work / "base").chmod(0o755)
        (self.work / "parent/link").symlink_to("../base")
        (self.work / "empty").mkdir()
        (self.work / ".env").write_bytes(b"synthetic")
        (self.work / "scratch").write_text("not selected")
        (self.work / "unselected").touch()
        selection = [v for p in added for v in ("--output", p)] + ["--delete", "drop"]
        before = tree(self.runs), tree(self.store)
        preview = self.call("preview", *selection)
        self.assertEqual(preview["type"], "preview.v1")
        self.assertEqual(preview["base"], self.snapshot)
        self.assertEqual(preview, self.call("preview", "--delete", "drop", *selection[:-2]))
        changed = {bytes.fromhex(c["path_hex"]): c["after"] for c in preview["changes"]}
        self.assertEqual(set(changed), {os.fsencode(p) for p in [*added, "drop"]})
        self.assertEqual(changed[b"base"]["kind"], "x")
        self.assertEqual(changed[b"parent/link"]["kind"], "p")
        self.assertIsNone(changed[b"drop"])
        self.assertNotIn("reviewed payload", json.dumps(preview))
        self.assertEqual((tree(self.runs), tree(self.store)), before)
        expected = preview["candidate"]
        self.assertFalse((self.store / "snapshots" / expected).exists())
        self.assertFalse(self.witness.exists())
        self.refuse("finish", "ready", "--expect", expected, *selection[:-2])
        self.assertEqual((tree(self.runs), tree(self.store)), before)
        result = self.call("finish", "ready", "--expect", expected, *selection)
        self.assertEqual(result["candidate"], expected)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(self.witness.read_text(), "run\n")
        self.call("clean")
        self.assertEqual(self.call("finish", "ready", "--expect", expected, *selection), result)
        self.refuse("finish", "ready", "--expect", ABSENT, *selection)
        self.refuse("preview", *selection)
        self.assertEqual(self.witness.read_text(), "run\n")
        restored = self.root / "reviewed"
        run(RECOVER, "restore", self.store, expected, restored)
        self.assertTrue(os.access(restored / "base", os.X_OK))
        self.assertEqual((restored / "parent/link").read_bytes(), b"reviewed payload")
        self.assertFalse((restored / "drop").exists())
        self.assertFalse((restored / "unselected").exists())

    def test_incomplete_trees_or_invalid_grants_never_reach_the_store(self):
        self.start("parent", "parent/child", "missing", "unsafe", "else/child", fixed=False)
        (self.work / "unsafe").symlink_to("../escape")
        (self.work / "else").mkdir()
        (self.work / "else/child").write_bytes(b"new file")
        initial = tree(self.store), tree(self.runs)
        for args in [(), ("--output",), ("--output", "base"), ("--output", ".env"),
                     ("--output", "missing"), ("--output", "unsafe"), ("--output", "else/child"),
                     ("--delete", "missing"), ("--delete", "parent"), ("--delete", "parent/child",
                      "--output", "parent/child")]:
            self.refuse("preview", *args)
            self.assertEqual((tree(self.store), tree(self.runs)), initial)
        both = ("--delete", "parent", "--delete", "parent/child")
        planned = self.call("preview", *both)
        self.assertEqual(len(planned["changes"]), 2)
        guard = ("ready", "--expect", planned["candidate"], *both)
        self.assertEqual(self.call("finish", *guard)["candidate"], planned["candidate"])

    def test_stale_file_bytes_or_executable_mode_refuse_before_submission(self):
        state = self.start("base")
        self.assertEqual(self.call("preview")["changes"], [])
        path = self.work / "base"
        path.write_bytes(b"reviewed")
        expected = self.call("preview")["candidate"]
        objects = tree(self.store)
        path.chmod(0o755)
        self.refuse("finish", "ready", "--expect", expected)
        path.chmod(0o644)
        path.write_bytes(b"new bytes after review")
        self.refuse("finish", "ready", "--expect", expected)
        self.refuse("finish", "ready", "--expect", "short")
        self.assertEqual(tree(self.store), objects)
        self.assertEqual(self.call("status"), state)
        self.assertFalse(self.witness.exists())

    def test_workspace_edit_during_a_confirming_read_cannot_publish_other_bytes(self):
        self.start("base")
        path = self.work / "base"
        path.write_bytes(b"reviewed")
        expected = self.call("preview")["candidate"]
        for name in ("yard", "yard-run", "yard-recover"):
            shutil.copy2(ROOT / name, self.root / name)
        io = self.root / "yard-io"
        io.write_text("""#!/bin/sh
set -eu
if test "$1" = confirm-batch; then
    case "$CHANGE" in
        bytes) printf 'different' > "$3/$4" ;;
        mode) /bin/chmod 755 "$3/$4" ;;
        link) /bin/rm "$3/$4"; /bin/ln -s drop "$3/$4" ;;
        directory) /bin/rm "$3/$4"; /bin/mkdir "$3/$4" ;;
    esac
fi
exec "$REAL" "$@"
""")
        io.chmod(0o700)
        before = tree(self.store)
        for mutation in ("bytes", "mode", "link", "directory"):
            path.unlink()
            path.write_bytes(b"reviewed")
            result = subprocess.run([self.root / "yard", "finish", self.store, self.runs, "edit",
                                     "ready", "--expect", expected], timeout=20, capture_output=True,
                                    env={"PATH": "", "CHANGE": mutation, "REAL": ROOT / "yard-io"})
            self.assertEqual((result.returncode, result.stdout), (1, b""), result)
            self.assertEqual(self.call("status")["status"], "working")
            self.assertFalse(self.witness.exists())
            self.assertNotIn("blobs/" + sha(b"different"), tree(self.store))
            self.assertEqual(tree(self.store), before)
        path.rmdir()
        path.write_bytes(b"reviewed")
        self.assertEqual(self.call("finish", "ready", "--expect", expected)["candidate"], expected)

    def test_many_outputs_across_batches_pin_exactly_one_concurrent_result(self):
        names = [f"item-{i}" for i in reversed(range(145))]
        self.start(*names)
        for name in names:
            (self.work / name).write_bytes(name.encode())
        objects = tree(self.store)
        plan = self.call("preview")
        self.assertEqual(len(plan["changes"]), len(names))
        self.assertEqual(tree(self.store), objects)
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: self.call("finish", "ready", "--expect", plan["candidate"]), range(4)))
        self.assertTrue(all(row == replies[0] for row in replies))
        self.assertEqual(self.witness.read_text(), "run\n")
        self.assertEqual(replies[0]["candidate"], plan["candidate"])
        self.assertEqual(self.call("status"), replies[0])


if __name__ == "__main__":
    unittest.main()

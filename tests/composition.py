"""Moving a checked answer to another snapshot always requires new evidence."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

YARD = Path(__file__).resolve().parents[1] / "yard"


class Composition(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store, self.runs = self.root / "store", self.root / "runs"
        tree = self.root / "tree"
        tree.mkdir()
        (tree / "timeout").write_text("1000\n")
        (tree / "attempts").write_text("2\n")
        (tree / "metrics").write_text("off\n")
        self.check = self.root / "budget"
        self.check.write_text(
            "#!/bin/sh\nset -eu\nread -r timeout < timeout\nread -r attempts < attempts\n"
            "test \"$((timeout * attempts))\" -le 4000\n"
        )
        self.check.chmod(0o755)
        self.base = subprocess.check_output([YARD, "save", self.store, tree], text=True).strip()
        self.seed = self.call("seed", self.base)

    def call(self, op, *args, fail=False):
        result = subprocess.run([YARD, op, self.store, self.runs, *args],
                                capture_output=True, cwd=self.root, env={"PATH": ""},
                                timeout=15, check=False)
        if fail:
            self.assertGreater(result.returncode, 0, result)
            self.assertEqual(result.stdout, b"")
            return result.stderr
        self.assertEqual((result.returncode, result.stderr), (0, b""), result)
        return json.loads(result.stdout)

    def submit(self, key, edits, base=None):
        paths = [item for name in edits for item in ("--fixed", name)]
        self.call("start", key, "job", base or self.base, *paths, "--check", self.check)
        for name, value in edits.items():
            (self.runs / key / "work" / name).write_text(value + "\n")
        answer = self.call("finish", key, "ready")
        self.call("clean", key)
        return answer

    def test_two_green_changes_in_different_files_break_the_budget(self):
        timeout = self.submit("timeout", {"timeout": "2000"})
        attempts = self.submit("attempts", {"attempts": "4"})
        self.assertEqual((timeout["status"], attempts["status"]), ("passed", "passed"))
        chosen = self.call("adopt", "timeout", self.seed["id"])
        combined = self.call("replay", "both", "attempts", "test", chosen["snapshot"])
        self.assertEqual(combined["derivation"], "replay")
        self.assertEqual(combined["from"], "attempts")
        self.assertIsNone(combined["workspace"])
        self.assertEqual(combined["base"], timeout["candidate"])
        self.assertEqual(combined["status"], "failed")
        self.assertEqual(combined["checks"][0]["result"], "failed")
        self.assertEqual(combined["checks"][0]["sha256"], attempts["checks"][0]["sha256"])
        self.call("adopt", "both", chosen["id"], fail=True)
        self.assertEqual(self.call("current"), chosen)
        self.assertEqual(self.call("status", "attempts"), attempts)
        tree = self.root / "combined"
        subprocess.check_output([YARD, "restore", self.store, combined["candidate"], tree])
        self.assertEqual(int((tree / "timeout").read_text()) * int((tree / "attempts").read_text()), 8000)

    def test_undo_keeps_later_edits_and_drops_unchanged_outputs(self):
        self.submit("t", {"timeout": "1500", "metrics": "off"})
        metrics = self.submit("m", {"metrics": "on"})
        active = self.call("adopt", "m", self.seed["id"])
        both = self.call("replay", "both", "t", "combine", active["snapshot"])
        self.assertEqual(both["outputs"], ["timeout"])
        self.assertEqual(both["status"], "passed")
        selected = self.call("adopt", "both", active["id"])
        self.call("clean", "both")
        inverse = self.call("undo", "inverse", "m", "remove", selected["snapshot"])
        self.assertEqual(inverse["status"], "passed")
        self.assertEqual(inverse["derivation"], "undo")
        self.assertEqual(inverse["outputs"], ["metrics"])
        self.assertEqual(inverse["candidate"], self.call("status", "t")["candidate"])
        self.assertEqual(self.call("current"), selected)
        self.call("adopt", "inverse", selected["id"])
        self.assertEqual(self.call("status", "m"), metrics)

    def test_conflicts_and_failed_inputs_do_not_issue_results(self):
        one = self.submit("one", {"timeout": "1300"})
        two = self.submit("two", {"timeout": "1400"})
        failed = self.submit("wrong", {"timeout": "3000"})
        self.assertEqual(failed["status"], "failed")
        for op in ("replay", "undo"):
            error = self.call(op, "overlap", "one", "job", two["candidate"], fail=True)
            self.assertIn(b"path_hex=" + b"timeout".hex().encode(), error)
            self.call(op, "bad", "wrong", "job", self.base, fail=True)
            self.call("status", "overlap", fail=True)
        self.assertEqual(self.call("status", "one"), one)
        self.assertEqual(self.call("current"), self.seed)

    def test_verifier_change_cannot_inherit_a_pass(self):
        self.submit("one", {"metrics": "on"})
        self.check.write_text("#!/bin/sh\nexit 0\n")
        result = self.call("replay", "new", "one", "test", self.base)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["result"], "unavailable")
        self.call("adopt", "new", self.seed["id"], fail=True)

    def test_restore_deleted_file_and_remove_added_subtree(self):
        names = ("metrics", "new", "new/run", "new/link", os.fsdecode(b"new/\xff"))
        args = [v for name in names for v in ("--allow", name)]
        self.call("start", "tree", "job", self.base, *args, "--check", self.check)
        work = self.runs / "tree/work"
        (work / "new").mkdir()
        (work / "new/link").symlink_to("run")
        exe = work / "new/run"
        exe.write_bytes(b"binary\0")
        exe.chmod(0o755)
        (work / names[-1]).touch()
        outputs = [v for name in names[1:] for v in ("--output", name)]
        first = self.call("finish", "tree", "ready", "--delete", "metrics", *outputs)
        self.call("clean", "tree")
        keep = self.submit("t", {"timeout": "1200"})
        both = self.call("replay", "both", "tree", "job", keep["candidate"])
        result = self.call("undo", "back", "tree", "job", both["candidate"])
        self.assertEqual(result["candidate"], keep["candidate"])
        self.assertEqual(result["outputs"], ["metrics"])
        self.assertCountEqual(result["deletions"], first["outputs"])
        other = self.submit("extra", {"new/file": "other"}, base=both["candidate"])
        self.call("undo", "drop-other", "tree", "job", other["candidate"], fail=True)
        self.assertEqual(self.call("status", "extra"), other)


if __name__ == "__main__":
    unittest.main()

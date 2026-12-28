"""Moving a checked answer to another snapshot always requires new evidence."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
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

    def test_goal_follows_the_task_and_never_its_reversal(self):
        goal = 'Retry "often"\n\tbut stay inside the budget \u00e9'
        flags = ("--fixed", "attempts", "--check", self.check)
        plain = self.call("start", "plain", "job", self.base, *flags)
        self.assertNotIn("goal", plain)
        first = self.call("start", "first", "job", self.base, "--goal", goal, *flags)
        self.assertEqual(first["goal"], goal)
        for bad in (["--goal", ""], ["--goal", "x" * 4097], ["--goal", b"\xff"],
                    ["--goal", "one", "--goal", "two"], ["--goal"]):
            self.call("start", "bad", "job", self.base, *flags, *bad, fail=True)
            self.assertFalse((self.runs / "bad").exists())
        (self.runs / "first/work/attempts").write_text("3\n")
        self.call("checkpoint", "first", "--note", "still need to run it")
        self.call("finish", "first", "interrupted")
        self.assertEqual(self.call("resume", "second", "first")["goal"], goal)
        done = self.call("finish", "second", "ready", "--note", "three tries")
        self.assertEqual((done["goal"], done["note"]), (goal, "three tries"))
        self.assertEqual(self.call("recheck", "again", "second")["goal"], goal)
        self.assertEqual(self.call("replay", "moved", "second", "job", self.base)["goal"], goal)
        self.assertNotIn("goal", self.call("undo", "back", "second", "job", done["candidate"]))
        report = self.call("inspect")
        self.assertNotIn("budget", json.dumps(report))
        # A descendant cannot be given a different purpose afterwards.
        path = self.runs / "again" / "state"
        original = path.read_bytes()
        payload = original[65:].replace(b"inside the budget", b"outside of budget")
        path.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
        self.assertEqual(self.call("status", "again")["status"], "passed")
        self.assertIn(b"again", self.call("inspect", fail=True))
        path.write_bytes(original)
        copied = self.call("backup", self.root / "vault", "--incremental")
        self.assertEqual(copied["generation"], report["generation"])

    def test_conflicts_and_failed_inputs_do_not_issue_results(self):
        one = self.submit("one", {"timeout": "1300"})
        two = self.submit("two", {"timeout": "1400"})
        failed = self.submit("wrong", {"timeout": "3000"})
        self.assertEqual(failed["status"], "failed")
        original = self.call("inspect")
        for op in ("replay", "undo"):
            error = self.call(op, "overlap", "one", "job", two["candidate"], fail=True)
            self.assertIn(b"path_hex=" + b"timeout".hex().encode(), error)
            self.call(op, "bad", "wrong", "job", self.base, fail=True)
            self.call("status", "overlap", fail=True)
            self.assertFalse((self.runs / "overlap").exists())
            self.assertFalse((self.runs / "bad").exists())
            self.assertEqual(self.call("inspect"), original)
        self.assertEqual(self.call("status", "one"), one)
        self.assertEqual(self.call("current"), self.seed)
        copied = self.call("backup", self.root / "vault", "--incremental", "--expect", original["generation"])
        self.assertEqual(copied["generation"], original["generation"])
        retry = self.call("replay", "overlap", "one", "job", self.base)
        self.assertEqual(retry["candidate"], one["candidate"])

    def test_verifier_change_cannot_inherit_a_pass(self):
        self.submit("one", {"metrics": "on"})
        self.check.write_text("#!/bin/sh\nexit 0\n")
        result = self.call("replay", "new", "one", "test", self.base)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["result"], "unavailable")
        self.call("adopt", "new", self.seed["id"], fail=True)

    def test_proposal_is_data_until_a_separate_recheck(self):
        edits = self.submit("upstream", {"attempts": "3", "metrics": "remote"})
        local = self.submit("local", {"metrics": "local"})
        active = self.call("adopt", "local", self.seed["id"])
        args = ("propose", "review", "incoming", active["snapshot"], self.base,
                edits["candidate"], "--allow", "attempts", "--note", "source-17")
        result = self.call(*args)
        self.assertEqual(result, self.call(*args))
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["derivation"], "proposal")
        self.assertEqual(result["checks"], [])
        self.assertIsNone(result["workspace"])
        self.assertFalse((self.runs / "review/work").exists())
        self.assertEqual(result["outputs"], ["attempts"])
        self.call("adopt", "review", active["id"], fail=True)
        self.call(*args[:-1], "changed", fail=True)
        self.call("clean", "review")
        checked = self.call("recheck", "verify", "review", "--check", self.check)
        self.assertEqual(checked["from"], "review")
        self.assertEqual(checked["note"], "source-17")
        self.assertEqual(checked["candidate"], result["candidate"])
        self.assertEqual(checked["status"], "passed")
        self.assertEqual(self.call("status", "review"), result)
        self.assertEqual(self.call("current"), active)
        self.call("adopt", "verify", active["id"])
        restored = self.root / "result"
        subprocess.check_output([YARD, "restore", self.store, result["candidate"], restored])
        self.assertEqual((restored / "metrics").read_text(), "local\n")
        self.assertEqual((restored / "attempts").read_text(), "3\n")
        self.assertNotEqual(result["candidate"], local["candidate"])

    def test_proposal_rejects_overlap_bad_grants_and_execution(self):
        edits = self.submit("upstream", {"metrics": "on"})
        local = self.submit("local", {"metrics": "different"})
        args = ("propose", "review", "incoming", self.base, self.base, edits["candidate"])
        original = self.call("inspect")
        self.call(*args[:3], local["candidate"], *args[4:], "--allow", "metrics", fail=True)
        for flags in ((), ("--allow", ".env"), ("--allow", "../metrics"),
                      ("--allow", "timeout"), ("--check", self.check),
                      ("--allow", "metrics", "--check", self.check)):
            self.call(*args, *flags, fail=True)
        self.call("status", "review", fail=True)
        self.assertFalse((self.runs / "review").exists())
        self.assertEqual(self.call("inspect"), original)
        self.assertEqual(self.call("current"), self.seed)

    def test_racing_proposals_can_only_issue_one_version(self):
        first = self.submit("left", {"metrics": "changed"})
        second = self.submit("right", {"metrics": "different"})

        def receive(candidate):
            result = subprocess.run(
                [YARD, "propose", self.store, self.runs, "race", "incoming", self.base,
                 self.base, candidate, "--allow", "metrics"], env={"PATH": ""}, capture_output=True, timeout=20)
            return candidate, result

        with ThreadPoolExecutor(max_workers=8) as workers:
            replies = list(workers.map(receive, [first["candidate"], second["candidate"]] * 4))
        current = self.call("status", "race")
        self.assertEqual(current["status"], "unverified")
        self.assertIn(current["candidate"], (first["candidate"], second["candidate"]))
        for candidate, reply in replies:
            if candidate == current["candidate"]:
                self.assertEqual(reply.returncode, 0, reply)
                self.assertEqual(json.loads(reply.stdout), current)
            else:
                self.assertEqual((reply.returncode, reply.stdout), (1, b""))
                self.assertIn(b"different proposal", reply.stderr)
        self.assertTrue(self.call("inspect")["complete"])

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
        self.assertFalse((self.runs / "drop-other").exists())
        self.assertTrue(self.call("inspect")["complete"])
        self.assertEqual(self.call("status", "extra"), other)


if __name__ == "__main__":
    unittest.main()

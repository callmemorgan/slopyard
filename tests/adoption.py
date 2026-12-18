"""A verified snapshot and a runner's choice of it are separate facts."""

import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

YARD = Path(__file__).resolve().parents[1] / "yard"


class Adoption(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        self.runs = self.root / "project runs"
        self.inputs = self.root / "input"
        self.inputs.mkdir()
        (self.inputs / "x").write_text("before")
        self.base = subprocess.check_output(
            [YARD, "save", self.store, self.inputs], text=True
        ).strip()
        self.seed = self.call("seed", self.base)

    def invoke(self, op, *args):
        return subprocess.run(
            [YARD, op, self.store, self.runs, *args],
            capture_output=True, timeout=15, cwd=self.root, env={"PATH": ""}, check=False,
        )

    def call(self, op, *args, fail=False):
        result = self.invoke(op, *args)
        if fail:
            self.assertGreater(result.returncode, 0, result)
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
            return result.stderr
        self.assertEqual((result.returncode, result.stderr), (0, b""), result)
        if op == "history":
            return [json.loads(line) for line in result.stdout.splitlines()]
        return json.loads(result.stdout)

    def submit(self, key, value, *, base=None, checker="/bin/true"):
        flags = ["--check", checker] if checker else []
        self.call("start", key, "edit", base or self.base, "--fixed", "x", *flags)
        (self.runs / key / "work/x").write_text(value)
        return self.call("finish", key, "ready")

    def test_explicit_selection_and_redelivery_after_cleanup(self):
        self.assertEqual(self.seed["snapshot"], self.base)
        self.assertIsNone(self.seed["previous"])
        self.assertEqual(self.call("seed", self.base), self.seed)
        answer = self.submit("one", "after")
        self.assertEqual(self.call("current"), self.seed)
        self.call("clean", "one")
        self.call("seed", answer["candidate"], fail=True)
        args = ("adopt", "one", self.seed["id"])
        decision = self.call(*args)
        self.assertEqual(self.call(*args), decision)
        self.assertEqual(decision["attempt"], "one")
        self.assertEqual(decision["previous"], self.seed["id"])
        self.assertEqual(decision["snapshot"], answer["candidate"])
        self.assertEqual(self.call("current"), decision)
        self.assertEqual(self.call("history"), [decision, self.seed])
        self.assertEqual(self.call("history", self.seed["id"]), [self.seed])
        self.call("seed", self.base, fail=True)
        self.call("start", "two", "edit", decision["snapshot"], "--fixed", "x")
        self.assertEqual((self.runs / "two/work/x").read_text(), "after")

    def test_only_passed_attempts_can_advance(self):
        self.submit("bad", "failed", checker="/bin/false")
        self.submit("none", "unverified", checker=None)
        self.call("start", "open", "job", self.base)
        for key in ("bad", "none", "open", "missing", ".adoptions"):
            self.call("adopt", key, self.seed["id"], fail=True)
        self.assertEqual(self.call("history"), [self.seed])

    def test_concurrent_writers_and_stale_base(self):
        for name in ("one", "two"):
            self.submit(name, name)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda name: self.invoke("adopt", name, self.seed["id"]), ("one", "two")
            ))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        winner = self.call("current")
        self.assertEqual(self.call("history"), [winner, self.seed])
        loser = "two" if winner["attempt"] == "one" else "one"
        self.call("adopt", loser, winner["id"], fail=True)
        self.assertEqual(self.call("status", loser)["status"], "passed")
        self.assertEqual(self.call("current"), winner)

    def test_same_bytes_do_not_revalidate_a_stale_decision(self):
        self.submit("a", "before")
        self.submit("b", "before")
        self.assertEqual(self.seed["snapshot"], self.base)
        before = self.call("inspect")
        current = self.call("adopt", "a", self.seed["id"])
        self.assertNotEqual(current["id"], self.seed["id"])
        self.assertEqual(current["snapshot"], self.base)
        after = self.call("inspect")
        self.assertEqual(after["source"], before["source"])
        self.assertEqual(after["attempts"], before["attempts"])
        self.assertNotEqual(after["generation"], before["generation"])
        self.call("inspect", "--expect", before["generation"], fail=True)
        self.call("adopt", "b", self.seed["id"], fail=True)
        other = self.call("adopt", "b", current["id"])
        self.call("adopt", "a", self.seed["id"], fail=True)
        self.assertEqual(self.call("history"), [other, current, self.seed])

    def test_missing_candidate_and_damaged_decision(self):
        candidate = self.submit("test", "result")["candidate"]
        (self.store / "snapshots" / candidate).unlink()
        self.call("adopt", "test", self.seed["id"], fail=True)
        self.assertEqual(self.call("current"), self.seed)
        record = self.runs / ".adoptions/blobs" / self.seed["id"]
        record.chmod(0o600)
        record.write_bytes(b"truncated")
        self.call("current", fail=True)
        self.call("history", fail=True)
        self.call("seed", self.base, fail=True)

    def test_lost_evidence_is_visible_and_sources_still_restore(self):
        candidate = self.submit("test", "result")["candidate"]
        self.call("adopt", "test", self.seed["id"])
        (self.runs / "test/state").unlink()
        self.call("current", fail=True)
        self.call("history", fail=True)
        self.call("inspect", fail=True)
        restored = self.root / "restored"
        subprocess.check_output([YARD.with_name("yard-recover"), "restore",
                                 self.store, candidate, restored])
        self.assertEqual((restored / "x").read_text(), "result")


if __name__ == "__main__":
    unittest.main()

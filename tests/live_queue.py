"""Live, read-only coordination while workers or checks may still be active."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

from backup import ROOT, YARD, record, run, tree


class Queue(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "store"
        self.runs = self.root / "runs"
        source = self.root / "initial"
        source.mkdir()
        (source / "value").write_text("base\n")
        (source / "remove").write_text("delete me\n")
        self.base = run(YARD, "save", self.store, source).decode().strip()
        self.seed = self.call("seed", self.base)

    def call(self, op, *args):
        return record(op, self.store, self.runs, *args)

    def edit(self, key, value, checker="/bin/true", base=None):
        self.call("start", key, "task", base or self.base, "--fixed", "value", "--check", checker)
        (self.runs / key / "work/value").write_text(value)
        result = self.call("finish", key, "ready", "--note", "sensitive result")
        self.call("clean", key)
        return result

    def test_overlaps_use_only_changed_entries_on_the_observed_base(self):
        first = self.edit("a", "A")
        self.edit("a.b", "A")
        self.edit("b", "B")
        self.edit("same", "base\n")
        self.edit("failed", "C", checker="/bin/false")
        self.edit("old", "D", base=first["candidate"])
        self.call("start", "open", "unfinished", self.base, "--allow", "value")
        (self.runs / "open/work/value").write_text("unsubmitted")
        self.call("checkpoint", "open", "--note", "sensitive checkpoint")
        os.mkfifo(self.runs / "open/work/no-scan")
        for name in ("z", "c"):
            odd = os.fsdecode(b"\xff\n")
            self.call("start", name, "task", self.base, "--allow", "remove", "--allow", odd,
                      "--check", "/bin/true")
            (self.runs / name / "work" / odd).write_text(name)
            self.call("finish", name, "ready", "--output", odd, "--delete", "remove")
        original = tree(self.store)
        plain = self.call("queue")
        self.assertIsNone(plain["overlaps"])
        self.assertEqual(plain["decision"], self.seed["id"])
        self.assertIsNone(plain["selected"])
        self.assertNotIn("changes", plain["attempts"][0])
        data = run(YARD, "queue", self.store, self.runs, "--overlaps")
        for secret in (b"sensitive", b"/bin/true", b"/bin/false", b"unsubmitted", b"no-scan"):
            self.assertNotIn(secret, data)
        queue = json.loads(data)
        rows = {r["attempt"]: r for r in queue["attempts"]}
        self.assertEqual(list(rows), sorted(rows))
        self.assertEqual(rows["same"]["changes"], 0)
        self.assertEqual(rows["c"]["changes"], 2)
        self.assertTrue(rows["open"]["checkpointed"])
        self.assertFalse(rows["open"]["terminal"])
        for name in ("old", "open", "failed"):
            self.assertNotIn("changes", rows[name])
        self.assertEqual(queue["overlaps"], [
            {"path_hex": b"remove".hex(), "attempts": ["c", "z"]},
            {"path_hex": b"value".hex(), "attempts": ["a", "a.b", "b"]},
            {"path_hex": b"\xff\n".hex(), "attempts": ["c", "z"]},
        ])
        self.assertEqual(tree(self.store), original)
        self.assertTrue((self.runs / "open/work/no-scan").is_fifo())
        self.assertEqual(self.call("queue", "--overlaps"), queue)
        marker = self.runs / "unknown"
        marker.mkdir(mode=0o700)
        (marker / ".yard-attempt-v1").touch(mode=0o600)
        self.assertIn({"attempt": "unknown", "evidence": None, "status": "unknown"},
                      self.call("queue")["attempts"])

    def test_observe_while_checker_holds_the_attempt_lock(self):
        program = self.root / "check"
        program.write_text(f"#!{Path(sys.executable).resolve()}\n"
                           "import os, socket\n"
                           "with socket.socket(socket.AF_UNIX) as s:\n"
                           "    s.settimeout(12)\n"
                           "    s.connect(os.environ['QUEUE_SOCKET'])\n"
                           "    assert s.recv(1) == b'1'\n")
        program.chmod(0o700)
        self.call("start", "wait", "task", self.base, "--fixed", "value", "--check", program)
        endpoint = str(self.root / "ready")
        with socket.socket(socket.AF_UNIX) as signal:
            signal.settimeout(10)
            signal.bind(endpoint)
            signal.listen(1)
            child = subprocess.Popen([YARD, "finish", self.store, self.runs, "wait", "ready"],
                                     env={"PATH": "", "QUEUE_SOCKET": endpoint},
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                channel, _ = signal.accept()
                with channel:
                    now = subprocess.check_output([YARD, "queue", self.store, self.runs, "--overlaps"],
                                                  env={"PATH": ""}, timeout=4)
                    row = json.loads(now)["attempts"][0]
                    self.assertEqual(row["status"], "checking")
                    self.assertFalse(row["terminal"])
                    self.assertEqual(self.call("status", "wait", "--expect", row["evidence"])["status"], "checking")
                    channel.sendall(b"1")
            finally:
                out, err = child.communicate(timeout=15)
        self.assertEqual((child.returncode, err), (0, b""))
        self.assertEqual(json.loads(out)["status"], "passed")
        run(YARD, "status", self.store, self.runs, "wait", "--expect", row["evidence"], code=1)
        self.assertNotEqual(self.call("queue")["attempts"][0]["evidence"], row["evidence"])

    def test_reject_a_queue_spanning_two_different_decisions(self):
        first = self.edit("one", "new\n")
        for name in ("yard", "yard-io", "yard-recover"):
            shutil.copy2(ROOT / name, self.root / name)
        helper = self.root / "yard-run"
        helper.write_text("""#!/bin/sh
set -eu
if test "$1" = read; then
    "$REAL" adopt "$STORE" "$RUNS" one "$DECISION" > /dev/null
fi
exec "$RUN" "$@"
""")
        helper.chmod(0o700)
        env = {"PATH": "", "REAL": YARD, "STORE": self.store, "RUNS": self.runs,
               "DECISION": self.seed["id"], "RUN": ROOT / "yard-run"}
        change = subprocess.run([self.root / "yard", "queue", self.store, self.runs], capture_output=True,
                                timeout=8, env=env)
        self.assertEqual((change.returncode, change.stdout), (1, b""), change)
        self.assertIn(b"decision changed", change.stderr)
        updated = self.call("queue")
        self.assertEqual(updated["snapshot"], first["candidate"])
        self.assertEqual(updated["selected"], "one")

    def test_queue_never_confers_recovery_or_execution_authority(self):
        good = self.edit("one", "new")
        (self.store / "snapshots" / good["candidate"]).unlink()
        self.assertEqual(self.call("queue")["attempts"][0]["status"], "passed")
        for op, flags in (("queue", ("--overlaps",)), ("inspect", ())):
            run(YARD, op, self.store, self.runs, *flags, code=1)
        run(YARD, "adopt", self.store, self.runs, "one", self.seed["id"], code=1)


if __name__ == "__main__":
    unittest.main()

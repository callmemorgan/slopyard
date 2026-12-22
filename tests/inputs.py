"""Verification dependencies are local files, evidence survives their loss."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


YARD = Path(__file__).resolve().parents[1] / "yard"


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name)
        self.store, self.runs = self.site / "store", self.site / "runs"
        (self.site / "src").mkdir()
        (self.site / "src/value").write_text("before\n")
        self.base = self.run_yard("save", self.store, self.site / "src").decode().strip()
        self.seed = self.record("seed", self.base)
        self.tools = self.site / "tools"
        self.tools.mkdir()
        self.check = self.tools / "check"
        self.check.write_text('#!/bin/sh\nset -eu\n"$YARD_INPUT_CC" "$YARD_INPUT_rules"\n')
        self.check.chmod(0o700)
        self.tool = self.tools / "cc"
        self.tool.write_text('#!/bin/sh\nread -r line < "$1"\ntest "$line" = ok\n')
        self.tool.chmod(0o700)
        self.rules = self.tools / "policy = file"
        self.rules.write_text("ok\n")
        self.flags = ("--check", self.check, "--input", f"CC={self.tool}",
                      "--input", f"rules={self.rules}")

    def run_yard(self, *args, fail=False):
        result = subprocess.run([YARD, *args], capture_output=True, timeout=15,
                                env={"PATH": "", "YARD_INPUT_CC": "/wrong", "YARD_INPUT_old": "ghost",
                                     "YARD_INPUT_backup": "noise", "YARD_INPUTS": "untouched"}, cwd=self.site)
        self.assertEqual(result.returncode, int(fail), (args, result))
        if fail:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        else:
            self.assertEqual(result.stderr, b"")
        return result.stdout

    def record(self, op, *args, **kwargs):
        data = self.run_yard(op, self.store, self.runs, *args, **kwargs)
        return json.loads(data) if data else None

    def start(self, name="a"):
        state = self.record("start", name, "job", self.base, "--fixed", "value", *self.flags)
        (self.runs / name / "work/value").write_text("after\n")
        return state

    def test_only_declared_roles_reach_the_checker(self):
        self.check.write_text(
            '#!/bin/sh\nset -eu\n'
            'test -z "${YARD_INPUT_old+x}"\ntest -z "${YARD_INPUT_backup+x}"\n'
            'test "$YARD_INPUTS" = untouched\n'
            'if test -n "${YARD_INPUT_rules+x}"; then\n'
            '  "$YARD_INPUT_CC" "$YARD_INPUT_rules"\n'
            'else\n  test -z "${YARD_INPUT_CC+x}"\nfi\n')
        self.start()
        checked = self.record("finish", "a", "ready")
        self.assertEqual(checked["status"], "passed")
        # An explicit replacement suite with no inputs must drop every
        # role, including those a parent runner or shell has exported.
        clear = self.record("recheck", "b", "a", "--check", self.check)
        self.assertNotIn("inputs", clear)
        self.assertEqual(clear["status"], "passed")
        self.assertEqual(self.record("status", "a"), checked)

    def test_drift_before_during_and_after_check(self):
        start = self.start()
        self.assertEqual(start["inputs"], [
            {"name": name, "path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "executable": path == self.tool} for name, path in (("CC", self.tool), ("rules", self.rules))])
        self.rules.write_text("drift\n")
        first = self.record("finish", "a", "ready")
        self.assertEqual(first["status"], "unverified")
        self.assertEqual(first["checks"][0]["input_mismatch"], "rules")
        self.record("adopt", "a", self.seed["id"], fail=True)
        self.rules.write_text("ok\n")
        self.tool.chmod(0o600)
        mode = self.record("recheck", "mode", "a")
        self.assertEqual(mode["checks"][0]["input_mismatch"], "CC")
        self.tool.chmod(0o700)
        passed = self.record("recheck", "b", "a")
        self.assertEqual(passed["status"], "passed")
        self.assertEqual(passed["candidate"], first["candidate"])
        self.check.write_text('#!/bin/sh\n: > "$YARD_INPUT_rules"\nexit 0\n')
        changed = self.record("recheck", "c", "a", *self.flags)
        self.assertEqual(changed["status"], "unverified")
        self.assertEqual(changed["checks"][0]["input_mismatch"], "rules")
        self.record("adopt", "b", self.seed["id"], fail=True)
        self.assertEqual(self.record("current"), self.seed)
        self.assertEqual(self.record("status", "b"), passed)
        self.rules.unlink()
        self.assertEqual(self.record("recheck", "lost", "b")["status"], "unverified")
        self.assertTrue(self.record("inspect")["complete"])

    def test_independent_history_and_relocated_bindings(self):
        self.start()
        attempt = self.record("finish", "a", "ready")
        adopted = self.record("adopt", "a", self.seed["id"])
        self.start("working")
        self.record("checkpoint", "working")
        before = self.record("inspect")
        self.assertNotIn(str(self.site), json.dumps(before))
        self.assertEqual(before["attempts"][0]["inputs"],
                         [{k: v for k, v in item.items() if k != "path"} for item in attempt["inputs"]])
        replacement = self.site / "replacement"
        self.tools.rename(replacement)
        self.assertEqual(self.record("current"), adopted)
        self.assertEqual(self.record("adopt", "a", self.seed["id"]), adopted)
        self.assertEqual(self.record("inspect"), before)
        for mode in ("full", "incremental"):
            vault = self.site / mode
            dest = self.site / (mode + "-restore")
            flags = [] if mode == "full" else ["--incremental"]
            receipt = self.record("backup", vault, *flags)
            self.run_yard("restore-runner", vault, receipt["generation"], dest)
            self.assertEqual(json.loads(self.run_yard("inspect", dest / "store", dest / "runs")), before)
        self.store, self.runs = dest / "store", dest / "runs"
        flags = ("--rebind", replacement / self.check.name,
                 "--input", f"rules={replacement / self.rules.name}",
                 "--input", f"CC={replacement / self.tool.name}")
        for op, args in (("resume", ["working"]), ("recheck", ["a"]),
                         ("replay", ["a", "job", self.base]), ("undo", ["a", "job", attempt["candidate"]])):
            self.record(op, "bad", *args, *flags[:-2], fail=True)
            self.record(op, "bad", *args, *flags[:-1], f"CC={replacement / self.check.name}", fail=True)
            self.assertFalse((self.runs / "bad").exists())
            fresh = self.record(op, op, *args, *flags)
            if op == "resume":
                fresh = self.record("finish", op, "ready")
            self.assertEqual(fresh["status"], "passed")
        self.assertEqual(self.record("status", "a"), attempt)
        self.assertTrue(self.record("inspect")["complete"])

    def test_bad_input_never_reserves_a_name(self):
        fifo = self.tools / "pipe"
        os.mkfifo(fifo)
        before = self.record("inspect")
        for value in ("", "a", "a=/", "a=relative", "a=\n", "=a", f"CC={self.rules}",
                      f"other={self.site}/absent", f"bad name={self.rules}", f"1bad={self.rules}",
                      f"pipe={fifo}", f"{'a'*65}={self.rules}"):
            self.record("start", "bad", "job", self.base, *self.flags, "--input", value, fail=True)
        self.record("start", "bad", "job", self.base, "--input", f"file={self.tool}", fail=True)
        self.assertEqual(self.record("inspect"), before)
        self.assertFalse((self.runs / "bad").exists())

    def test_record_validation_and_parent_pin_consistency(self):
        self.start()
        self.record("checkpoint", "a")
        self.record("resume", "b", "a")
        state = self.runs / "b/state"
        raw = state.read_bytes()
        fields = raw[65:].split(b"\0")
        begin = fields.index(b"input")
        for index, value in ((begin+1, b"rules"), (begin+2, b"relative"), (begin+3, b"xBAD"),
                             (begin+3, b"f" + b"0"*64), (begin+3, b"z" + b"0"*64)):
            invalid = fields.copy()
            invalid[index] = value
            payload = b"\0".join(invalid)
            state.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
            self.record("inspect", fail=True)
        state.write_bytes(raw)
        self.assertTrue(self.record("inspect")["complete"])


if __name__ == "__main__":
    unittest.main()

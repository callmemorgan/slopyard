"""Exercise the contributor workflow against a disposable local Git mirror."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


class ProjectCase(unittest.TestCase):
    git_ops = frozenset(("seed", "patch", "verify-mirror", "github"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "test mirror"
        (self.repo / "tests").mkdir(parents=True)
        for name in ("dev", "yard_git.py", "yard", "yard-io", "yard-recover", "yard-run"):
            shutil.copy2(PROJECT / name, self.repo / name)
        self.runs = self.repo / ".yard-runs"
        self.checks = [self.repo / "tests" / name for name in ("check-snapshots", "check-agents")]
        # Small substitutes for the two project suites. Each checker gets its
        # own restore and must never see workspace scratch or prior check output.
        for program in self.checks:
            program.write_text("#!/bin/sh\nset -eu\ntest ! -e scratch\n: > scratch\ntest ! -e fail\n")
            program.chmod(0o755)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Yard Test")
        self.git("config", "user.email", "yard@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "source").write_text("old\n")
        (self.repo / "drop").write_bytes(b"drop\0")
        (self.repo / "private").write_text("keep out of history")
        self.git("add", "source", "drop")
        self.git("commit", "-qm", "initial")
        self.seed = self.dev("seed")

    def git(self, *args, data=None):
        return subprocess.check_output(["git", *args], cwd=self.repo, input=data)

    def run_dev(self, *args):
        env = os.environ.copy()
        if args[0] not in self.git_ops:
            env["PATH"] = ""
        return subprocess.run([sys.executable, self.repo / "dev", *args], check=False,
                              env=env, cwd=self.repo.parent, capture_output=True, timeout=30)

    def dev(self, *args, fail=False):
        result = self.run_dev(*args)
        if fail:
            self.assertGreater(result.returncode, 0, result)
            if args[0] == "patch":
                self.assertEqual(result.stdout, b"")
            return result
        self.assertEqual(result.returncode, 0, result)
        if args[0] == "patch" or args[:2] == ("github", "diff"):
            return result.stdout
        return json.loads(result.stdout)


class Development(ProjectCase):
    def test_next_task_precedes_publication(self):
        self.assertEqual(self.dev("verify-mirror"), self.seed)
        self.dev("start", "a", "source")
        work = self.runs / "a/work"
        self.assertFalse((work / "private").exists())
        (work / "source").write_text("new\n")
        (work / "scratch").touch()
        self.dev("checkpoint", "a")
        self.dev("finish", "a")
        self.dev("clean", "a")
        chosen = self.dev("adopt", "a")
        self.assertEqual(self.dev("adopt", "a"), chosen)
        self.dev("start", "b", "--allow", "bin file", "--allow", "drop")
        work = self.runs / "b/work"
        self.assertEqual((work / "source").read_text(), "new\n")
        self.assertFalse((work / "scratch").exists())
        binary = work / "bin file"
        binary.write_bytes(b"\0\xff\n")
        binary.chmod(0o755)
        self.dev("finish", "b", "ready", "--delete", "drop", "--output", "bin file")
        final = self.dev("adopt", "b")
        self.assertEqual((self.repo / "source").read_text(), "old\n")
        self.dev("verify-mirror", fail=True)
        for decision in (chosen, final):
            patch = self.dev("patch", decision["id"])
            self.assertNotIn(b"scratch", patch)
            self.assertEqual(self.git("diff", "--cached"), b"")
            self.git("apply", "--index", "-", data=patch)
            self.git("commit", "-qm", "mirror")
            self.assertEqual(self.dev("verify-mirror", decision["id"]), decision)
        self.assertEqual(self.dev("patch"), b"")
        self.assertTrue((self.repo / "bin file").stat().st_mode & 0o111)
        self.assertFalse((self.repo / "drop").exists())
        self.assertEqual((self.repo / "private").read_text(), "keep out of history")

    def test_failure_and_displaced_checks(self):
        self.dev("start", "bad", "fail")
        (self.runs / "bad/work/fail").touch()
        failure = self.dev("finish", "bad", fail=True)
        self.assertEqual(json.loads(failure.stdout)["status"], "failed")
        self.dev("adopt", "bad", fail=True)
        self.dev("start", "a", "source")
        self.dev("finish", "a")
        self.checks[0].write_text("#!/bin/sh\nexit 0\n")
        self.dev("adopt", "a", fail=True)
        self.assertEqual(self.dev("current"), self.seed)

    def test_stale_attempt_is_not_retargeted(self):
        for name in ("old", "new"):
            self.dev("start", name, "source")
            self.dev("finish", name)
        current = self.dev("adopt", "new")
        self.dev("adopt", "old", fail=True)
        self.assertEqual(self.dev("current"), current)

    def test_replay_then_selective_undo(self):
        for name in ("source", "drop"):
            self.dev("start", name, name)
            (self.runs / name / "work" / name).write_text("changed\n")
            self.dev("finish", name)
            self.dev("clean", name)
        self.dev("adopt", "source")
        self.dev("undo", "orphan", "drop", fail=True)
        self.dev("adopt", "drop", fail=True)
        combined = self.dev("replay", "both", "drop")
        self.assertEqual(combined["status"], "passed")
        self.dev("adopt", "both")
        inverse = self.dev("undo", "inverse", "source")
        self.assertEqual(inverse["candidate"], self.dev("status", "drop")["candidate"])
        self.assertEqual(self.dev("current")["snapshot"], combined["candidate"])
        self.dev("adopt", "inverse")
        self.assertEqual(self.dev("current")["snapshot"], inverse["candidate"])

    def test_undo_catches_an_intervening_change_even_if_the_bytes_return(self):
        for name, value in (("a", "new"), ("b", "other"), ("c", "new")):
            self.dev("start", name, "source")
            (self.runs / name / "work/source").write_text(value)
            self.dev("finish", name)
            self.dev("adopt", name)
        self.dev("undo", "undo-a", "a", fail=True)
        self.assertEqual(self.dev("current")["attempt"], "c")

    def test_empty_directory_prevents_export(self):
        self.dev("start", "add", "empty", "source")
        (self.runs / "add/work/empty").mkdir()
        (self.runs / "add/work/source").write_text("new\n")
        self.dev("finish", "add")
        self.dev("adopt", "add")
        self.dev("patch", fail=True)
        self.assertEqual((self.repo / "source").read_text(), "old\n")

    def test_dirty_or_divergent_mirror(self):
        self.dev("start", "a", "source")
        (self.runs / "a/work/source").write_text("proposed\n")
        self.dev("finish", "a")
        self.dev("adopt", "a")
        self.dev("patch", "0" * 64, fail=True)
        (self.repo / "source").write_text("local\n")
        self.dev("patch", fail=True)
        self.git("commit", "-aqm", "independent")
        self.dev("patch", fail=True)
        self.assertEqual((self.repo / "source").read_text(), "local\n")


class Inspection(ProjectCase):
    """Project readiness comes from the adopted snapshot, never the checkout."""

    def setUp(self):
        super().setUp()
        self.store = self.repo / ".yard"
        self.tree = self.repo.parent / "slop source"
        self.tree.mkdir()
        (self.tree / "slopc.c").write_text("int main(void) { return 0; }\n")
        # Any compiler or checker run during inspection would leave this behind.
        self.sentinel = self.repo.parent / "executed"
        self.compiler = self.save(self.repo.parent / "elsewhere")

    def save(self, store):
        return subprocess.check_output([self.repo / "yard", "save", store, self.tree]).decode().strip()

    def native(self):
        result = subprocess.run([self.repo / "yard", "inspect", self.store, self.runs],
                                capture_output=True, check=False, timeout=30)
        self.assertIn(result.returncode, (0, 2), result)
        return json.loads(result.stdout)

    def inspect(self, *args, code=0):
        for program in self.checks:
            program.write_text(f"#!/bin/sh\n: > '{self.sentinel}'\n")
        result = self.run_dev("inspect", *args)
        self.assertFalse(self.sentinel.exists())
        self.assertEqual(result.returncode, code, result)
        if code == 1:
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr, result)
            return result
        report = json.loads(result.stdout)
        project = report.pop("project")
        # Every native field passes through unchanged.
        self.assertEqual(report, self.native())
        self.assertIs(report["complete"], True)
        self.assertEqual(report["snapshot"], self.dev("current")["snapshot"])
        self.assertEqual(project["type"], "project.v1")
        self.assertIs(project["ready"], code == 0)
        self.assertEqual(project["status"], "ready" if code == 0 else "incomplete")
        self.assertEqual(project["compiler"]["pin"], "slop.snapshot")
        return report, project

    def adopt_pin(self, name, content=None, link=None):
        for program in self.checks:
            program.write_text("#!/bin/sh\nexit 0\n")
        self.dev("start", name, "slop.snapshot")
        pin = self.runs / name / "work/slop.snapshot"
        pin.unlink(missing_ok=True)
        if link is None:
            pin.write_bytes(content)
        else:
            pin.symlink_to(link)
        self.dev("finish", name)
        return self.dev("adopt", name)

    def hide_git(self):
        (self.repo / ".git").rename(self.repo.parent / "git-away")

    def test_missing_pin_ignores_the_live_checkout(self):
        self.save(self.store)
        (self.repo / "slop.snapshot").write_text(self.compiler + "\n")
        self.hide_git()
        report, project = self.inspect(code=2)
        self.assertEqual(report["snapshot"], self.seed["snapshot"])
        self.assertIn(self.compiler, report["source"]["snapshots"])
        self.assertEqual(project["reason"], "compiler-pin-missing")
        self.assertTrue(project["action"])
        self.assertEqual(project["compiler"],
                         {"pin": "slop.snapshot", "blob": None, "snapshot": None, "available": False})

    def test_missing_external_compiler_then_resolved_with_git_absent(self):
        self.adopt_pin("pin", (self.compiler + "\n").encode())
        self.hide_git()
        (self.repo / "slop.snapshot").unlink(missing_ok=True)
        report, project = self.inspect(code=2)
        self.assertNotIn(self.compiler, report["source"]["snapshots"])
        self.assertEqual(project["reason"], "compiler-snapshot-missing")
        self.assertTrue(project["action"])
        blob = hashlib.sha256((self.compiler + "\n").encode()).hexdigest()
        self.assertEqual(project["compiler"], {"pin": "slop.snapshot", "blob": blob,
                                               "snapshot": self.compiler, "available": False})
        # Storing the compiler source resolves the pin without another adoption.
        self.save(self.store)
        report, project = self.inspect()
        self.assertIn(self.compiler, report["source"]["snapshots"])
        self.assertEqual((project["reason"], project["action"]), (None, None))
        self.assertEqual(project["compiler"], {"pin": "slop.snapshot", "blob": blob,
                                               "snapshot": self.compiler, "available": True})
        self.assertEqual(self.inspect("--expect", report["generation"])[0], report)
        self.inspect("--expect", "0" * 64, code=1)
        self.inspect("--expect", code=1)

    def test_changed_checkout_does_not_change_the_answer(self):
        self.save(self.store)
        self.adopt_pin("pin", (self.compiler + "\n").encode())
        before = self.inspect()
        other = hashlib.sha256(b"other").hexdigest()
        (self.repo / "slop.snapshot").write_text(other + "\n")
        (self.repo / "source").write_text("edited\n")
        self.git("commit", "-qam", "live change")
        self.assertEqual(self.inspect(), before)

    def test_malformed_pin_fails_closed(self):
        self.save(self.store)
        good = self.compiler.encode()
        cases = {"no-lf": good, "upper": good.upper() + b"\n", "extra": good + b"\n\n",
                 "two": good + b"\n" + good + b"\n", "empty": b"", "long": b"0" * 8192}
        for name, content in cases.items():
            with self.subTest(name):
                self.adopt_pin(name, content)
                self.inspect(code=1)
        self.adopt_pin("link", link="source")
        self.inspect(code=1)


if __name__ == "__main__":
    unittest.main()

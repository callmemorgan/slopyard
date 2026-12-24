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
        # Small toolchain substitutes. Each relocated installation moves
        # these with its checkers, independent of the host's compiler.
        slop = self.repo / ".toolchain/sloplang"
        (slop / "build").mkdir(parents=True)
        for filename in ("slop", "build/slopc", "build/cc"):
            tool = slop / filename
            tool.write_text(f"#!/bin/sh\n# {filename}\nexit 0\n")
            tool.chmod(0o755)
        for name in ("dev", "yard_bundle.py", "yard_project.py", "yard_git.py", "yard_private.py",
                     "yard", "yard-io", "yard-recover", "yard-run"):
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
        env.pop("SLOP_DIR", None)
        env.pop("SLOPC", None)
        env["CC"] = str(self.repo / ".toolchain/sloplang/build/cc")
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
    def test_release_rejects_stale_trust_or_missing_compiler_before_build(self):
        dest = self.repo.parent / "kit"
        self.dev("release", dest, fail=True)
        bad = self.dev("release", dest, "--trust", "0" * 64, fail=True)
        self.assertIn(b"exact adopted source", bad.stderr)
        no_pin = self.dev("release", dest, "--trust", self.seed["snapshot"], fail=True)
        self.assertIn(b"no compiler pin", no_pin.stderr)
        self.assertFalse(dest.exists())
        self.assertEqual(self.dev("current"), self.seed)

    def test_offer_review_and_adoption_without_git(self):
        # Two independent installations start with a common file but
        # different local state. No adapter or network operation is needed.
        self.dev("start", "outgoing", "source")
        (self.runs / "outgoing/work/source").write_text("offered\n")
        sender = self.dev("finish", "outgoing")
        delivery = self.dev("offer", "outgoing", "handoff")
        files = self.repo.parent / "other-source"
        files.mkdir()
        (files / "source").write_text("old\n")
        (files / "local").write_text("unrelated\n")
        second = self.repo.parent / "second installation"
        shutil.copytree(self.repo, second, ignore=shutil.ignore_patterns(".git", ".yard", ".yard-runs"))
        shutil.rmtree(self.repo)
        self.repo, self.runs = second, second / ".yard-runs"
        base = subprocess.check_output([second / "yard", "save", second / ".yard", files]).decode().strip()
        seed = self.dev("seed", base)
        self.dev("receive", "wrong", "handoff", "--expect", "0"*64, fail=True)
        self.assertFalse((self.runs / "wrong").exists())
        incoming = self.dev("receive", "inbox", "handoff", "--expect", delivery["id"])
        self.assertNotEqual(incoming["candidate"], sender["candidate"])
        self.assertEqual(incoming["status"], "unverified")
        self.assertEqual(self.dev("current"), seed)
        review = self.dev("review", "inbox", "--restore", "preview")
        self.assertEqual(review["offer"], delivery["id"])
        self.assertEqual(review["candidate"], incoming["candidate"])
        self.assertEqual(len(review["changes"]), 1)
        preview = second.parent / "preview"
        self.assertEqual((preview / "local").read_text(), "unrelated\n")
        self.assertEqual((preview / "source").read_text(), "offered\n")
        self.dev("review", "inbox", "--restore", "preview", fail=True)
        self.dev("adopt", "inbox", fail=True)
        self.dev("recheck", "early", "inbox", "--refresh-inputs", fail=True)
        self.dev("check", "early", "inbox", "--trust", sender["candidate"], fail=True)
        self.assertFalse((self.runs / "early").exists())
        checked = self.dev("check", "verified", "inbox", "--trust", review["candidate"])
        self.assertEqual(checked["offer"], delivery["id"])
        self.assertTrue(self.dev("evidence", "verified")["match"])
        self.assertEqual(self.dev("adopt", "verified")["snapshot"], review["candidate"])
        self.dev("check", "stale", "inbox", "--trust", review["candidate"], fail=True)
        self.assertFalse((self.runs / "stale").exists())
        self.assertEqual(self.dev("undo", "back", "verified")["candidate"], base)

    def test_compiler_evidence_and_deliberate_recheck(self):
        compiler = self.repo / ".toolchain/sloplang/build/slopc"
        self.dev("start", "test", "source")
        first = self.dev("finish", "test")
        self.assertEqual([i["name"] for i in first["inputs"]], ["CC", "SLOP", "SLOPC"])
        self.assertTrue(self.dev("evidence", "test")["match"])
        compiler.write_text("#!/bin/sh\nexit 1\n")
        diff = self.dev("evidence", "test", fail=True)
        self.assertEqual(diff.returncode, 2)
        report = json.loads(diff.stdout)
        self.assertEqual(report["verdict"], "passed")
        self.assertFalse(report["match"])
        self.assertEqual([i["status"] for i in report["inputs"]], ["match", "match", "changed"])
        self.dev("adopt", "test", fail=True)
        self.dev("recheck", "mismatch", "test", fail=True)
        self.assertFalse((self.runs / "mismatch").exists())
        updated = self.dev("recheck", "fresh", "test", "--refresh-inputs")
        self.assertEqual(updated["candidate"], first["candidate"])
        self.assertEqual(updated["inputs"][-1]["sha256"], report["inputs"][-1]["current"])
        self.assertTrue(self.dev("evidence", "fresh")["match"])
        self.dev("adopt", "fresh")
        self.assertEqual(self.dev("status", "test"), first)

    def test_evidence_survives_a_missing_compiler_command(self):
        self.dev("start", "build", "source")
        attempt = self.dev("finish", "build")
        env = {"PATH": "", "CC": "missing-c-compiler", "SLOPC": "missing-slopc"}
        def missing(*args):
            return subprocess.run([sys.executable, self.repo / "dev", *args],
                                  cwd=self.repo.parent, capture_output=True, env=env, timeout=30)
        observation = missing("evidence", "build")
        self.assertEqual((observation.returncode, observation.stderr), (2, b""), observation)
        report = json.loads(observation.stdout)
        self.assertFalse(report["match"])
        self.assertEqual(report["verdict"], "passed")
        roles = {item["name"]: item for item in report["inputs"]}
        self.assertEqual(roles["SLOP"]["status"], "match")
        for name in ("CC", "SLOPC"):
            self.assertEqual(roles[name]["status"], "unavailable")
            self.assertIsNone(roles[name]["current"])
            self.assertIsNotNone(roles[name]["recorded"])
        self.assertEqual(missing("start", "bad", "source").returncode, 1)
        self.assertFalse((self.runs / "bad").exists())
        self.assertEqual(self.dev("status", "build"), attempt)

    def test_local_checks_ignore_external_deadline(self):
        from unittest.mock import patch

        with patch.dict(os.environ, {"YARD_CHECK_TIMEOUT_SECONDS": "invalid"}):
            self.dev("start", "local", "source")
            self.assertEqual(self.dev("finish", "local")["status"], "passed")

    def test_next_task_precedes_publication(self):
        self.assertEqual(self.dev("verify-mirror"), self.seed)
        goal = "Update the source, not the notes"
        self.assertEqual(self.dev("start", "a", "--goal", goal, "source")["goal"], goal)
        self.dev("start", "none", "--goal", goal, fail=True)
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

    def test_relocated_installation_rebinds_project_checks(self):
        # Distinct bytes make both digest and positional rebinding observable.
        for number, program in enumerate(self.checks):
            program.write_text(program.read_text() + f"# check {number}\n")
        self.dev("start", "first", "source")
        (self.runs / "first/work/source").write_text("first\n")
        first = self.dev("finish", "first")
        self.dev("adopt", "first")
        self.dev("start", "other", "drop")
        (self.runs / "other/work/drop").write_text("other\n")
        other = self.dev("finish", "other")
        self.dev("start", "saved", "source")
        (self.runs / "saved/work/source").write_text("checkpoint\n")
        saved = self.dev("checkpoint", "saved")

        old_repo, old_checks = self.repo, self.checks
        (self.repo / ".git").rename(self.repo.parent / "git-away")
        self.repo = self.repo.parent / "relocated mirror"
        old_repo.rename(self.repo)
        self.runs = self.repo / ".yard-runs"
        self.checks = [self.repo / "tests" / program.name for program in old_checks]
        self.assertFalse(old_repo.exists())
        self.assertFalse(any(program.exists() for program in old_checks))

        original = self.checks[0].read_bytes()
        self.checks[0].write_text("#!/bin/sh\nexit 0\n# wrong bytes\n")
        self.dev("resume", "mismatch", "saved", fail=True)
        self.checks[0].write_bytes(original)
        displaced = self.repo.parent / "displaced-check"
        self.checks[1].rename(displaced)
        self.dev("resume", "missing-check", "saved", fail=True)
        displaced.replace(self.checks[1])

        resumed = self.dev("resume", "continued", "saved")
        self.assertEqual(resumed["resumed_from"], saved["checkpoint"])
        self.assertEqual((self.runs / "continued/work/source").read_text(), "checkpoint\n")
        (self.runs / "continued/work/source").write_text("continued\n")
        self.assertEqual(self.dev("finish", "continued")["status"], "passed")
        chosen = self.dev("adopt", "continued")
        self.assertEqual(self.dev("current"), chosen)

        # A historical attempt can be verified afresh, but rechecking does not
        # make its original job current or rewrite the old evidence.
        fresh = self.dev("recheck", "fresh-first", "first")
        self.assertEqual((fresh["status"], fresh["candidate"]), ("passed", first["candidate"]))
        self.dev("adopt", "fresh-first", fail=True)
        self.assertEqual(self.dev("current"), chosen)

        combined = self.dev("replay", "combined", "other")
        self.assertEqual(combined["status"], "passed")
        chosen = self.dev("adopt", "combined")
        inverse = self.dev("undo", "inverse", "continued")
        self.assertEqual(inverse["status"], "passed")
        chosen = self.dev("adopt", "inverse")
        self.dev("undo", "bad-inverse", "first", fail=True)
        self.assertEqual(self.dev("current"), chosen)
        self.assertEqual(self.dev("status", "first"), first)
        self.assertEqual(self.dev("status", "other"), other)
        self.assertEqual(self.dev("status", "saved"), saved)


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

    def stored_tree(self):
        return {str(path.relative_to(self.store)): None if path.is_dir() else path.read_bytes()
                for path in self.store.rglob("*")}

    def test_compiler_save_and_restore_use_the_adopted_pin(self):
        # Either executable would leave a marker if recovery tried to run it.
        for name in ("slop", "slopc"):
            program = self.tree / name
            program.write_text(f"#!/bin/sh\n: > '{self.sentinel}'\n")
            program.chmod(0o755)
        self.compiler = self.save(self.repo.parent / "trusted compiler")
        self.adopt_pin("compiler-pin", (self.compiler + "\n").encode())
        self.hide_git()
        (self.repo / "slop.snapshot").write_text("0" * 64 + "\n")
        decision = self.dev("current")
        before = self.stored_tree()
        missing = self.repo.parent / "missing"
        self.dev("compiler", "restore", missing, fail=True)
        self.assertFalse(missing.exists())

        wrong = self.repo.parent / "wrong compiler"
        shutil.copytree(self.tree, wrong)
        (wrong / "slopc.c").write_text("int wrong;\n")
        self.dev("compiler", "save", wrong, fail=True)
        self.assertEqual(self.stored_tree(), before)
        self.dev("compiler", "save", self.repo.parent / "absent compiler", fail=True)
        self.assertEqual(self.stored_tree(), before)

        saved = self.dev("compiler", "save", self.tree)
        self.assertEqual(saved["snapshot"], self.compiler)
        self.dev("compiler", "restore", self.runs / "misplaced", fail=True)
        self.assertFalse((self.runs / "misplaced").exists())
        (self.tree / "slopc.c").write_text("int changed;\n")
        occupied = self.repo.parent / "occupied"
        occupied.mkdir()
        marker = occupied / "keep"
        marker.write_text("keep\n")
        self.dev("compiler", "restore", occupied, fail=True)
        self.assertEqual(list(occupied.iterdir()), [marker])
        self.assertEqual(marker.read_text(), "keep\n")

        restored = self.repo.parent / "restored compiler"
        reply = self.dev("compiler", "restore", restored)
        self.assertEqual(reply["snapshot"], self.compiler)
        roundtrip = subprocess.check_output(
            [self.repo / "yard", "save", self.repo.parent / "roundtrip store", restored]
        ).decode().strip()
        self.assertEqual(roundtrip, self.compiler)
        self.assertFalse(self.sentinel.exists())
        self.assertEqual(self.dev("current"), decision)

    def test_compiler_commands_require_an_adopted_pin(self):
        before = self.stored_tree()
        decision = self.dev("current")
        self.dev("compiler", "save", self.tree, fail=True)
        self.assertEqual(self.stored_tree(), before)
        restored = self.repo.parent / "without pin"
        self.dev("compiler", "restore", restored, fail=True)
        self.assertFalse(restored.exists())
        self.assertEqual(self.stored_tree(), before)
        self.assertEqual(self.dev("current"), decision)

    def test_project_backup_and_independent_restore(self):
        self.adopt_pin("pin", (self.compiler + "\n").encode())
        vault = self.repo.parent / "vault"
        pool = self.repo.parent / "incremental vault"
        self.dev("backup", pool, "--incremental", fail=True)
        self.assertFalse(pool.exists())
        self.dev("backup", vault, fail=True)
        self.assertFalse(vault.exists())
        self.dev("compiler", "save", self.tree)
        self.dev("start", "work", "source")
        (self.runs / "work/work/source").write_text("at checkpoint\n")
        checkpoint = self.dev("checkpoint", "work")["checkpoint"]
        self.hide_git()
        (self.repo / "yard_git.py").unlink()
        before = self.dev("inspect")
        self.dev("backup", vault, "--expect", "0" * 64, fail=True)
        self.assertFalse(vault.exists())
        saved = self.dev("backup", vault, "--expect", before["generation"])
        self.assertEqual(saved["generation"], before["generation"])
        for flags in (("--incremental", "--incremental"), ("--dry-run",),
                      ("--incremental", "--expect", "0" * 64)):
            self.dev("backup", pool, *flags, fail=True)
        plan = self.dev("backup", pool, "--incremental", "--dry-run")
        self.assertFalse(pool.exists())
        copied = self.dev("backup", pool, "--expect", saved["generation"], "--incremental")
        self.assertEqual(copied["copied_bytes"], plan["missing_bytes"])
        self.assertGreater(copied["copied_bytes"], 0)
        self.assertTrue((pool / ".yard-pool-v1/store/snapshots" / self.compiler).is_file())
        self.dev("--runner", vault / saved["generation"], "inspect", fail=True)
        dest = self.repo.parent / "second runner"
        subprocess.check_output([self.repo / "yard", "restore-runner", vault,
                                 saved["generation"], dest], env={"PATH": ""})

        def worker(*args, **kw):
            return self.dev("--runner", dest, *args, **kw)

        self.assertEqual(worker("inspect"), before)
        again = worker("backup", pool, "--incremental")
        self.assertEqual((again["generation"], again["copied_objects"]), (saved["generation"], 0))
        worker("github", "publish", fail=True)
        worker("compiler", "restore", self.repo.parent / "recovered slop")
        resume = worker("resume", "again", "work")
        self.assertEqual(resume["resumed_from"], checkpoint)
        self.assertEqual(worker("finish", "again")["status"], "passed")
        adopted = worker("adopt", "again")
        self.assertEqual(adopted["previous"], before["decision"])
        second = worker("backup", vault)
        self.assertNotEqual(second["generation"], saved["generation"])
        self.assertEqual(self.dev("inspect"), before)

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

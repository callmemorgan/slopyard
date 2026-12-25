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

    def test_usage_log_covers_this_runner_and_its_restored_copy(self):
        for place in (self.repo / "usage.jsonl", self.repo / ".yard/log", self.runs / "log"):
            refused = self.dev("usage", "--log", place, fail=True)
            self.assertIn(b"keep exports separate", refused.stderr)
            self.assertFalse(place.exists())
        first = self.dev("usage", "--log", "usage.jsonl")
        self.assertEqual((first["seed"], first["log"]["entries"]), (self.seed["id"], 1))
        saved = self.dev("backup", "vault", "--incremental", fail=True)
        self.assertIn(b"compiler-pin-missing", saved.stderr)
        site = self.repo.parent
        saved = json.loads(subprocess.check_output(
            [self.repo / "yard", "backup", self.repo / ".yard", self.runs, site / "vault", "--incremental"]))
        subprocess.check_output(
            [self.repo / "yard", "restore-runner", site / "vault", saved["generation"], site / "restored"])
        self.dev("--runner", "restored", "usage", "--log", "restored/log", fail=True)
        again = self.dev("--runner", "restored", "usage", "--log", "usage.jsonl")
        self.assertEqual((again["log"]["entries"], again["source"]["total"]), (2, first["source"]["total"]))
        self.assertEqual(again["log"]["since_previous"]["growth"]["source"]["total"], {"objects": 0, "bytes": 0})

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

        seen = self.repo.parent / "limit"
        self.checks[0].write_text(f"#!/bin/sh\nprintf %s \"$YARD_CHECK_TIMEOUT_SECONDS\" > '{seen}'\n")
        with patch.dict(os.environ, {"YARD_CHECK_TIMEOUT_SECONDS": "invalid"}):
            self.dev("start", "local", "source")
            self.assertEqual(self.dev("finish", "local")["status"], "passed")
        self.assertEqual(seen.read_text(), "180")

    def test_recheck_after_the_project_checks_change(self):
        self.dev("start", "slow", "source")
        (self.runs / "slow/work/source").write_text("new\n")
        self.checks[1].write_text(self.checks[1].read_text() + 'read -r value < source\ntest "$value" = new\n')
        done = self.dev("finish", "slow", fail=True)
        self.assertEqual([c["result"] for c in json.loads(done.stdout)["checks"]], ["passed", "unavailable"])
        self.dev("adopt", "slow", fail=True)
        for flags in ((), ("--refresh-inputs",)):
            self.assertIn(b"--refresh-checks", self.dev("recheck", "again", "slow", *flags, fail=True).stderr)
        self.assertFalse((self.runs / "again").exists())
        fresh = self.dev("recheck", "again", "slow", "--refresh-checks")
        self.assertEqual((fresh["status"], fresh["candidate"]), ("passed", json.loads(done.stdout)["candidate"]))
        self.assertEqual(fresh["checks"][1]["sha256"], hashlib.sha256(self.checks[1].read_bytes()).hexdigest())
        self.dev("adopt", "again")

    def test_a_reconciliation_survives_new_project_checks(self):
        self.result("one", {"source": "one\n"})
        self.dev("start", "two", "source")
        (self.runs / "two/work/source").write_text("two\n")
        self.checks[0].write_text(self.checks[0].read_text() + "test -s source\n")
        # A result that was in progress has to pass before it can take part.
        self.dev("finish", "two", fail=True)
        self.assertIn(b"not a passing local result", self.dev("reconcile", "merge", "one", "two", fail=True).stderr)
        self.dev("recheck", "fresh", "two", "--refresh-checks")
        self.dev("reconcile", "merge", "one", "fresh")
        (self.runs / "merge/work/source").write_text("both\n")
        self.checks[0].write_text(self.checks[0].read_text() + 'read -r value < source\ntest "$value" = both\n')
        self.dev("finish", "merge", "ready", "--output", "source", "--note", "Both fit", fail=True)
        self.assertEqual(self.dev("recheck", "again", "merge", "--refresh-checks")["status"], "passed")
        seen = self.dev("review", "again")
        self.assertEqual((seen["reconciliation"], seen["explanation"]), ("merge", "Both fit"))
        self.assertEqual([(row["path"], row["outcome"], row["contributors"]) for row in seen["contributions"]],
                         [("source", "reworked", ["fresh", "one"])])
        self.dev("adopt", "again")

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

    def result(self, name, values, *goal, note="", job=None, checkpoint=None):
        """A passing answer. A job starts it natively, outside the helper."""
        words = [word for path in values for word in ("--allow", path)]
        if job:
            checks = [word for program in self.checks for word in ("--check", program)]
            self.native("start", name, *job, *words, *checks, *self.inputs())
        else:
            self.dev("start", name, *goal, *words)
        chosen = []
        for path, value in values.items():
            target = self.runs / name / "work" / path
            if value is None:
                target.unlink()
            else:
                target.parent.mkdir(exist_ok=True)
                target.write_text(value)
            chosen += ["--delete" if value is None else "--output", path]
        if checkpoint:
            self.dev("checkpoint", name, "--note", checkpoint)
        finish = ("finish", name, "ready", *chosen, *(("--note", note) if note else ()))
        return self.native(*finish) if job else self.dev(*finish)

    def inputs(self):
        slop = self.repo / ".toolchain/sloplang"
        tools = {"CC": slop / "build/cc", "SLOP": slop / "slop", "SLOPC": slop / "build/slopc"}
        return [word for name, path in tools.items() for word in ("--input", f"{name}={path}")]

    def native(self, op, *args):
        done = subprocess.run([self.repo / "yard", op, self.repo / ".yard", self.runs, *args], check=False,
                              env={"PATH": ""}, cwd="/", input=b"", capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done)
        return json.loads(done.stdout)

    def test_reconcile_and_adopt_competing_results(self):
        for name, goal in (("first", "rename it"), ("second", "explain it")):
            self.result(name, {"source": name + "\n", name: name + "\n"}, "--goal", goal, note="did " + goal,
                        checkpoint="halfway " + name)
            self.dev("clean", name)
        self.dev("combine", "both", "first", "second", fail=True)
        self.dev("reconcile", "alone", "first", fail=True)
        self.assertEqual([row["path"] for row in self.dev("queue", "--overlaps")["overlaps"]], ["source"])
        task = self.dev("reconcile", "merge", "second", "first", "--goal", "one source", "--allow", "notes",
                        "--allow", "caller")
        self.assertEqual([check["result"] for check in task["checks"]], [None, None])
        self.assertIn("merge", self.dev("queue", "--overlaps")["current"]["open"])
        folder = self.repo.parent / "brief"
        brief = self.dev("brief", "merge", "--restore", folder)
        self.assertEqual(brief["workspace"], str(self.runs / "merge/work"))
        self.assertEqual([(row["path"], [c["change"] for c in row["contributions"]]) for row in brief["contested"]],
                         [("source", ["edit", "edit"])])
        self.assertEqual([row["path"] for row in brief["agreed"]], ["first", "second"])
        self.assertEqual([row["path"] for row in brief["also_granted"]], ["caller", "notes"])
        self.assertEqual([(c["attempt"], c["goal"], c["note"], c["checks"], c["current"]) for c in brief["contributors"]],
                         [("first", "rename it", "did rename it", ["passed", "passed"], True),
                          ("second", "explain it", "did explain it", ["passed", "passed"], True)])
        self.assertEqual([c["checkpoint_note"] for c in brief["contributors"]], ["halfway first", "halfway second"])
        self.assertEqual((brief["goal"], brief["adopted_since"]), ("one source", []))
        page = (folder / "BRIEF.md").read_text()
        for words in ("> one source", "> did explain it", "`source`: first (edit), second (edit)", "- `notes`"):
            self.assertIn(words, page)
        (folder / "BRIEF.md").unlink()
        self.assertEqual({str(p.relative_to(folder)): p.read_text() for p in folder.rglob("*") if p.is_file()},
                         {"current/source": "old\n", "before/first/source": "old\n", "before/second/source": "old\n",
                          "after/first/source": "first\n", "after/first/first": "first\n",
                          "after/second/source": "second\n", "after/second/second": "second\n"})
        work = self.runs / "merge/work"
        (work / "source").write_text("first and second\n")
        (work / "notes").write_text("new\n")
        (work / "second").unlink()
        (work / "scratch").touch()
        missed = self.dev("finish", "merge", "ready", "--note", "forgot", fail=True)
        self.assertIn(b'("source")', missed.stderr)
        self.dev("finish", "merge", "ready", "--output", "source", fail=True)
        # Files the worker changed but did not mention stay behind.
        seen = self.dev("preview", "merge", "--output", "source")
        self.assertEqual([row["path"] for row in seen["not_selected"]], ["notes", "second"])
        chosen = ("--output", "source", "--output", "notes", "--keep", "second")
        self.assertEqual(self.dev("preview", "merge", *chosen)["not_selected"], [])
        (work / "caller").symlink_to("/outside")
        self.assertIsNone(self.dev("preview", "merge", *chosen)["not_selected"])
        (work / "caller").unlink()
        done = self.dev("finish", "merge", "ready", *chosen, "--note", "Both edits fit")
        self.dev("clean", "merge")
        self.dev("recheck", "again", "merge")
        for name in ("merge", "again"):
            seen = self.dev("review", name)
            self.assertEqual((seen["reconciliation"], seen["explanation"]), ("merge", "Both edits fit"))
            self.assertEqual([(row["path"], row["outcome"], row["from"], row["contributors"])
                              for row in seen["contributions"]],
                             [("first", "taken", ["first"], ["first"]), ("second", "kept", [], ["second"]),
                              ("source", "reworked", [], ["first", "second"])])
            self.assertEqual(([row["path"] for row in seen["extra"]], seen["overridden"]), (["notes"], ["second"]))
        self.assertEqual([row["path"] for row in self.dev("brief", "again")["extra"]], ["notes"])
        # The passed reconciliation stands in for its contributors.
        self.result("third", {"source": "third\n"})
        self.assertEqual([(row["path"], row["attempts"]) for row in self.dev("queue", "--overlaps")["overlaps"]],
                         [("first", ["again", "merge"]), ("notes", ["again", "merge"]),
                          ("source", ["again", "merge", "third"])])
        self.dev("adopt", "merge")
        self.dev("undo", "without", "merge")
        self.assertEqual(self.dev("status", "without")["candidate"], self.seed["snapshot"])
        self.assertNotEqual(done["candidate"], self.seed["snapshot"])

    def test_late_result_brings_what_overtook_it(self):
        self.result("first", {"gone": "soon\n"})
        self.dev("adopt", "first")
        self.result("late", {"source": "late\n", "drop": None, "same": "same\n", "gone": None}, "--goal", "fix it", note="fixed")
        self.result("one", {"source": "one\n", "caller": "one\n", "same": "same\n", "gone": None}, "--goal", "rename it")
        self.dev("adopt", "one")
        self.result("aside", {"elsewhere": "x\n"}, "--goal", "unrelated")
        self.dev("adopt", "aside")
        self.result("two", {"source": "two\n", "test": "two\n"}, "--goal", "test it", note="tested")
        self.dev("adopt", "two")
        # The project's own checks have moved on since the late result passed.
        self.checks[0].write_text(self.checks[0].read_text() + "test -f source\n")
        self.dev("replay", "moved", "late", fail=True)
        task = self.dev("reconcile", "join", "late", "--allow", "test")
        self.assertEqual(sorted(task["allowed"]), ["caller", "drop", "gone", "same", "source", "test"])
        folder = self.repo.parent / "brief"
        brief = self.dev("brief", "join", "--restore", folder)
        self.assertFalse(brief["contributors"][0]["current"])
        self.assertEqual([(row["attempt"], row["goal"], row["note"],
                           [(p["path"], p["change"], p["granted"]) for p in row["paths"]])
                          for row in brief["adopted_since"]],
                         [("two", "test it", "tested", [("source", "edit", True), ("test", "add", True)]),
                          ("one", "rename it", None, [("caller", "add", True), ("gone", "delete", True), ("same", "add", True),
                                                      ("source", "edit", True)])])
        self.assertEqual([[row["path"] for row in brief[key]] for key in ("contested", "agreed", "present")],
                         [["source"], ["drop"], ["gone", "same"]])
        self.assertIn("### two, adopted meanwhile", (folder / "BRIEF.md").read_text())
        # Before means the bytes this worker saw, not the current ones.
        self.assertEqual({str(p.relative_to(folder)): p.read_bytes() for p in folder.glob("*/**/*") if p.is_file()},
                         {"current/source": b"two\n", "current/drop": b"drop\0", "before/late/source": b"old\n",
                          "before/late/drop": b"drop\0", "after/late/source": b"late\n",
                          "current/same": b"same\n", "after/late/same": b"same\n",
                          "before/late/gone": b"soon\n"})
        work = self.runs / "join/work"
        (work / "source").write_text("two and late\n")
        (work / "caller").write_text("adjusted\n")
        seen = self.dev("preview", "join", "--output", "source")
        self.assertEqual([row["path"] for row in seen["not_selected"]], ["caller"])
        done = self.dev("finish", "join", "ready", "--output", "source", "--output", "caller", "--note", "Still applies")
        self.assertEqual((done["status"], done["deletions"]), ("passed", ["drop"]))
        self.dev("adopt", "join")
        self.assertEqual(self.dev("reconcile", "same", "late", "join", fail=True).stdout, b"")

    def test_a_wide_adoption_leaves_room_for_the_answer(self):
        self.result("late", {"source": "late\n"})
        long = [f"{i:02}{'x' * 200}" for i in range(45)]
        self.result("wide", {"source": "wide\n", **{name: "" for name in long}})
        self.dev("adopt", "wide")
        task = self.dev("reconcile", "join", "late", "--allow", long[0])
        self.assertEqual(sorted(task["allowed"]), [long[0], "source"])
        granted = {row["path"]: row["granted"] for row in self.dev("brief", "join")["adopted_since"][0]["paths"]}
        self.assertEqual({path for path, given in granted.items() if given}, {"source", long[0]})
        # A large late result needs the room for its own paths.
        many = [f"{i:03}{'y' * 180}" for i in range(125)]
        self.result("large", {"source": "large\n", **{name: "" for name in many}})
        self.result("next", {"source": "next\n", **{f"{i}{'z' * 200}": "" for i in range(30)}})
        self.dev("adopt", "next")
        task = self.dev("reconcile", "fits", "large")
        self.assertEqual(sorted(task["allowed"]), sorted([*many, "source"]))
        (self.runs / "fits/work/source").write_text("both\n")
        self.assertEqual(self.dev("finish", "fits", "ready", "--output", "source", "--note", "n" * 4096)["status"],
                         "passed")

    def test_brief_follows_combined_and_replayed_results(self):
        self.result("a", {"a": "a\n"}, "--goal", "write a", note="wrote a")
        self.result("b", {"b": "b\n"}, note="wrote b")
        self.result("c", {"c": "c\n"}, "--goal", "write c", note="wrote c")
        self.result("late", {"a": "late\n"}, "--goal", "write a again", note="wrote it")
        both = self.dev("combine", "both", "a", "b")
        self.dev("check", "ab", "both", "--trust", both["candidate"])
        self.dev("adopt", "ab")
        self.dev("replay", "moved", "c")
        self.result("rival", {"c": "rival\n"})
        self.dev("reconcile", "merge", "late", "moved", "rival")
        brief = self.dev("brief", "merge")
        said = [{"attempt": "a", "goal": "write a", "note": "wrote a"},
                {"attempt": "b", "goal": None, "note": "wrote b"}]
        self.assertEqual([(row["attempt"], row["goal"], row["sources"]) for row in brief["adopted_since"]],
                         [("ab", None, said)])
        self.assertEqual({row["attempt"]: (row["goal"], row["sources"]) for row in brief["contributors"]},
                         {"late": ("write a again", []), "rival": (None, []),
                          "moved": ("write c", [{"attempt": "c", "goal": "write c", "note": "wrote c"}])})
        # An adopted undo removed the work its source describes.
        self.dev("undo", "back", "ab")
        self.dev("adopt", "back")
        folder = self.repo.parent / "brief"
        self.dev("reconcile", "again", "late", "c")
        brief = self.dev("brief", "again", "--restore", folder)
        self.assertEqual([(row["attempt"], row["sources"]) for row in brief["adopted_since"]],
                         [("back", [{**row, "undone": True} for row in said]), ("ab", said)])
        page = (folder / "BRIEF.md").read_text()
        self.assertEqual([page.count(words) for words in ("Undoes `a`", "Undoes `b`", "From `a`")], [1, 1, 1])

    def test_brief_shows_every_name_exactly(self):
        names = ["<!-- x", "[id]", "a\nb", "a\tb", "a``b", "`c", "__init__"]
        for name in ("one", "two"):
            self.result(name, {path: name for path in names})
        self.dev("reconcile", "merge", "one", "two")
        folder = self.repo.parent / "brief"
        self.dev("brief", "merge", "--restore", folder)
        text = (folder / "BRIEF.md").read_text()
        for shown in ("`<!-- x`", "`[id]`", '`"a\\nb"`', '`"a\\tb"`', "```a``b```", "`` `c ``", "`__init__`"):
            self.assertIn(f"\n- {shown}: one (add), two (add)", text)

    def test_brief_export_is_whole_or_absent(self):
        for name in ("a", "b"):
            self.result(name, {"source": name})
        self.dev("reconcile", "merge", "a", "b")
        folder = self.repo.parent / "brief"
        self.dev("brief", "merge", "--restore", self.runs / "inside", fail=True)
        self.dev("brief", "a", fail=True)
        blob = self.repo / ".yard/blobs" / hashlib.sha256(b"b").hexdigest()
        blob.rename(folder)
        self.assertIn(b"after/b", self.dev("brief", "merge", "--restore", self.repo.parent / "new", fail=True).stderr)
        self.assertEqual([p.name for p in self.repo.parent.iterdir() if "brief" in p.name or p.name == "new"], ["brief"])
        folder.rename(blob)
        self.dev("brief", "merge", "--restore", folder)
        self.assertEqual((folder / "after/b/source").read_text(), "b")
        self.dev("brief", "merge", "--restore", folder, fail=True)

    def test_reconcile_accepts_only_local_results(self):
        self.result("mine", {"source": "mine\n"})
        self.result("aside", {"drop": "aside\n"})
        here = "yard/" + self.seed["id"]
        self.result("foreign", {"source": "foreign\n"}, job=("other", self.seed["snapshot"]))
        self.result("github", {"source": "github\n"}, job=("yard/github/" + self.seed["id"], self.seed["snapshot"]))
        # The job names a real decision, but the work began somewhere else.
        elsewhere = self.dev("status", "aside")["candidate"]
        self.result("moved", {"source": "moved\n"}, job=(here, elsewhere))
        both = self.dev("combine", "both", "mine", "aside")
        self.assertEqual(both["status"], "unverified")
        self.dev("start", "broken", "--allow", "fail")
        (self.runs / "broken/work/fail").touch()
        self.dev("finish", "broken", "ready", "--output", "fail", fail=True)
        for name in ("foreign", "github", "moved", "both", "broken"):
            with self.subTest(member=name):
                self.assertIn(b"not a passing local result", self.dev("reconcile", "bad", "mine", name, fail=True).stderr)
        self.assertFalse((self.runs / "bad").exists())
        # A native request cannot carry them past the helper either.
        checks = [word for program in self.checks for word in ("--check", program)]
        for name in ("github", "moved"):
            with self.subTest(native=name):
                task = "with-" + name
                self.native("reconcile", task, here, self.seed["snapshot"], "mine", name, *checks, *self.inputs())
                self.dev("checkpoint", task)
                (self.runs / task / "work/source").write_text("both\n")
                answer = (task, "ready", "--output", "source", "--note", "both")
                for args in (("finish", *answer), ("resume", "next", task)):
                    self.assertIn(b"not a local result", self.dev(*args, fail=True).stderr)
                self.native("finish", *answer)
                for args in (("adopt", task), ("recheck", "next", task), ("reconcile", "next", task, "aside")):
                    self.assertIn(b"not a local result", self.dev(*args, fail=True).stderr)
        rebind = [word for program in self.checks for word in ("--rebind", program)]
        self.native("replay", "laundered", "github", here, self.seed["snapshot"], *rebind, *self.inputs())
        for args in (("adopt", "laundered"), ("recheck", "next", "laundered"), ("reconcile", "next", "mine", "laundered")):
            self.assertIn(b"GitHub result", self.dev(*args, fail=True).stderr)
        self.assertEqual(self.dev("current"), self.seed)

    def test_help_for_one_operation(self):
        for args in (("reconcile", "--help"), ("brief", "name", "-h")):
            done = self.run_dev(*args)
            self.assertEqual((done.returncode, done.stderr), (0, b""))
            self.assertIn(f"./dev {args[0]} NAME".encode(), done.stdout)
            self.assertNotIn(b"compiler", done.stdout)
        self.assertIn(b"--template", self.run_dev("create", "--help").stdout)
        self.assertIn(b"./dev usage [--log FILE]", self.run_dev("usage", "--help").stdout)
        self.assertIn(b"unknown operation 'reconcil'", self.dev("reconcil", "a", fail=True).stderr)

    def test_reconciliation_goes_stale_with_its_decision(self):
        for name in ("a", "b", "other"):
            self.dev("start", name, "drop" if name == "other" else "source")
            (self.runs / name / "work" / ("drop" if name == "other" else "source")).write_text(name)
            self.dev("finish", name)
        self.dev("reconcile", "merge", "a", "b")
        self.dev("finish", "merge", "ready", "--keep", "source", "--note", "neither", fail=True)
        (self.runs / "merge/work/source").write_text("ab")
        self.dev("finish", "merge", "ready", "--output", "source", "--note", "both")
        self.dev("adopt", "other")
        self.dev("undo", "back", "other")
        self.assertEqual(self.dev("adopt", "back")["snapshot"], self.seed["snapshot"])
        self.dev("adopt", "merge", fail=True)
        # The files are back, so nothing competes. Moving it is enough.
        self.dev("reconcile", "over", "merge", fail=True)
        self.dev("replay", "fresh", "merge")
        moved, original = self.dev("review", "fresh"), self.dev("review", "merge")
        self.assertEqual(moved["reconciliation"], "merge")
        for key in ("contributions", "explanation", "extra", "overridden"):
            self.assertEqual(moved[key], original[key])
        self.dev("brief", "fresh", fail=True)
        self.dev("adopt", "fresh")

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

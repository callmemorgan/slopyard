"""One worker settles competing results. Yard accounts for every contribution."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from backup import ABSENT, RECOVER, YARD, record, run, sha, tree

CHECK = '#!/bin/sh\nset -eu\nread -r t < timeout\nread -r n < retries\ntest "$((t * n))" -le 4\ntest ! -e scratch\n'


def hexed(path):
    return os.fsencode(path).hex()


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name)
        self.store = self.site / "store"
        self.runs = self.site / "jobs"
        self.src = self.site / "src"
        self.src.mkdir()
        self.check = self.site / "check"
        self.check.write_text(CHECK)
        self.check.chmod(0o700)

    def seed(self, files):
        for name, data in files.items():
            put(self.src / name, data)
        self.base = run(YARD, "save", self.store, self.src).decode().strip()
        self.first = self.call("seed", self.base)

    def call(self, op, *args):
        return record(op, self.store, self.runs, *args)

    def refuse(self, op, *args, answer=None):
        """Return the reason, which has to be on stderr with no stdout."""
        done = subprocess.run([YARD, op, self.store, self.runs, *args], env={"PATH": ""}, cwd="/",
                              input=answer or b"", capture_output=True, timeout=30, check=False)
        self.assertEqual((done.returncode, done.stdout), (1, b""), done)
        return done.stderr.decode("utf-8", "replace")

    def answer(self, name, **fields):
        done = subprocess.run([YARD, "finish", self.store, self.runs, name], env={"PATH": ""}, cwd="/",
                              input=json.dumps(fields).encode(), capture_output=True, timeout=30, check=True)
        return json.loads(done.stdout)

    def submit(self, name, values, base=None, check=None, **start):
        flags = [part for path in values for part in ("--allow", path)]
        self.call("start", name, "work", base or self.base, *flags, "--check", check or self.check)
        work = self.runs / name / "work"
        chosen = []
        for path, value in values.items():
            put(work / path, value)
            chosen.extend(["--output" if value is not None else "--delete", path])
        state = self.call("finish", name, "ready", *chosen, "--note", "from " + name)
        self.call("clean", name)
        return state

    def reconcile(self, name, *members, base=None, job="settle", extra=()):
        return self.call("reconcile", name, job, base or self.base, *members, *extra, "--check", self.check)

    def paths(self, name):
        rows = self.call("contributions", name)["paths"]
        return {bytes.fromhex(row["path_hex"]).decode(): row for row in rows}

    def states(self, name):
        return {path: row["state"] for path, row in self.paths(name).items()}

    def forge(self, name, edit):
        """Rewrite a record with a valid checksum, as damage or a hostile copy could."""
        state = self.runs / name / "state"
        original = state.read_bytes()
        fields = original[65:].split(b"\0")
        edit(fields)
        data = b"\0".join(fields)
        state.write_bytes(sha(data).encode() + b"\n" + data)
        return original

    def adopt(self, name):
        return self.call("adopt", name, self.call("current")["id"])

    def restored(self, snapshot):
        destination = Path(tempfile.mkdtemp(dir=self.site)) / "tree"
        run(RECOVER, "restore", self.store, snapshot, destination)
        return destination


def put(path, value):
    """Replace one entry. None removes it, bytes make a file, text a link."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir() and value != "dir":
        shutil.rmtree(path)
    if value == "dir":
        path.mkdir(exist_ok=True)
    elif isinstance(value, bytes):
        path.write_bytes(value)
    elif value is not None:
        path.symlink_to(value)


BASE = {"timeout": b"1\n", "retries": b"2\n", "readme": b"old\n", "remove": b"deprecated\n",
        "dir": "dir", "dir/item": b"item\n", "link": "readme"}


class Reconcile(Case):
    def setUp(self):
        super().setUp()
        self.seed(BASE)

    def test_three_answers_one_outcome_and_an_exact_account(self):
        self.submit("a", {"timeout": b"2\n", "readme": b"a\n", "docs": b"a wrote this\n"})
        self.submit("b", {"timeout": b"4\n", "readme": b"b\n", "retries": b"1\n"})
        self.submit("c", {"readme": b"c\n", "remove": None})
        self.assertIn("overlapping", self.refuse("combine", "all", "x", self.base, "a", "b"))
        goal = "Keep the total budget"
        task = self.reconcile("merge", "c", "a", "b", extra=("--allow", "notes", "--goal", goal))
        self.assertEqual((task["status"], task["derivation"], task["workspace"], task["goal"]),
                         ("working", "reconcile", "merge/work", goal))
        self.assertEqual([row["attempt"] for row in task["members"]], ["a", "b", "c"])
        self.assertEqual(self.states("merge"), {"docs": "agreed", "readme": "contested", "remove": "agreed",
                                                "retries": "agreed", "timeout": "contested"})
        work = self.runs / "merge/work"
        # The worker sees agreed changes applied and contested files as they are now.
        self.assertEqual((work / "docs").read_bytes(), b"a wrote this\n")
        self.assertEqual((work / "retries").read_bytes(), b"1\n")
        self.assertFalse((work / "remove").exists())
        self.assertEqual((work / "readme").read_bytes(), b"old\n")
        self.assertEqual((work / "timeout").read_bytes(), b"1\n")
        (work / "timeout").write_bytes(b"4\n")
        (work / "readme").write_bytes(b"a, b and c\n")
        (work / "notes").write_bytes(b"new\n")
        (work / "docs").write_bytes(b"undeclared scratch edit\n")
        (work / "scratch").touch()
        error = self.refuse("finish", "merge", "ready", "--output", "readme", "--note", "why")
        self.assertIn("path_hex=" + hexed("timeout"), error)
        self.assertNotIn(hexed("readme"), error)
        chosen = ["--output", "readme", "--output", "timeout", "--output", "notes"]
        self.assertIn("--note", self.refuse("finish", "merge", "ready", *chosen))
        self.assertEqual(self.call("status", "merge"), task)
        preview = self.call("preview", "merge", *chosen)
        reason = ["--note", "b's timeout fits the budget"]
        self.assertIn("review", self.refuse("finish", "merge", "ready", "--expect", ABSENT, *chosen, *reason))
        done = self.call("finish", "merge", "ready", "--expect", preview["candidate"], *chosen, *reason)
        self.assertEqual((done["status"], done["candidate"]), ("passed", preview["candidate"]))
        self.assertEqual(sorted(done["outputs"]), ["docs", "notes", "readme", "retries", "timeout"])
        self.assertEqual(done["deletions"], ["remove"])
        self.assertEqual(self.call("finish", "merge", "ready", *chosen, *reason), done)
        self.refuse("finish", "merge", "ready", *chosen, "--note", "another reason")
        rows = self.paths("merge")
        self.assertEqual({path: (row["outcome"], row["from"]) for path, row in rows.items()},
                         {"docs": ("taken", ["a"]), "readme": ("reworked", []), "remove": ("taken", ["c"]),
                          "retries": ("taken", ["b"]), "timeout": ("taken", ["b"])})
        extra = self.call("contributions", "merge")["extra"]
        self.assertEqual([(row["path_hex"], row["before"], row["after"]["kind"]) for row in extra],
                         [(hexed("notes"), None, "f")])
        final = self.restored(done["candidate"])
        self.assertEqual((final / "docs").read_bytes(), b"a wrote this\n")
        self.assertFalse((final / "scratch").exists())
        self.assertEqual(self.adopt("merge")["snapshot"], done["candidate"])
        self.assertTrue(self.call("inspect")["complete"])

    def test_file_or_directory(self):
        self.submit("nested", {"readme": "dir", "readme/one": b"1\n", "readme/two": b"2\n"})
        self.submit("edit", {"readme": b"edited\n"})
        self.reconcile("merge", "nested", "edit")
        # Nothing can go inside the directory until someone creates it.
        self.assertEqual(self.states("merge"), {"readme": "contested", "readme/one": "contested",
                                                "readme/two": "contested"})
        work = self.runs / "merge/work"
        self.assertEqual((work / "readme").read_bytes(), b"old\n")
        # A file cannot hold the other answer's contents.
        self.refuse("finish", "merge", "ready", "--keep", "readme", "--output", "readme/one",
                    "--keep", "readme/two", "--note", "no")
        put(work / "readme", "dir")
        put(work / "readme/one", b"edited\n")
        done = self.call("finish", "merge", "ready", "--output", "readme", "--output", "readme/one",
                         "--keep", "readme/two", "--note", "The edit moved into one")
        self.assertEqual((done["status"], done["kept"]), ("passed", ["readme/two"]))
        rows = self.paths("merge")
        self.assertEqual([rows[p]["outcome"] for p in ("readme", "readme/one", "readme/two")],
                         ["taken", "reworked", "kept"])

    def test_link_removal_and_identical_results(self):
        self.submit("a", {"link": "timeout", "remove": None, "readme": b"same\n", "timeout": "readme"},
                    check="/bin/true")
        self.submit("b", {"link": "retries", "remove": b"kept alive\n", "readme": b"same\n"}, check="/bin/true")
        # A link to a file and that file's bytes are different contributions.
        self.submit("c", {"timeout": b"old\n"}, check="/bin/true")
        self.reconcile("merge", "a", "b", "c")
        self.assertEqual(self.states("merge"), {"link": "contested", "remove": "contested",
                                                "readme": "agreed", "timeout": "contested"})
        rows = self.paths("merge")
        self.assertIsNone(rows["remove"]["contributions"][0]["after"])
        self.assertEqual([c["after"]["kind"] for c in rows["timeout"]["contributions"]], ["l", "f"])
        work = self.runs / "merge/work"
        put(work / "link", "retries")
        self.refuse("finish", "merge", "ready", "--output", "link", "--delete", "remove", "--delete", "remove",
                    "--keep", "timeout", "--note", "twice")
        self.refuse("finish", "merge", "ready", "--output", "link", "--delete", "remove", "--keep", "remove",
                    "--keep", "timeout", "--note", "both")
        done = self.call("finish", "merge", "ready", "--output", "link", "--delete", "remove",
                         "--keep", "timeout", "--note", "ok")
        self.assertEqual(done["status"], "passed")
        rows = self.paths("merge")
        self.assertEqual({p: (r["outcome"], r["from"]) for p, r in rows.items()},
                         {"link": ("taken", ["b"]), "remove": ("taken", ["a"]),
                          "readme": ("taken", ["a", "b"]), "timeout": ("kept", [])})

    def test_a_removed_directory_with_new_contents(self):
        self.submit("drop", {"dir": None, "dir/item": None})
        self.submit("fill", {"dir/more": b"more\n"})
        self.reconcile("merge", "drop", "fill")
        self.assertEqual(self.states("merge"), {"dir": "contested", "dir/item": "agreed", "dir/more": "contested"})
        work = self.runs / "merge/work"
        self.assertEqual(list((work / "dir").iterdir()), [])
        self.refuse("finish", "merge", "ready", "--delete", "dir", "--output", "dir/more", "--note", "invalid tree")
        put(work / "dir/more", b"more\n")
        done = self.call("finish", "merge", "ready", "--keep", "dir", "--output", "dir/more", "--note", "still used")
        self.assertEqual((done["outputs"], done["deletions"], done["kept"]), (["dir/more"], ["dir/item"], ["dir"]))

    def test_a_directory_that_moved_away(self):
        self.submit("late", {"dir/new": b"new\n", "other": "dir", "other/deep": b"deep\n"})
        self.submit("drop", {"dir": None, "dir/item": None})
        self.submit("move", {"dir": None, "dir/item": None, "home": "dir", "home/item": b"item\n"})
        self.submit("grow", {"dir/more": b"more\n"})
        now = self.adopt("move")["snapshot"]
        task = self.reconcile("merge", "late", base=now, extra=("--allow", "home/new"))
        # Taking the addition needs a directory that is no longer there.
        self.assertEqual(sorted(task["allowed"]), ["dir", "dir/new", "home/new", "other", "other/deep"])
        self.assertEqual(self.states("merge"), {"dir/new": "contested", "other": "agreed", "other/deep": "agreed"})
        work = self.runs / "merge/work"
        put(work / "home/new", b"new\n")
        done = self.call("finish", "merge", "ready", "--keep", "dir/new", "--output", "home/new", "--note", "moved")
        self.assertEqual(done["status"], "passed")
        self.reconcile("back", "late", base=now)
        put(self.runs / "back/work/dir", "dir")
        put(self.runs / "back/work/dir/new", b"new\n")
        done = self.call("finish", "back", "ready", "--output", "dir", "--output", "dir/new", "--note", "both homes")
        self.assertEqual(done["status"], "passed")
        # The current directory has gained an entry since the removal.
        self.call("undo", "undone", "move", "x", now)
        self.adopt("undone")
        now = self.adopt("grow")["snapshot"]
        self.reconcile("gone", "drop", base=now)
        self.assertEqual(self.states("gone"), {"dir": "contested", "dir/item": "agreed"})
        self.assertIn(hexed("dir/more"), self.refuse("finish", "gone", "ready", "--delete", "dir",
                                                     "--delete", "dir/more", "--note", "outside the grant"))

    def test_disagreement_inside_a_removed_directory(self):
        self.submit("empty", {"dir/item": None})
        now = self.adopt("empty")["snapshot"]
        self.submit("drop", {"dir": None}, base=now)
        self.submit("one", {"dir/new": b"1\n"}, base=now)
        self.submit("two", {"dir/new": b"2\n"}, base=now)
        self.reconcile("merge", "drop", "one", "two", base=now)
        # Neither version is in the starting tree, but both need the directory.
        self.assertEqual(self.states("merge"), {"dir": "contested", "dir/new": "contested"})
        self.assertTrue((self.runs / "merge/work/dir").is_dir())

    def test_an_adopted_change_is_not_overruled_quietly(self):
        self.submit("winner", {"readme": b"2\n"})
        self.submit("late", {"readme": b"2\n", "docs": b"late\n"})
        now = self.adopt("winner")["snapshot"]
        self.submit("fresh", {"readme": b"3\n"}, base=now)
        self.reconcile("merge", "late", "fresh", base=now)
        self.assertEqual(self.states("merge"), {"docs": "agreed", "readme": "contested"})

    def test_a_repeated_answer_has_to_mean_the_same_result(self):
        self.submit("a", {"readme": b"a\n", "docs": b"docs\n"})
        self.submit("b", {"readme": b"b\n"})
        self.reconcile("merge", "a", "b")
        for name in ("readme", "docs"):
            (self.runs / "merge/work" / name).write_bytes(b"settled\n")
        request = ["ready", "--output", "readme", "--output", "docs", "--note", "why"]
        done = self.call("finish", "merge", *request)
        self.assertEqual(self.call("finish", "merge", *request), done)
        # Leaving docs out accepts the stored version, which was not chosen.
        self.assertIn("conflicting", self.refuse("finish", "merge", "ready", "--output", "readme", "--note", "why"))

    def test_a_task_too_large_to_finish_is_refused_first(self):
        for name in "ab":
            self.submit(name, {"readme": name.encode(), **{f"{name}{i:03}{'x' * 90}": b"" for i in range(200)}})
        self.assertIn("too large", self.refuse("reconcile", "merge", "x", self.base, "a", "b"))
        self.assertFalse((self.runs / "merge").exists())
        # A directory that has to come back is named in the answer too.
        folders = [f"{i:03}{'d' * 140}" for i in range(120)]
        self.submit("make", {name: "dir" for name in folders}, check="/bin/true")
        made = self.adopt("make")["snapshot"]
        self.submit("late", {name + "/new": b"" for name in folders}, base=made, check="/bin/true")
        self.submit("drop", {name: None for name in folders}, base=made, check="/bin/true")
        now = self.adopt("drop")["snapshot"]
        self.assertIn("too large", self.refuse("reconcile", "merge", "x", now, "late"))

    def test_joint_failure_without_a_shared_path(self):
        self.submit("a", {"timeout": b"2\n"})
        self.submit("b", {"retries": b"4\n"})
        self.call("combine", "both", "x", self.base, "a", "b")
        self.assertEqual(self.call("recheck", "trial", "both", "--check", self.check)["status"], "failed")
        self.reconcile("merge", "a", "b")
        self.assertEqual(self.states("merge"), {"retries": "agreed", "timeout": "agreed"})
        # Accepting everything reproduces the combination and its failure.
        same = self.call("finish", "merge", "ready", "--note", "both")
        self.assertEqual((same["status"], same["candidate"]), ("failed", self.call("status", "both")["candidate"]))
        self.refuse("adopt", "merge", self.first["id"])
        self.reconcile("again", "a", "b")
        (self.runs / "again/work/retries").write_bytes(b"2\n")
        done = self.call("finish", "again", "ready", "--output", "retries", "--note", "Longer waits, same tries")
        self.assertEqual(done["status"], "passed")
        self.assertEqual({p: r["outcome"] for p, r in self.paths("again").items()},
                         {"retries": "kept", "timeout": "taken"})
        # Declining an agreed change by name gives the same tree.
        self.reconcile("named", "a", "b")
        named = self.call("finish", "named", "ready", "--keep", "retries", "--note", "Longer waits, same tries")
        self.assertEqual((named["candidate"], named["kept"]), (done["candidate"], ["retries"]))
        self.reconcile("nothing", "a", "b")
        self.refuse("finish", "nothing", "ready", "--keep", "retries", "--keep", "timeout", "--note", "neither")
        self.assertEqual(self.call("finish", "nothing", "infeasible", "--note", "neither")["status"], "infeasible")

    def test_older_answers_meet_the_current_decision(self):
        self.submit("winner", {"readme": b"winner\n", "timeout": b"2\n"})
        self.submit("late", {"readme": b"late\n", "timeout": b"2\n", "docs": b"docs\n"})
        self.assertIn("nothing to reconcile", self.refuse("reconcile", "merge", "x", self.base, "late"))
        chosen = self.adopt("winner")
        now = chosen["snapshot"]
        self.assertIn("path_hex=" + hexed("readme"), self.refuse("replay", "moved", "late", "x", now))
        task = self.reconcile("merge", "late", base=now)
        self.assertEqual(self.states("merge"), {"docs": "agreed", "readme": "contested", "timeout": "present"})
        # A change the current tree already has is outside the new grant.
        self.assertEqual(sorted(task["allowed"]), ["docs", "readme"])
        row = self.paths("merge")["readme"]
        self.assertNotEqual(row["current"], row["contributions"][0]["before"])
        self.refuse("finish", "merge", "ready", "--keep", "timeout", "--keep", "readme", "--note", "outside")
        # Granting it does not turn it into a choice either.
        self.reconcile("wide", "late", base=now, extra=("--allow", "timeout"))
        self.assertIn("contributed change", self.refuse(
            "finish", "wide", "ready", "--keep", "timeout", "--keep", "readme", "--note", "nothing to keep"))
        (self.runs / "merge/work/readme").write_bytes(b"winner, then late\n")
        done = self.call("finish", "merge", "ready", "--output", "readme", "--note", "both")
        self.assertEqual(done["status"], "passed")
        # Going back to earlier bytes is a new decision. The result is stale.
        self.call("undo", "back", "winner", "x", now)
        self.adopt("back")
        redo = self.call("replay", "redo", "winner", "x", self.base)
        self.assertEqual(redo["candidate"], now)
        again = self.adopt("redo")
        self.assertEqual(again["snapshot"], now)
        self.assertIn("stale", self.refuse("adopt", "merge", chosen["id"]))
        self.assertEqual(self.call("adopt", "merge", again["id"])["snapshot"], done["candidate"])
        # Everything from this answer is in the current tree now.
        self.assertIn("already has every change from winner",
                      self.refuse("reconcile", "late-again", "x", now, "winner", "late"))

    def test_an_old_edit_is_not_agreement(self):
        self.submit("old", {"readme": b"old edit\n"})
        self.submit("move", {"readme": b"moved on\n"})
        now = self.adopt("move")["snapshot"]
        self.submit("fresh", {"readme": b"old edit\n"}, base=now)
        self.reconcile("alone", "old", base=now)
        self.assertEqual(self.states("alone"), {"readme": "contested"})
        # Someone who saw the current bytes reached the same replacement.
        self.reconcile("both", "old", "fresh", base=now)
        self.assertEqual(self.states("both"), {"readme": "agreed"})

    def test_worker_death_resume_and_recovery(self):
        self.submit("a", {"readme": b"a\n", "docs": b"docs\n"})
        self.submit("b", {"readme": b"b\n"})
        self.reconcile("one", "a", "b", extra=("--goal", "merge the readme"))
        work = self.runs / "one/work"
        (work / "readme").write_bytes(b"half\n")
        self.call("checkpoint", "one", "--note", "b's half is missing")
        (work / "readme").write_bytes(b"lost\n")
        vault = self.site / "vault"
        before = self.call("inspect")
        saved = self.call("backup", vault, "--incremental")
        self.assertEqual(saved["generation"], before["generation"])
        shutil.rmtree(self.store)
        shutil.rmtree(self.runs)
        record("restore-runner", vault, saved["generation"], self.site / "new")
        self.store, self.runs = self.site / "new/store", self.site / "new/runs"
        self.assertEqual(self.call("inspect"), before)
        task = self.call("resume", "two", "one")
        self.assertEqual((task["derivation"], task["from"], task["goal"]), ("reconcile", "one", "merge the readme"))
        self.assertEqual(task["start"], self.call("status", "one")["start"])
        work = self.runs / "two/work"
        self.assertEqual((work / "readme").read_bytes(), b"half\n")
        self.assertIn(hexed("readme"), self.refuse("finish", "two", "ready", "--note", "forgot"))
        (work / "readme").write_bytes(b"a and b\n")
        done = self.answer("two", kind="ready", outputs=["readme"], note="joined")
        self.assertEqual((done["status"], sorted(done["outputs"])), ("passed", ["docs", "readme"]))
        self.assertEqual(self.paths("two")["docs"]["outcome"], "taken")
        checked = self.call("recheck", "again", "two", "--check", self.check)
        self.assertEqual((checked["status"], checked["candidate"]), ("passed", done["candidate"]))
        self.adopt("again")
        self.assertTrue(self.call("inspect")["complete"])
        back = self.call("undo", "back", "two", "x", done["candidate"])
        self.assertEqual(back["candidate"], self.base)
        self.submit("other", {"timeout": b"2\n"})
        self.assertEqual(self.call("combine", "group", "x", self.base, "other", "two")["status"], "unverified")

    def test_a_replacement_worker_weighs_the_same_results(self):
        for name in "abc":
            self.submit(name, {"readme": name.encode()})
        self.reconcile("one", "a", "b")
        self.call("checkpoint", "one")
        self.call("resume", "two", "one")
        # Every tree here is the same, so only the contributors can tell.
        other = self.reconcile("other", "a", "c")
        self.assertEqual(other["start"], self.call("status", "two")["start"])
        good = self.call("inspect")
        evidence = other["members"][1]["evidence"].encode()

        def swap(fields):
            at = len(fields) - 1 - fields[::-1].index(b"member")
            fields[at + 1:at + 3] = [b"c", evidence]

        original = self.forge("two", swap)
        self.assertIn("two", self.refuse("inspect"))
        (self.runs / "two/state").write_bytes(original)
        self.assertEqual(self.call("inspect"), good)

    def test_finish_reads_the_evidence_again(self):
        self.submit("a", {"readme": b"a\n", "docs": b"docs\n"})
        self.submit("b", {"readme": b"b\n"})
        self.reconcile("merge", "a", "b")
        answer = ("finish", "merge", "ready", "--keep", "readme", "--note", "why")
        original = self.forge("b", lambda fields: fields.__setitem__(12, b"another story"))
        self.assertIn("evidence changed", self.refuse(*answer))
        self.assertIn("evidence changed", self.refuse("contributions", "merge"))
        (self.runs / "b/state").write_bytes(original)
        original = self.forge("merge", lambda fields: fields.__setitem__(fields.index(b"start") + 1,
                                                                         self.base.encode()))
        self.assertIn("starting tree", self.refuse(*answer))
        (self.runs / "merge/state").write_bytes(original)
        self.assertEqual(self.call(*answer)["status"], "passed")

    def test_sixty_four_contributors(self):
        self.submit("m00", {"readme": b"same\n"})
        names = [f"m{i:02}" for i in range(65)]
        for name in names[1:]:
            shutil.copytree(self.runs / "m00", self.runs / name)
            self.forge(name, lambda fields: fields.__setitem__(1, name.encode()))
        self.assertIn("64", self.refuse("reconcile", "merge", "x", self.base, *names))
        self.reconcile("merge", *names[:64])
        done = self.call("finish", "merge", "ready", "--note", "all alike")
        self.assertEqual((done["status"], self.paths("merge")["readme"]["from"]), ("passed", names[:64]))
        self.assertTrue(self.call("inspect")["complete"])

    def test_interrupted_preparation_starts_from_the_same_tree(self):
        self.submit("a", {"readme": b"a\n", "docs": b"docs\n"})
        self.submit("b", {"readme": b"b\n"})
        task = self.reconcile("merge", "a", "b")
        state = self.runs / "merge/state"
        fields = state.read_bytes()[65:].split(b"\0")
        fields[7] = b"preparing"
        data = b"\0".join(fields)
        state.write_bytes(sha(data).encode() + b"\n" + data)
        (self.runs / "merge/work/docs").write_bytes(b"torn\n")
        self.refuse("finish", "merge", "ready", "--keep", "readme", "--note", "too early")
        self.assertEqual(self.reconcile("merge", "b", "a"), task)
        self.assertEqual((self.runs / "merge/work/docs").read_bytes(), b"docs\n")
        self.refuse("reconcile", "merge", "settle", self.base, "a", "b", "--check", self.check)

    def test_refused_requests_leave_no_trace(self):
        done = self.submit("a", {"readme": b"a\n"})
        self.submit("b", {"readme": b"b\n"})
        self.submit("noop", {"readme": b"old\n"})
        self.submit("failed", {"timeout": b"9\n"})
        self.reconcile("open", "a", "b")
        before = tree(self.store), tree(self.runs)
        for words in ([], ["a"], ["a", "a"], ["a", "gone"], ["a", "failed"], ["a", "noop"], ["a", "open"],
                      ["a", "merge"], ["a", "b", "--fixed", "readme"], ["a", "b", "--allow"],
                      ["a", "b", "--allow", ".env"], ["a", "b", "--keep", "readme"], ["a"] * 65):
            with self.subTest(words=words):
                self.refuse("reconcile", "merge", "x", self.base, *words)
                self.assertFalse((self.runs / "merge").exists())
        self.refuse("reconcile", "merge", "x", ABSENT, "a", "b")
        self.assertEqual((tree(self.store), tree(self.runs)), before)
        self.refuse("contributions", "a")
        # Only a reconciliation has a contributed change to keep.
        original = self.forge("a", lambda fields: fields.__setitem__(slice(13, 13), [b"keep", b"timeout"]))
        self.assertIn("invalid kept path", self.refuse("status", "a"))
        (self.runs / "a/state").write_bytes(original)
        self.call("start", "plain", "x", done["candidate"], "--allow", "readme")
        self.refuse("finish", "plain", "ready", "--keep", "readme")
        answer = json.dumps({"kind": "ready", "outputs": ["readme"], "kept": []}).encode()
        self.assertIn("unknown result field", self.refuse("finish", "plain", answer=answer))

    def test_recovery_recomputes_the_account(self):
        self.submit("a", {"readme": b"a\n", "docs": b"docs\n"})
        self.submit("b", {"readme": b"b\n"})
        other = self.submit("other", {"timeout": b"2\n"})["candidate"]
        self.reconcile("merge", "a", "b", extra=("--allow", "notes"))
        (self.runs / "merge/work/readme").write_bytes(b"c\n")
        self.call("finish", "merge", "ready", "--output", "readme", "--note", "neither")
        good = self.call("inspect")
        fields = (self.runs / "merge/state").read_bytes()[65:].split(b"\0")
        start = fields.index(b"start") + 1
        member = fields.index(b"member")
        output = [i for i, f in enumerate(fields[:-1]) if f == b"output" and fields[i + 1] == b"docs"][0]

        def damaged(edit):
            original = self.forge("merge", edit)
            error = self.refuse("inspect")
            self.refuse("backup", self.site / "vault", "--incremental")
            (self.runs / "merge/state").write_bytes(original)
            return error

        self.assertIn("starting tree", damaged(lambda f: f.__setitem__(start, self.base.encode())))
        self.assertIn("missing", damaged(lambda f: f.__setitem__(start, ABSENT.encode())))
        self.assertIn("evidence changed", damaged(lambda f: f.__setitem__(member + 2, ABSENT.encode())))
        damaged(lambda f: f.__delitem__(slice(member, member + 3)))  # one contributor forgotten
        damaged(lambda f: f.__delitem__(slice(output, output + 2)))  # an unreported change
        damaged(lambda f: f.__setitem__(output, b"keep"))  # a claim that nothing changed
        damaged(lambda f: f.__setitem__(8, other.encode()))  # a tree with an undeclared change
        allow = next(i for i, f in enumerate(fields) if fields[i:i + 2] == [b"allow", b"docs"])
        damaged(lambda f: f.__delitem__(slice(allow, allow + 2)))  # a contribution outside the grant
        damaged(lambda f: f.__setitem__(slice(allow, allow), [b"keep", b"notes"]))  # nobody contributed it
        self.assertIn("incomplete", damaged(lambda f: f.__setitem__(12, b"")))  # no explanation
        self.assertEqual(self.call("inspect"), good)
        (self.runs / "b").rename(self.site / "b")
        self.assertIn("missing member", self.refuse("inspect"))
        self.refuse("contributions", "merge")

    def test_settled_results_can_compete_again(self):
        for name in "abc":
            self.submit(name, {"readme": name.encode(), name: b"own\n"})
        self.reconcile("one", "a", "b")
        put(self.runs / "one/work/readme", b"ab")
        self.call("finish", "one", "ready", "--output", "readme", "--note", "ab")
        self.reconcile("two", "one", "c")
        self.assertEqual(self.states("two"), {"a": "agreed", "b": "agreed", "c": "agreed", "readme": "contested"})
        put(self.runs / "two/work/readme", b"abc")
        self.assertEqual(self.call("finish", "two", "ready", "--output", "readme", "--note", "abc")["status"], "passed")
        self.assertTrue(self.call("inspect")["complete"])


class Model(Case):
    """Compare the native table with a separate model on arbitrary valid trees."""

    NAMES = ["a", "b", "c", "a/a", "a/b", "b/a", "a/a/a", os.fsdecode(b"\xff"), "a b", "a-"]

    @staticmethod
    def valid(files):
        return all(files.get(path.rpartition("/")[0], "dir") == "dir" for path in files if "/" in path) and all(
            path.rpartition("/")[0] in files for path in files if "/" in path)

    def grow(self, rng, files):
        while True:
            result = dict(files)
            for name in rng.sample(self.NAMES, rng.randint(1, 5)):
                result[name] = rng.choice([None, None, "dir", "dir", "dir", b"1", b"2", b"3", "x", "y"])
            result = {name: value for name, value in result.items() if value is not None}
            if self.valid(result) and result != files:
                return result

    def snapshot(self, files):
        root = Path(tempfile.mkdtemp(dir=self.site)) / "in"
        root.mkdir()
        (root / "always").write_bytes(b"present\n")
        for name in sorted(files, key=os.fsencode):
            put(root / name, files[name])
        return run(YARD, "save", self.store, root).decode().strip()

    @staticmethod
    def read(root):
        result = {}
        for folder, dirs, names in os.walk(root):
            for name in dirs + names:
                path = Path(folder) / name
                key = str(path.relative_to(root))
                result[key] = (os.readlink(path) if path.is_symlink() else
                               "dir" if path.is_dir() else path.read_bytes())
        result.pop("always")
        return result

    def expected(self, current, pairs):
        claims = {}
        for name, (before, after) in pairs.items():
            for path in before.keys() | after.keys():
                if before.get(path) != after.get(path):
                    claims.setdefault(path, []).append((before.get(path), after.get(path)))
        states = {}
        for path, options in claims.items():
            here = current.get(path)
            live = [(old, new) for old, new in options if new != here]
            agreed = (len(live) == len(options) and len({repr(new) for _, new in live}) == 1
                      and any(old == here for old, _ in live))
            states[path] = "present" if not live else "agreed" if agreed else "contested"
        while True:
            start = dict(current)
            for path, state in states.items():
                if state == "agreed":
                    start[path] = next(new for _, new in claims[path] if new != current.get(path))
            start = {path: value for path, value in start.items() if value is not None}
            wanted = set(start) | {path for path, options in claims.items() if states[path] != "present"
                                   and any(new is not None for _, new in options)}
            broken = set()
            for path in wanted:
                above = [path[:i] for i, c in enumerate(path) if c == "/"]
                closed = [a for a in above if states.get(a) == "agreed" and start.get(a) != "dir"]
                orphan = path in start and above and start.get(above[-1]) != "dir"
                broken.update(end for end in closed + [path] * bool(closed or orphan) if states.get(end) == "agreed")
            if not broken:
                return states, start, claims
            states.update(dict.fromkeys(broken, "contested"))

    def test_random_trees(self):
        count = int(os.environ.get("YARD_RECONCILE_TRIALS", "6"))
        seed = int(os.environ.get("YARD_RECONCILE_SEED", "20261265"))
        self.seed({"always": b"present\n"})
        with ThreadPoolExecutor(max_workers=4) as workers:
            found = list(workers.map(lambda trial: self.trial(seed, trial), range(count)))
        self.assertTrue(self.call("inspect")["complete"])
        if "YARD_RECONCILE_SEED" not in os.environ:
            self.assertEqual(set().union(*found), {"present", "agreed", "contested"})

    def trial(self, seed, trial):
        """One set of competing answers. Every failure names its seed and trial."""
        rng = random.Random(seed * 1000 + trial)
        current = self.grow(rng, {})
        older = self.grow(rng, current) if rng.random() < 0.5 else current
        ids = {id(files): self.snapshot(files) for files in (current, older)}
        pairs = {}
        for i in range(rng.randint(2, 4)):
            before = rng.choice([current, older])
            # Some answers to the older input include part of what won since.
            after = self.grow(rng, current if rng.random() < 0.4 else before)
            if after == before:
                continue
            name = f"t{trial}m{i}"
            changed = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
            flags = [word for path in changed for word in ("--allow", path)]
            self.call("propose", name + "p", "x", ids[id(before)], ids[id(before)], self.snapshot(after), *flags)
            self.call("recheck", name, name + "p", "--check", "/bin/true")
            if any(after.get(path) != current.get(path) for path in changed):
                pairs[name] = (before, after)
        if len(pairs) < 2:
            return set()
        states, start, claims = self.expected(current, pairs)
        key = f"t{trial}"
        try:
            self.call("reconcile", key, "x", ids[id(current)], *pairs, "--allow", "added", "--check", "/bin/true")
            rows = self.call("contributions", key)["paths"]
            actual = {os.fsdecode(bytes.fromhex(row["path_hex"])): row["state"] for row in rows}
            self.assertEqual(actual, states)
            work = self.runs / key / "work"
            self.assertEqual(self.read(work), start)
            self.settle(rng, key, work, current, start, states, claims, pairs)
        except AssertionError as error:
            raise AssertionError(f"YARD_RECONCILE_SEED={seed} trial {trial}") from error
        return set(states.values())

    def settle(self, rng, key, work, current, start, states, claims, pairs):
        """Pick arbitrary outcomes. Yard must accept exactly the valid trees."""
        final, flags = dict(start), []
        for path, state in sorted(states.items()):
            if state == "present" or (state == "agreed" and rng.random() < 0.7):
                continue
            options = [new for _, new in claims[path]] + [current.get(path), b"new"]
            value = rng.choice(options)
            if value == current.get(path):
                flags += ["--keep", path]
            elif value is None:
                flags += ["--delete", path]
            else:
                flags += ["--output", path]
            final[path] = value
        if rng.random() < 0.3:
            final["added"] = b"work"
            flags += ["--output", "added"]
        final = {path: value for path, value in final.items() if value is not None}
        shutil.rmtree(work)
        work.mkdir()
        (work / "always").write_bytes(b"scratch\n")
        if not self.valid(final) or final == current:
            for path in sorted(final, key=os.fsencode):
                if (work / path).parent.is_dir() and not (work / path).parent.is_symlink():
                    put(work / path, final[path])
            self.refuse("finish", key, "ready", *flags, "--note", "why")
            return
        for path in sorted(final, key=os.fsencode):
            put(work / path, final[path])
        done = self.call("finish", key, "ready", *flags, "--note", "why")
        self.assertEqual(done["status"], "passed")
        self.assertEqual(self.read(self.restored(done["candidate"])), final)
        for row in self.call("contributions", key)["paths"]:
            path = os.fsdecode(bytes.fromhex(row["path_hex"]))
            value = final.get(path)
            offered = value in [new for _, new in claims[path]]
            self.assertEqual(row["outcome"], "kept" if value == current.get(path) else
                             "taken" if offered else "reworked")
            # A kept entry can still hold a change the current tree already had.
            self.assertEqual(row["from"], [
                name for name, (before, after) in sorted(pairs.items())
                if before.get(path) != after.get(path) and after.get(path) == value])


if __name__ == "__main__":
    unittest.main()

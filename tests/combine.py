"""Review a deterministic group of checked results without selecting any member first."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from backup import ABSENT, RECOVER, YARD, record, run, sha, tree


class Combined(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name)
        self.store = self.site / "store"
        self.runs = self.site / "jobs"
        self.src = self.site / "src"
        self.src.mkdir()
        (self.src / "empty").mkdir()
        for name, data in [("timeout", "1\n"), ("retries", "2\n"), ("remove", "deprecated\n"),
                           ("readme", "old\n"), ("tool", "command\n")]:
            (self.src / name).write_text(data)
        self.base = run(YARD, "save", self.store, self.src).decode().strip()
        self.seed = self.call("seed", self.base)
        self.check = self.site / "check"
        self.check.write_text('#!/bin/sh\nset -eu\nread -r t < timeout\nread -r n < retries\n'
                              'test "$((t * n))" -le 4\ntest ! -e scratch\n')
        self.check.chmod(0o700)

    def call(self, op, *args):
        return record(op, self.store, self.runs, *args)

    def refuse(self, op, *args):
        run(YARD, op, self.store, self.runs, *args, code=1)

    def submit(self, name, values, base=None, checker=True):
        flags = [part for path in values for part in ("--allow", path)]
        if checker:
            flags.extend(["--check", self.check])
        self.call("start", name, "work", base or self.base, *flags)
        work = self.runs / name / "work"
        (work / "scratch").touch()
        output = []
        for path, value in values.items():
            dest = work / path
            if value == "dir":
                dest.mkdir()
            elif value == "exec":
                dest.chmod(0o755)
            elif isinstance(value, bytes):
                dest.write_bytes(value)
            elif value is not None:
                dest.symlink_to(value)
            output.extend(["--output" if value is not None else "--delete", path])
        state = self.call("finish", name, "ready", *output)
        self.call("clean", name)
        return state

    def combine(self, *members, name="group"):
        return self.call("combine", name, "assemble", self.base, *members)

    def test_green_parts_must_pass_as_one_tree(self):
        one = self.submit("a", {"timeout": b"2\n"})
        two = self.submit("b", {"retries": b"4\n"})
        self.assertEqual([one["status"], two["status"]], ["passed", "passed"])
        pending = self.combine("a", "b")
        self.assertEqual(self.combine("b", "a"), pending)
        self.assertEqual([pending["status"], pending["derivation"], pending["workspace"]],
                         ["unverified", "combine", None])
        self.assertEqual(pending["checks"], [])
        self.assertFalse((self.runs / "group/work").exists())
        self.assertEqual(self.call("current"), self.seed)
        self.refuse("adopt", "group", self.seed["id"])
        self.refuse("recheck", "none", "group")
        failed = self.call("recheck", "all", "group", "--check", self.check)
        self.assertEqual((failed["candidate"], failed["status"]), (pending["candidate"], "failed"))
        self.refuse("adopt", "all", self.seed["id"])
        self.assertEqual(self.call("current"), self.seed)
        self.assertEqual(self.call("status", "a"), one)
        self.assertEqual(self.call("status", "b"), two)
        self.assertTrue(self.call("inspect")["complete"])

    def test_three_contributors_one_decision_undo_and_packed_recovery(self):
        vault, peer = self.site / "out", self.site / "peer"
        initial = self.call("backup", vault, "--incremental")["generation"]
        record("transfer", vault, initial, peer)
        odd = os.fsdecode(b"doc/line\n\xff")
        self.submit("doc", {"doc": "dir", "doc/up": "../readme", odd: b"\xff\0\n", "tool": b"command\n"})
        self.submit("program", {"tool": "exec", "remove": None})
        self.submit("word", {"readme": b"updated\n"})
        before = set((self.store / "snapshots").iterdir())
        orders = [("doc", "word", "program"), ("program", "doc", "word")] * 3
        with ThreadPoolExecutor(max_workers=6) as workers:
            replies = list(workers.map(lambda names: self.combine(*names), orders))
        only = replies[0]
        self.assertTrue(all(reply == only for reply in replies))
        self.assertEqual([row["attempt"] for row in only["members"]], ["doc", "program", "word"])
        self.assertEqual(only["deletions"], ["remove"])
        self.assertEqual(set((self.store / "snapshots").iterdir()) - before,
                         {self.store / "snapshots" / only["candidate"]})
        destination = self.site / "review"
        run(RECOVER, "restore", self.store, only["candidate"], destination)
        self.assertEqual((destination / "doc/up").read_bytes(), b"updated\n")
        self.assertEqual((destination / odd).read_bytes(), b"\xff\0\n")
        self.assertFalse((destination / "scratch").exists())
        self.assertFalse((destination / "remove").exists())
        self.assertTrue(os.access(destination / "tool", os.X_OK))
        self.assertTrue((destination / "empty").is_dir())
        good = self.call("recheck", "checked", "group", "--check", self.check)
        chosen = self.call("adopt", "checked", self.seed["id"])
        self.assertEqual(chosen["previous"], self.seed["id"])
        self.assertEqual(chosen["snapshot"], good["candidate"])
        header = self.call("inspect")
        saved = {row["attempt"]: row for row in header["attempts"]}
        self.assertEqual(saved["group"]["members"], only["members"])
        for item in only["members"]:
            self.assertEqual(item["evidence"], saved[item["attempt"]]["digest"])
            self.assertEqual(self.call("status", item["attempt"], "--expect", item["evidence"])["status"], "passed")
            self.refuse("status", item["attempt"], "--expect", ABSENT)
        final = self.call("backup", vault, "--incremental")["generation"]
        packet = self.site / "change.pack"
        record("pack", vault, initial, final, packet)
        shutil.rmtree(vault)
        shutil.rmtree(self.store)
        shutil.rmtree(self.runs)
        record("unpack", packet, final, peer)
        shutil.rmtree(peer / initial)
        record("restore-runner", peer, final, self.site / "replacement")
        self.store, self.runs = self.site / "replacement/store", self.site / "replacement/runs"
        self.assertEqual(self.call("inspect"), header)
        self.assertEqual(self.call("status", "group"), only)
        self.assertEqual(self.call("current"), chosen)
        inverse = self.call("undo", "back", "checked", "reverse", chosen["snapshot"])
        self.assertEqual(inverse["candidate"], self.base)
        self.assertEqual(self.call("adopt", "back", chosen["id"])["snapshot"], self.base)

    def test_rejected_inputs_and_cross_tree_conflicts_preserve_generation(self):
        first = self.submit("one", {"readme": b"new"})
        self.submit("same", {"readme": b"new"})
        self.submit("other", {"readme": b"different"})
        self.submit("unchanged", {"timeout": b"1\n"})
        self.submit("later", {"file": b"another base"}, base=first["candidate"])
        self.submit("unverified", {"value": b"unknown"}, checker=False)
        self.submit("failed", {"timeout": b"5\n"})
        self.submit("drop", {"empty": None})
        self.submit("add", {"empty/child": b"nested"})
        previous = self.call("inspect")
        layout = tree(self.store), tree(self.runs)
        for parts in [(), ("one",), ("one", "one"), ("one", "unknown"), ("one", "unchanged"),
                      ("one", "same"), ("one", "other"), ("one", "failed"), ("one", "later"),
                      ("one", "unverified"), ("one", "group"), ("drop", "add"), ("one",) * 65]:
            with self.subTest(members=parts):
                self.refuse("combine", "group", "assemble", self.base, *parts)
                self.assertFalse((self.runs / "group").exists())
        self.assertEqual((tree(self.store), tree(self.runs)), layout)
        self.assertEqual(self.call("inspect"), previous)
        self.assertEqual(self.call("backup", self.site / "vault")["generation"], previous["generation"])

    def test_evidence_edges_are_checked_independently_of_valid_snapshot_ids(self):
        a = self.submit("a", {"readme": b"new"})
        self.submit("b", {"timeout": b"2\n"})
        self.combine("a", "b")
        group = self.runs / "group/state"
        original = group.read_bytes()
        good = self.call("inspect")
        fields = original[65:].split(b"\0")
        member = fields.index(b"member") + 1
        # Model ordinary damaged metadata with a matching local checksum.
        # An existing snapshot or contributor alone cannot justify the set.
        for position, replacement in [(8, a["candidate"].encode()), (member + 1, ABSENT.encode()),
                                      (member, b"gone"), (member, b"group")]:
            bad = fields.copy()
            bad[position] = replacement
            data = b"\0".join(bad)
            group.write_bytes(sha(data).encode() + b"\n" + data)
            self.refuse("inspect")
            self.refuse("backup", self.site / "vault", "--incremental")
            group.write_bytes(original)
        (self.runs / "a").rename(self.site / "lost")
        self.refuse("inspect")
        (self.site / "lost").rename(self.runs / "a")
        self.assertEqual(self.call("inspect"), good)

    def test_nested_groups_and_a_shared_ancestor(self):
        for name in ("a", "b", "c", "d"):
            self.submit(name, {name: name.encode()})
        for name, parts in [("first", ("a", "b")), ("second", ("c", "d")), ("other", ("b", "c"))]:
            self.combine(*parts, name=name)
            self.call("recheck", "ok-" + name, name, "--check", self.check)
        self.refuse("combine", "overlap", "assemble", self.base, "ok-other", "ok-first")
        proposal = self.combine("ok-second", "ok-first", name="all")
        self.assertEqual(proposal["outputs"], ["a", "b", "c", "d"])
        self.assertTrue(self.call("inspect")["complete"])


if __name__ == "__main__":
    unittest.main()

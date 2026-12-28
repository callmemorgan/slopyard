"""A sender and receiver exchange selected paths without sharing a runner or Git."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest

from backup import ABSENT, RECOVER, YARD, record, run, sha, tree


MAGIC = b"yard-offer-v1\n"


def change(name, before, after, body=b""):
    return b"\0".join((name, before, after, str(len(body)).encode(), body))


def file(data, kind=b"f"):
    return kind + b" " + sha(data).encode()


class Exchange(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = self.root / "sender"
        self.site.mkdir()
        self.source = self.site / "src"
        self.source.mkdir()
        self.before, self.jobs = self.site / "store", self.site / "runs"
        self.store, self.runs = self.root / "receiver", self.root / "tasks"
        self.offer = self.root / "change"
        (self.source / "modified").write_bytes(b"sender before\n")
        (self.source / "mode").write_bytes(b"tool\n")
        (self.source / "remove").write_bytes(b"remove this\n")
        (self.source / "own").write_bytes(b"unrelated original\n")
        self.original = run(YARD, "save", self.before, self.source).decode().strip()
        (self.source / "own").write_bytes(b"receiver changed this\n")
        (self.source / "local").write_bytes(b"receiver only\n")
        self.base = run(YARD, "save", self.store, self.source).decode().strip()
        self.initial = record("seed", self.store, self.runs, self.base)

    def publish(self, name="send", checker="/bin/true"):
        odd = os.fsdecode(b"dir/item-\xff\n")
        outputs = ["modified", "mode", "empty", "dir", odd, "dir/up", "own"]
        flags = [v for path in outputs + ["remove", "unused"] for v in ("--allow", path)]
        record("start", self.before, self.jobs, name, "private-job", self.original,
               *flags, "--check", checker)
        work = self.jobs / name / "work"
        (work / "modified").write_bytes(b"shared result\0\n")
        (work / "mode").chmod(0o755)
        (work / "empty").touch()
        (work / "dir").mkdir()
        (work / odd).write_bytes(b"weird bytes\xfe")
        (work / "dir/up").symlink_to("../modified")
        (work / "unused").write_bytes(b"never transmitted")
        record("checkpoint", self.before, self.jobs, name, "--note", "sensitive checkpoint")
        (work / ".env").write_bytes(b"sensitive configuration")
        flags = [v for path in outputs for v in ("--output", path)]
        state = record("finish", self.before, self.jobs, name, "ready", *flags, "--delete", "remove",
                       "--note", "sensitive result")
        record("clean", self.before, self.jobs, name)
        return state

    def receive(self, oid, key="inbox", base=None, fail=False):
        args = ("receive", self.store, self.runs, key, "receiver", base or self.base, self.offer, "--expect", oid)
        if fail:
            run(YARD, *args, code=1)
            self.assertFalse((self.runs / key).exists())
            self.assertTrue(record("inspect", self.store, self.runs)["complete"])
        else:
            return record(*args)

    def test_source_selection_only_and_local_authority(self):
        task = self.publish()
        args = ("offer", self.before, self.jobs, "send", self.offer)
        plan = record(*args, "--dry-run")
        self.assertFalse(self.offer.exists())
        shipped = record(*args)
        self.assertEqual(plan, dict(shipped, status="planned"))
        data = self.offer.read_bytes()
        self.assertEqual((shipped["bytes"], shipped["id"]), (len(data), sha(data)))
        self.assertEqual(self.offer.stat().st_mode & 0o777, 0o400)
        run(YARD, *args, code=1)
        self.assertEqual(data, self.offer.read_bytes())
        for forbidden in ("sender before", "remove this", "unrelated original", "own", "unused",
                          "never transmitted", "sensitive", ".env", "private-job", "/bin/true",
                          str(self.site), task["base"], task["candidate"], task["checkpoint"]):
            self.assertNotIn(forbidden.encode(), data)
        # Bytes are canonical across different sender names, checker results
        # and private histories. Even a local failure carries no authority.
        failed = self.publish("another", "/bin/false")
        self.assertEqual(failed["status"], "failed")
        second = record("offer", self.before, self.jobs, "another", self.root / "second")
        self.assertEqual(second, shipped)
        shutil.rmtree(self.site)
        self.receive(ABSENT, fail=True)
        offer = self.receive(shipped["id"])
        self.assertEqual(self.receive(shipped["id"]), offer)
        self.assertEqual((offer["derivation"], offer["status"], offer["workspace"], offer["checks"]),
                         ("proposal", "unverified", None, []))
        self.assertEqual(offer["base"], self.base)
        self.assertNotIn("own", offer["allowed"])
        self.assertEqual(offer["deletions"], ["remove"])
        self.assertEqual(record("current", self.store, self.runs), self.initial)
        run(YARD, "adopt", self.store, self.runs, "inbox", self.initial["id"], code=1)
        run(YARD, "recheck", self.store, self.runs, "empty", "inbox", code=1)
        dest = self.root / "review"
        run(RECOVER, "restore", self.store, offer["candidate"], dest)
        self.assertEqual((dest / "local").read_bytes(), b"receiver only\n")
        self.assertEqual((dest / "own").read_bytes(), b"receiver changed this\n")
        self.assertFalse((dest / "remove").exists())
        self.assertFalse((dest / ".env").exists())
        self.assertEqual((dest / "dir/up").read_bytes(), b"shared result\0\n")
        self.assertEqual((dest / os.fsdecode(b"dir/item-\xff\n")).read_bytes(), b"weird bytes\xfe")
        self.assertTrue(os.access(dest / "mode", os.X_OK))
        self.assertEqual((dest / "empty").read_bytes(), b"")
        self.assertEqual(record("recheck", self.store, self.runs, "first", "inbox",
                                "--check", "/bin/false")["status"], "failed")
        run(YARD, "adopt", self.store, self.runs, "first", self.initial["id"], code=1)
        checked = record("recheck", self.store, self.runs, "ok", "inbox", "--check", "/bin/true",
                         "--input", f"tool={YARD.resolve()}")
        self.assertEqual(checked["candidate"], offer["candidate"])
        adopted = record("adopt", self.store, self.runs, "ok", self.initial["id"])
        self.assertEqual(adopted["snapshot"], offer["candidate"])
        inverse = record("undo", self.store, self.runs, "undo", "ok", "back", adopted["snapshot"])
        self.assertEqual(inverse["candidate"], self.base)
        self.assertTrue(record("inspect", self.store, self.runs)["complete"])

    def test_adapter_proof_is_bounded_local_data(self):
        self.publish()
        shipped = record("offer", self.before, self.jobs, "send", self.offer)
        args = ("receive", self.store, self.runs, "new", "job", self.base, self.offer,
                "--expect", shipped["id"], "--proof")
        for text in (b"", b"\xff", b"X" * 4096, b'"' * 2090):
            run(YARD, *args, text, code=1)
            self.assertFalse((self.runs / "new").exists())
        result = record(*args, "receiver-only\nquoted \"proof\"")
        self.assertEqual(result["status"], "unverified")
        run(YARD, *args, "different", code=1)
        exported = record("offer", self.store, self.runs, "new", self.root / "again")
        self.assertEqual(exported, shipped)

    def test_conflict_is_detected_before_import(self):
        self.publish()
        shipped = record("offer", self.before, self.jobs, "send", self.offer)
        for affected in ("remove", "modified", "mode", "empty"):
            with self.subTest(changed=affected):
                version = self.root / ("source-" + affected)
                shutil.copytree(self.source, version)
                if affected == "mode":
                    (version / affected).chmod(0o755)
                else:
                    (version / affected).write_bytes(b"different local change")
                snapshot = run(YARD, "save", self.store, version).decode().strip()
                prior = tree(self.store), tree(self.runs)
                self.receive(shipped["id"], base=snapshot, fail=True)
                self.assertEqual((tree(self.store), tree(self.runs)), prior)

    def test_invalid_and_reserved_records(self):
        value = b"content"
        good = change(b"new", b"-", file(value), value)
        bad = [b"", b"bad", good[:-1], good + b"more", good * 2,
               change(b"new", b"-", b"-"), change(b"new", b"-", b"d -", value),
               change(b"new", b"-", file(value), b"different"),
               change(b"new", b"-", file(value, b"z"), value),
               good.replace(b"\x007\0", b"\x0007\0"), good.replace(b"\x007\0", b"\x00" + b"9"*80 + b"\0")]
        for name in (b"", b"/new", b"new//file", b"../new", b".env", b"nested/.env.example",
                     b".yard-private-v1/x", b".git/config", b".yard/x", b".yard-runs/a"):
            bad.append(change(name, b"-", file(value), value))
        before = tree(self.store)
        for i, body in enumerate(bad):
            with self.subTest(case=i):
                self.offer.write_bytes(MAGIC + body)
                self.receive(sha(self.offer.read_bytes()), fail=True)
        self.assertEqual(tree(self.store), before)
        # A valid envelope still must produce a valid tree.
        for name, kind, content in [(b"bad", b"l", b"/absolute"), (b"bad", b"p", b"../escape"),
                                    (b"absent/file", b"f", b"missing parent")]:
            self.offer.write_bytes(MAGIC + change(name, b"-", file(content, kind), content))
            self.receive(sha(self.offer.read_bytes()), fail=True)
        self.assertEqual(run(YARD, "list", self.store), (self.base+"\n").encode())

    def test_open_or_unchanged_work_cannot_be_offered(self):
        record("start", self.before, self.jobs, "work", "job", self.original, "--fixed", "own")
        args = ("offer", self.before, self.jobs, "work", self.offer)
        run(YARD, *args, code=1)
        record("finish", self.before, self.jobs, "work", "ready")
        run(YARD, *args, code=1)
        self.assertFalse(self.offer.exists())


if __name__ == "__main__":
    unittest.main()

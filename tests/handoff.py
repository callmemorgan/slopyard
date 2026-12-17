"""Black-box tests for a runner transferring a single operation's receipt."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from roundtrip import HEADER, TREE, manifest, populate, record, sha

ROOT = Path(__file__).resolve().parents[1]
YARD, RECOVER = ROOT / "yard", ROOT / "yard-recover"
ALIAS, OP = "builds", "build-17/attempt-1"
POLICY = (
    "tracking=explicit",
    "storage=local",
    "encryption=none",
    "sync=none",
    "publication=none",
    "access=os",
    "retention=keep",
)


def receipt(oid, alias=ALIAS, operation=OP):
    obj = {
        "type": "capture.completed.v1",
        "operation": operation,
        "snapshot": {"store": alias, "format": "yard-snapshot-v1", "id": oid},
    }
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode()


class Handoff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.store, self.root = self.work / "store", self.work / "src"
        populate(self.root, TREE)
        self.oid = sha(manifest(TREE))
        self.want = (self.oid + "\n").encode()

    def cli(self, *args, data=None, status=0):
        res = subprocess.run(
            args, cwd=self.work, input=data, capture_output=True, timeout=30, check=False
        )
        self.assertEqual(res.returncode, status, (args, res.stderr))
        if status:
            self.assertEqual(res.stdout, b"")
            self.assertTrue(res.stderr)
        else:
            self.assertEqual(res.stderr, b"")
        return res.stdout

    def capture(self, *policy, alias=ALIAS, op=OP, status=0):
        return self.cli(YARD, "capture", self.store, self.root, alias, op, *policy, status=status)

    def resolve(self, data, prior=None, *, alias=ALIAS, op=OP, store=None, status=0):
        args = [YARD, "resolve", store or self.store, alias, op]
        if prior is not None:
            args.append(prior)
        return self.cli(*args, data=data, status=status)

    def test_relocation_and_independent_recovery(self):
        raw = self.capture()
        self.assertEqual(raw, receipt(self.oid))
        for policy in (reversed(POLICY), ("encryption=none", "retention=keep")):
            self.assertEqual(self.capture(*policy), raw)

        copy, dest = self.work / "relocated", self.work / "restored"
        shutil.copytree(self.store, copy)
        shutil.rmtree(self.store)
        shutil.rmtree(self.root)
        self.assertEqual(self.resolve(raw, store=copy), self.want)
        self.assertEqual(sorted(os.listdir(copy)), ["blobs", "snapshots"])
        self.assertEqual(self.cli(RECOVER, "verify", copy, self.oid), self.want)
        self.assertEqual(self.cli(RECOVER, "restore", copy, self.oid, dest), self.want)
        self.assertEqual(self.cli(YARD, "save", self.work / "resave", dest), self.want)
        self.cli(RECOVER, "restore", copy, self.oid, dest, status=1)

    def test_duplicates_independent_jobs_and_conflicts(self):
        first = self.capture()
        self.assertEqual(self.capture(), first)
        self.assertEqual(self.resolve(first, self.oid), self.want)
        for alias, op in ((ALIAS, "job-2"), ("mirror", OP)):
            other = self.capture(alias=alias, op=op)
            self.assertEqual(other, receipt(self.oid, alias, op))
            self.assertEqual(self.resolve(other, alias=alias, op=op), self.want)
            self.resolve(first, alias=alias, op=op, status=1)
        self.assertEqual(os.listdir(self.store / "snapshots"), [self.oid])

        (self.root / "empty").write_bytes(b"v2")
        new = sha(manifest({**TREE, b"empty": ("f", b"v2")}))
        changed = self.capture()
        self.assertEqual(changed, receipt(new))
        self.resolve(changed, self.oid, status=1)
        self.resolve(first, new, status=1)
        # Without a prior ID there is no journal to consult.
        self.assertEqual(self.resolve(first), self.want)

    def test_labels(self):
        bad = ("", ".x", "_x", "-x", "a b", 'a"b', "a\\b", "a\nb", "café", "a" * 129)
        for alias in (*bad, "team/builds"):
            self.capture(alias=alias, status=1)
            self.resolve(receipt(self.oid, alias), status=1)
        for op in (*bad, "/build"):
            self.capture(op=op, status=1)
            self.resolve(receipt(self.oid, ALIAS, op), status=1)
        self.assertFalse(self.store.exists())
        for alias, op in (("a", "1"), ("a" + "b0._-" * 25 + "cd", "A" + "9._-/" * 25 + "z1")):
            raw = self.capture(alias=alias, op=op)
            self.assertEqual(raw, receipt(self.oid, alias, op))
            self.assertEqual(self.resolve(raw, alias=alias, op=op), self.want)

    def test_policy_preflight(self):
        for setting in (
            "tracking=auto",
            "storage=remote",
            "encryption=required",
            "sync=auto",
            "publication=public",
            "access=managed",
            "retention=prune",
            "unknown=none",
            "TRACKING=explicit",
            "encryption",
            "=none",
            "encryption=",
            "",
        ):
            self.capture(setting, status=1)
        self.capture("sync=none", "sync=none", status=1)
        self.capture("sync=none", "sync=remote", status=1)
        self.assertFalse(self.store.exists())

        self.capture()
        before = set(self.store.glob("*/*"))
        (self.root / "extra").write_bytes(b"never-store")
        self.capture("encryption=required", status=1)
        for name in (".env.example", ".git", ".yard"):
            (self.root / name).write_bytes(b"x")
            self.capture(status=1)
            (self.root / name).unlink()
        self.assertEqual(set(self.store.glob("*/*")), before)

    def test_receipt_parsing(self):
        raw = self.capture()
        padded = raw.rjust(4096)
        reordered = json.dumps(dict(reversed(json.loads(raw).items())), indent=2).encode()
        escaped = raw.replace(b'"type"', rb'"\u0074ype"').replace(b"/", rb"\/")
        for data in (raw.rstrip(), padded, reordered, escaped, raw.replace(b"/", rb"\u002F")):
            self.assertEqual(self.resolve(data, self.oid), self.want)

        for data in (b"", b" \t\n", b"[]", b"null", raw[:-2], raw + raw, raw + b"\0", b" " + padded):
            self.resolve(data, status=1)
        for old, new in (
            (b"}}", b"},}"),
            (b"/", rb"\x2f"),
            (b"/", rb"\u006"),
            (b"/", rb"\u00e9"),
            (b"/", b"\0"),
            (b'"type":"capture.completed.v1",', b""),
            (b'"store":', b'"extra":"x","store":'),
            (b'"type":', b'"extra":1,"type":'),
            (b'"type":', rb'"\u0074ype":"capture.completed.v1","type":'),
            (b'"id":', b'"id":"' + sha(HEADER).encode() + b'","id":'),
            (b'"' + OP.encode() + b'"', b"null"),
            (b"completed.v1", b"completed.v0"),
            (b"completed.v1", b"completed.v2"),
            (b"snapshot-v1", b"snapshot-v0"),
            (b"snapshot-v1", b"snapshot-v2"),
            (self.oid.encode(), self.oid.upper().encode()),
            (self.oid.encode(), b"ab"),
        ):
            with self.subTest(replacement=new):
                self.resolve(raw.replace(old, new, 1), status=1)
        for prior in ("", self.oid.upper(), self.oid[:-1]):
            self.resolve(raw, prior, status=1)

    def test_missing_or_invalid_objects_never_select_another_snapshot(self):
        first = self.capture()
        (self.root / "empty").write_bytes(b"newer")
        newer = self.capture(op="job-2")
        link = self.work / "store-link"
        link.symlink_to(self.store)
        self.resolve(first, store=link, status=1)
        self.resolve(first, store=self.work / "absent", status=3)
        snapshot = self.store / "snapshots" / self.oid
        snapshot.unlink()
        self.resolve(first, self.oid, status=3)
        self.resolve(newer, op="job-2")
        snapshot.write_bytes(HEADER)
        self.resolve(first, status=1)
        snapshot.write_bytes(manifest(TREE))
        blob = self.store / "blobs" / sha(b"")
        blob.unlink()
        self.resolve(first, status=3)
        blob.write_bytes(b"corrupt")
        self.resolve(first, status=1)
        blob.unlink()
        blob.symlink_to(self.root / "empty")
        self.resolve(first, status=1)
        for invalid in (
            b"yard-snapshot-v0\n",
            b"yard-snapshot-v2\n",
            HEADER + record("d", "-", b"missing/child"),
        ):
            oid = sha(invalid)
            (self.store / "snapshots" / oid).write_bytes(invalid)
            self.resolve(receipt(oid), status=1)


if __name__ == "__main__":
    unittest.main()

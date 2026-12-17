"""Test the public Slop command surface with a working directory outside the build."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

YARD = Path(__file__).resolve().parents[1] / "yard"


class Queries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.root = self.work / "input"
        self.root.mkdir()
        self.store = self.work / "store"

    def yard(self, *args, fail=False):
        result = subprocess.run(
            [YARD, *args], cwd=self.root, capture_output=True, timeout=20, check=False
        )
        if fail:
            self.assertEqual(result.returncode, 1, args)
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, b"")
        return result.stdout

    def save(self):
        return self.yard("save", "../store", ".").strip().decode()

    def test_diff(self):
        empty = self.save()
        one = self.root / "z"
        one.write_bytes(b"same")
        strange = b"a\n\xff"
        (self.root / os.fsdecode(strange)).mkdir()
        old = self.save()
        one.chmod(0o755)
        (self.root / os.fsdecode(strange)).rmdir()
        (self.root / "x").write_bytes(b"")
        new = self.save()

        def changes(a, b):
            lines = self.yard("diff", self.store, a, b).splitlines()
            return [
                (bytes.fromhex(r["path_hex"]), r["before"], r["after"])
                for r in map(json.loads, lines)
            ]

        blob = hashlib.sha256(b"same").hexdigest()
        expected = [
            (strange, {"kind": "d", "id": None}, None),
            (b"x", None, {"kind": "f", "id": hashlib.sha256(b"").hexdigest()}),
            (b"z", {"kind": "f", "id": blob}, {"kind": "x", "id": blob}),
        ]
        self.assertEqual(changes(old, new), expected)
        self.assertEqual(changes(new, old), [(p, b, a) for p, a, b in expected])
        self.assertEqual(changes(new, new), [])
        self.assertEqual(changes(empty, empty), [])
        self.assertEqual([p for p, _, _ in changes(old, empty)], [strange, b"z"])
        self.assertEqual([p for p, _, _ in changes(empty, new)], [b"x", b"z"])
        self.assertEqual(
            self.yard("list", self.store).decode().splitlines(), sorted([empty, old, new])
        )
        for oid in (empty, old, new):
            manifest = self.yard("manifest", self.store, oid)
            self.assertEqual(hashlib.sha256(manifest).hexdigest(), oid)

        (self.store / "blobs" / blob).unlink()
        self.yard("manifest", self.store, new, fail=True)
        self.yard("diff", self.store, empty, old, fail=True)

    def test_preflight(self):
        (self.root / "a").write_text("nothing should be copied")
        (self.root / "nested").mkdir()
        for name in (".git", ".yard", ".env", ".env.local"):
            path = self.root / "nested" / name
            path.write_text("excluded")
            self.yard("save", self.store, self.root, fail=True)
            self.assertFalse(list(self.store.glob("snapshots/*")))
            self.assertFalse(list(self.store.glob("blobs/*")))
            path.unlink()
        self.yard("save", "inside", ".", fail=True)
        self.assertFalse((self.root / "inside").exists())

    def test_binary(self):
        # Larger than Slop's process output limit. File contents must not be
        # transported to the parent in a captured command reply.
        payload = bytes(range(256)) * 8193
        (self.root / "-").write_bytes(payload)
        oid = self.save()
        dest = self.work / "copy"
        self.yard("restore", self.store, oid, dest)
        self.assertEqual((dest / "-").read_bytes(), payload)
        bad = self.store / "blobs" / hashlib.sha256(payload).hexdigest()
        bad.unlink()
        bad.write_bytes(b"bad")
        self.yard("save", self.store, self.root, fail=True)
        self.assertEqual(bad.read_bytes(), b"bad")

    def test_invalid_arguments(self):
        self.assertIn(b"save", self.yard("--help"))
        oid = self.save()
        for args in (
            (),
            ("save",),
            ("save", "", "."),
            ("list", "missing"),
            ("restore", self.store, oid),
            ("manifest", self.store, "../other"),
            ("diff", self.store, oid, ""),
            ("verify", self.store, oid.upper()),
        ):
            with self.subTest(args=args):
                self.yard(*args, fail=True)

    def test_store_boundary(self):
        oid = self.save()
        alias = self.work / "alias"
        alias.symlink_to(self.store)
        for location in (self.store, self.store / "snapshots", self.store / "blobs", alias):
            dest = location / "extracted"
            self.yard("restore", self.store, oid, dest, fail=True)
            self.assertFalse(dest.exists())
        self.yard("save", alias, self.root, fail=True)
        self.yard("list", alias, fail=True)
        self.yard("save", self.store, self.store / "blobs", fail=True)
        self.yard("save", self.store, self.store / "snapshots", fail=True)
        self.yard("verify", alias, oid, fail=True)

    def test_late_failure_does_not_publish(self):
        for i in range(16):
            (self.root / str(i)).write_text(str(i))
        snapshot = self.save()
        (self.root / "0").write_text("new")
        (self.root / "z").symlink_to("../outside")
        self.yard("save", self.store, self.root, fail=True)
        self.assertEqual(self.yard("list", self.store), (snapshot + "\n").encode())
        self.yard("verify", self.store, snapshot)


if __name__ == "__main__":
    unittest.main()

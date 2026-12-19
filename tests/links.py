"""Black-box tests for parent-relative symbolic links and snapshot v2."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from roundtrip import HEADER, populate, record, sha

ROOT = Path(__file__).resolve().parents[1]
YARD, WRITER, READER = (ROOT / name for name in ("yard", "yard-io", "yard-recover"))
V2 = b"yard-snapshot-v2\n"


def encoded(tree):
    header = V2 if any(kind == "p" for kind, _ in tree.values()) else HEADER
    return header + b"".join(
        record(kind, "-" if kind == "d" else sha(data), path)
        for path, (kind, data) in sorted(tree.items())
    )


def populate_links(root, tree):
    populate(root, {
        path: ("l" if kind == "p" else kind, data)
        for path, (kind, data) in tree.items()
    })


class Links(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.store, self.runs = self.base / "store", self.base / "runs"
        self.root = self.base / "source"
        self.root.mkdir()

    def cli(self, *args, data=None, fail=False):
        done = subprocess.run(
            args, input=data, cwd=self.base, capture_output=True, timeout=30, check=False
        )
        info = (args, done.returncode, done.stdout, done.stderr)
        if fail:
            self.assertGreater(done.returncode, 0, info)
            self.assertEqual(done.stdout, b"", info)
            self.assertTrue(done.stderr, info)
        else:
            self.assertEqual(done.returncode, 0, info)
            self.assertEqual(done.stderr, b"", info)
        return done.stdout

    def save(self, tree, root=None):
        root = root or self.root
        populate_links(root, tree)
        oid = sha(encoded(tree))
        self.assertEqual(self.cli(YARD, "save", self.store, root), (oid + "\n").encode())
        self.assertEqual((self.store / "snapshots" / oid).read_bytes(), encoded(tree))
        return oid

    def action(self, op, *args, key="a"):
        return json.loads(self.cli(YARD, op, self.store, self.runs, key, *args))

    def test_version_selection_and_standalone_recovery(self):
        plain = {b"a": ("f", b"A"), b"local": ("l", b"./a")}
        self.save(plain)
        tree = {
            **plain,
            b"\xff": ("f", b"raw"),
            b"dir": ("d", None),
            b"dir/file": ("f", b"file"),
            b"dir/up": ("p", b"../a"),
            b"dir/dot": ("p", b".././a"),
            b"dir/parent": ("p", b".."),
            b"dir/\xff": ("p", b"../\xff"),
            b"dir/deep": ("d", None),
            b"dir/deep/up": ("p", b"../../dir/file"),
        }
        oid = self.save(tree, self.base / "full")
        if original := os.environ.get("YARD_V1_READER"):
            # Make may supply a path relative to the project. The child
            # runs in the fixture directory with an empty search path.
            original = Path(original).resolve()
            self.cli(original, "verify", self.store, oid, fail=True)
            self.cli(original, "restore", self.store, oid, self.base / "old", fail=True)
            self.assertFalse((self.base / "old").exists())
        self.assertEqual(self.cli(READER, "verify", self.store, oid), (oid + "\n").encode())
        dest = self.base / "restored"
        self.assertEqual(self.cli(READER, "restore", self.store, oid, dest), (oid + "\n").encode())
        root = os.fsencode(dest)
        found = {
            os.path.relpath(os.path.join(parent, name), root)
            for parent, dirs, files in os.walk(root) for name in dirs + files
        }
        self.assertEqual(found, set(tree))
        for path, (kind, data) in tree.items():
            if kind in ("l", "p"):
                self.assertEqual(os.readlink(os.path.join(root, path)), data)
            elif kind == "f":
                with open(os.path.join(root, path), "rb") as stream:
                    self.assertEqual(stream.read(), data)

    def test_invalid_source_targets(self):
        initial = self.save({})
        (self.root / "dir").mkdir()
        bad = (
            (b"bad", b"/absolute"),
            (b"bad", b"../a"),
            (b"bad", b"./../a"),
            (b"dir/bad", b"../../a"),
            (b"dir/bad", b"../a/../b"),
            (b"dir/bad", b".././../a"),
            (b"dir/bad", b"..//../a"),
        )
        for path, target in bad:
            with self.subTest(path=path, target=target):
                link = os.path.join(os.fsencode(self.root), path)
                os.symlink(target, link)
                try:
                    self.cli(YARD, "save", self.store, self.root, fail=True)
                finally:
                    os.unlink(link)
        self.assertEqual(self.cli(YARD, "list", self.store), (initial + "\n").encode())

    def test_seal_rejects_forged_formats_kinds_and_targets(self):
        initial = self.save({})

        def blob(data):
            (self.store / "blobs" / sha(data)).write_bytes(data)
            return sha(data)

        up, plain, payload = blob(b"../a"), blob(b"a"), blob(b"payload")
        directory = record("d", "-", b"dir")
        good = directory + record("p", up, b"dir/link")
        bad = [
            HEADER + good,
            V2,
            V2 + directory + record("l", plain, b"dir/link"),
            V2 + directory + record("p", "-", b"dir/link"),
            V2 + directory + record("p", sha(b"missing"), b"dir/link"),
            V2 + directory + record("l", up, b"dir/plain") + record("p", up, b"dir/up"),
            V2 + directory + record("p", up, b"dir/parent")
            + record("f", payload, b"dir/parent/escape"),
        ]
        for target in (b"", b"/absolute", b"a\0b", b"a", b"../../a",
                       b"../a/../b", b".././../a", b"..//../a"):
            bad.append(V2 + directory + record("p", blob(target), b"dir/link"))
        for data in bad:
            with self.subTest(manifest=data):
                self.cli(WRITER, "seal", self.store, data=data, fail=True)
                self.assertEqual(self.cli(YARD, "list", self.store), (initial + "\n").encode())
                oid = sha(data)
                path = self.store / "snapshots" / oid
                path.write_bytes(data)
                self.cli(READER, "verify", self.store, oid, fail=True)
                self.cli(READER, "restore", self.store, oid, self.base / "bad", fail=True)
                self.assertFalse((self.base / "bad").exists())
                path.unlink()

    def test_candidate_adds_and_removes_last_parent_link(self):
        tree = {b"dir": ("d", None), b"dir/file": ("f", b"base")}
        base = self.save(tree)
        self.action("start", "job/1", base, "--allow", "dir/up")
        (self.runs / "a/work/dir/up").symlink_to("../file")
        changed = self.action("finish", "ready", "--output", "dir/up")["candidate"]
        with_link = {**tree, b"dir/up": ("p", b"../file")}
        self.assertEqual((self.store / "snapshots" / changed).read_bytes(), encoded(with_link))
        self.action("start", "job/1", changed, "--allow", "dir/up", key="b")
        (self.runs / "b/work/dir/up").unlink()
        restored = self.action("finish", "ready", "--delete", "dir/up", key="b")["candidate"]
        self.assertEqual(restored, base)

    def test_checkpoint_restores_parent_link(self):
        base = self.save({b"dir": ("d", None), b"dir/file": ("f", b"base")})
        self.action("start", "job/1", base, "--fixed", "dir/file")
        (self.runs / "a/work/dir/up").symlink_to("../file")
        checkpoint = self.action("checkpoint")["checkpoint"]
        saved = self.runs / ".checkpoints/snapshots" / checkpoint
        self.assertTrue(saved.read_bytes().startswith(V2))
        self.action("finish", "interrupted")
        self.action("clean")
        self.action("resume", "a", key="b")
        self.assertEqual(os.readlink(self.runs / "b/work/dir/up"), "../file")
        self.assertEqual((self.runs / "b/work/dir/file").read_bytes(), b"base")

    def test_capture_receipt_and_resolve(self):
        tree = {b"dir": ("d", None), b"dir/file": ("f", b"base"),
                b"dir/up": ("p", b"../file")}
        populate_links(self.root, tree)
        oid = sha(encoded(tree))
        raw = self.cli(YARD, "capture", self.store, self.root, "builds", "job/1")
        receipt = json.loads(raw)
        self.assertEqual(receipt["type"], "capture.completed.v1")
        self.assertEqual(receipt["operation"], "job/1")
        self.assertEqual(receipt["snapshot"], {
            "store": "builds", "format": "yard-snapshot-v2", "id": oid
        })
        self.assertEqual(
            self.cli(YARD, "resolve", self.store, "builds", "job/1", data=raw),
            (oid + "\n").encode(),
        )
        self.cli(YARD, "resolve", self.store, "builds", "job/1",
                 data=raw.replace(b"snapshot-v2", b"snapshot-v1"), fail=True)


if __name__ == "__main__":
    unittest.main()

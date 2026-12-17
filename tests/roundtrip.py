"""Black-box tests for the Yard v1 format. Run from the project root after make."""

import hashlib
import os
import stat
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

READERS = (os.environ["YARD_V1_READER"],) if "YARD_V1_READER" in os.environ else ("./yard", "./yard-recover")
HEADER = b"yard-snapshot-v1\n"
BINARY = b"\x00\xff\x80\r\n\x00"
TREE = {
    b"a": ("d", None),
    b"a-": ("f", BINARY),  # Sorts before a/ even though a is a directory.
    b"a/empty": ("d", None),
    b"a/sub": ("d", None),
    b"a/sub/run": ("x", BINARY),
    b"a/\xff space\nfile": ("f", b"raw name"),
    b"alias": ("l", b"a"),
    b"dangling": ("l", b"missing"),
    b"empty": ("f", b""),
    b"link": ("l", b"a/\xff space\nfile"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def record(kind, oid, path):
    return f"{kind} {oid} {path.hex()}\n".encode("ascii")


def manifest(tree):
    return HEADER + b"".join(
        record(kind, "-" if kind == "d" else sha(data), path)
        for path, (kind, data) in sorted(tree.items())
    )


def populate(root, tree, reverse=False):
    # Either group or other execute alone is enough for kind x.
    modes = {"x": 0o610, "f": 0o664} if reverse else {"x": 0o601, "f": 0o600}
    stamp = 1600000000 if reverse else 1000000000
    for name in sorted(tree, reverse=reverse):
        kind, data = tree[name]
        path = os.path.join(os.fsencode(root), name)
        os.makedirs(path if kind == "d" else os.path.dirname(path), exist_ok=True)
        if kind == "l":
            os.symlink(data, path)
        elif kind != "d":
            with open(path, "wb") as stream:
                stream.write(data)
            os.chmod(path, modes[kind])
            os.utime(path, (stamp, stamp))


class RoundTrip(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.store = self.base / "store"
        self.root = self.base / "src"
        self.root.mkdir()

    def cli(self, *args, expect=None):
        result = subprocess.run(args, capture_output=True, timeout=30, check=False)
        info = (
            f"{args!r} exited {result.returncode}, "
            f"stdout={result.stdout!r}, stderr={result.stderr!r}"
        )
        if expect is None:
            self.assertGreater(result.returncode, 0, info)  # A signal is not a clean rejection.
        else:
            self.assertEqual(result.returncode, 0, info)
            self.assertEqual(result.stdout, (expect + "\n").encode("ascii"), info)

    def save(self, root, tree):
        data = manifest(tree)
        oid = sha(data)
        self.cli("./yard", "save", self.store, root, expect=oid)
        self.assertEqual((self.store / "snapshots" / oid).read_bytes(), data)
        return oid

    def check_tree(self, dest, tree):
        root = os.fsencode(dest)
        self.assertTrue(stat.S_ISDIR(os.lstat(root).st_mode), dest)
        found = {
            os.path.relpath(os.path.join(parent, name), root)
            for parent, dirs, files in os.walk(root)
            for name in dirs + files
        }
        self.assertEqual(found, set(tree))
        modes = {"d": stat.S_IFDIR | 0o755, "f": stat.S_IFREG | 0o644, "x": stat.S_IFREG | 0o755}
        for name, (kind, data) in tree.items():
            path = os.path.join(root, name)
            mode = os.lstat(path).st_mode
            if kind == "l":
                self.assertTrue(stat.S_ISLNK(mode), name)
                self.assertEqual(os.readlink(path), data, name)
            else:
                self.assertEqual(mode, modes[kind], name)
                if kind != "d":
                    with open(path, "rb") as stream:
                        self.assertEqual(stream.read(), data, name)

    def test_roundtrip(self):
        populate(self.root, TREE)
        old = self.save(self.root, TREE)
        other = self.base / "other"
        populate(other, TREE, reverse=True)
        self.assertEqual(self.save(other, TREE), old)
        blobs = {sha(data): data for kind, data in TREE.values() if kind != "d"}
        self.assertEqual({p.name: p.read_bytes() for p in (self.store / "blobs").iterdir()}, blobs)
        self.assertEqual(os.listdir(self.store / "snapshots"), [old])

        changed = dict(TREE)
        (self.root / "empty").unlink()
        del changed[b"empty"]
        run = self.root / "a/sub/run"
        run.write_bytes(b"changed")
        run.chmod(0o644)
        changed[b"a/sub/run"] = ("f", b"changed")
        new = self.save(self.root, changed)
        for reader in READERS:
            for oid, tree in ((old, TREE), (new, changed)):
                with self.subTest(reader=reader, oid=oid):
                    dest = self.base / (Path(reader).name + oid)
                    self.cli(reader, "verify", self.store, oid, expect=oid)
                    self.cli(reader, "restore", self.store, oid, dest, expect=oid)
                    self.check_tree(dest, tree)

    def test_existing_destination(self):
        populate(self.root, TREE)
        oid = self.save(self.root, TREE)
        empty, full, link = (self.base / name for name in ("empty", "full", "link"))
        empty.mkdir()
        full.mkdir()
        marker = full / "keep"
        marker.write_bytes(b"original")
        link.symlink_to("absent")
        for reader in READERS:
            for dest in (empty, full, marker, link):
                with self.subTest(reader=reader, dest=dest):
                    self.cli(reader, "restore", self.store, oid, dest)
                    self.assertEqual(os.listdir(empty), [])
                    self.assertEqual(os.listdir(full), ["keep"])
                    self.assertEqual(marker.read_bytes(), b"original")
                    self.assertEqual(os.readlink(link), "absent")
                    self.assertFalse(os.path.lexists(self.base / "absent"))

    def test_bad_sources(self):
        initial = self.save(self.root, {})
        for target in (None, "/absolute", "sub/../outside"):
            with self.subTest(target=target):
                path = self.root / "bad"
                if target is None:
                    os.mkfifo(path)
                else:
                    path.symlink_to(target)
                try:
                    self.cli("./yard", "save", self.store, self.root)
                finally:
                    path.unlink()
                self.assertEqual(os.listdir(self.store / "snapshots"), [initial])

    def reject(self, oid):
        for reader in READERS:
            with self.subTest(reader=reader, action="verify"):
                self.cli(reader, "verify", self.store, oid)
            with self.subTest(reader=reader, action="restore"):
                dest = self.base / (Path(reader).name + oid)
                self.cli(reader, "restore", self.store, oid, dest)
                self.assertFalse(os.path.lexists(dest), dest)
                self.assertFalse(os.path.lexists(self.base / "escape"))

    def test_corruption(self):
        (self.root / "a").write_bytes(b"abc")
        oid = self.save(self.root, {b"a": ("f", b"abc")})
        blob = self.store / "blobs" / sha(b"abc")
        blob.unlink()
        with self.subTest(problem="missing blob"):
            self.reject(oid)
        blob.write_bytes(b"xyz")
        with self.subTest(problem="wrong blob hash"):
            self.reject(oid)
        blob.unlink()
        blob.symlink_to(self.root / "a")
        with self.subTest(problem="symlink to correct bytes"):
            self.reject(oid)
        blob.unlink()
        blob.write_bytes(b"abc")
        snapshot = self.store / "snapshots" / oid
        snapshot.unlink()
        snapshot.write_bytes(HEADER)
        with self.subTest(problem="wrong manifest hash"):
            self.reject(oid)

    def test_malformed_manifests(self):
        self.save(self.root, {})
        # Hash each invalid object correctly so digest checks cannot mask parser bugs.
        (self.store / "blobs" / sha(b"a")).write_bytes(b"a")
        bad = [
            b"yard-snapshot-v2\n",
            HEADER + b"d - 61",
            HEADER + b"d  - 61\n",
            HEADER + b"d - 6A\n",
            HEADER + b"d - 61\nd - 61\n",
            HEADER + b"d - 62\nd - 61\n",
            HEADER + b"f - 61\n",
            HEADER + b"d - 61\n" + record("l", sha(b"a"), b"b") + record("d", "-", b"b/c"),
        ]
        for path in (
            b"",
            b".",
            b"..",
            b"../escape",
            os.fsencode(self.base / "escape"),
            b"a\0b",
            b"a//b",
            b"a/./b",
            b"a/../b",
            b"missing/child",
        ):
            parent = b"d - 61\n" if path.startswith(b"a/") else b""
            bad.append(HEADER + parent + record("d", "-", path))
        for target in (b"", b"/absolute", b"sub/../outside", b"a\0b"):
            (self.store / "blobs" / sha(target)).write_bytes(target)
            bad.append(HEADER + record("l", sha(target), b"link"))
        for data in bad:
            with self.subTest(manifest=data):
                oid = sha(data)
                (self.store / "snapshots" / oid).write_bytes(data)
                self.reject(oid)

    def test_concurrent_saves(self):
        initial = self.save(self.root, {})
        trees = [TREE, {**TREE, b"extra": ("f", b"extra")}]
        roots = [self.base / "one", self.base / "two"]
        for root, tree in zip(roots, trees):
            populate(root, tree)
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(self.save, roots * 2, trees * 2))
        self.assertEqual(set(os.listdir(self.store / "snapshots")), {initial, *ids})
        for oid in {initial, *ids}:
            for reader in READERS:
                self.cli(reader, "verify", self.store, oid, expect=oid)


if __name__ == "__main__":
    unittest.main()

"""Selective recovery must verify every installed byte and preserve path depth."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest

import roundtrip
from roundtrip import TREE, populate, record, sha


ROOT = Path(__file__).resolve().parents[1]
READERS = (ROOT / "yard", ROOT / "yard-recover")


class Extraction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source, self.store = self.base / "src", self.base / "store"
        self.dest = self.base / "selected"
        populate(self.source, TREE)
        self.tree = dict(TREE)
        self.oid = self.save()

    def save(self):
        return subprocess.check_output([READERS[0], "save", self.store, self.source],
                                       cwd="/", env={"PATH": ""}, timeout=20).decode().strip()

    def command(self, tool, *args):
        return subprocess.run([tool, *args], cwd=self.base, capture_output=True, timeout=20,
                              env={"PATH": ""})

    def run_extract(self, tool, *flags, dest=None, oid=None):
        return self.command(tool, "extract", self.store, oid or self.oid,
                            dest or self.dest, *flags)

    def selected(self, tool, dest, names, *flags):
        reply = self.run_extract(tool, *flags, dest=dest)
        self.assertEqual((reply.returncode, reply.stderr), (0, b""), reply)
        self.assertEqual(json.loads(reply.stdout),
                         {"type": "extract.v1", "snapshot": self.oid, "entries": len(names),
                          "manifest_entries": len(self.tree)})
        roundtrip.RoundTrip.check_tree(self, dest, {p: self.tree[p] for p in names})

    def reject(self, tool, *flags, **kw):
        before = set(self.base.iterdir())
        reply = self.run_extract(tool, *flags, **kw)
        self.assertGreater(reply.returncode, 0, reply)
        self.assertTrue(reply.stderr)
        self.assertEqual(reply.stdout, b"")
        self.assertEqual(set(self.base.iterdir()), before)
        self.assertFalse(any(p.name.startswith(".yard-recover-") for p in self.base.iterdir()))

    def test_exact_paths_and_subtrees_on_both_readers(self):
        raw = b"a/\xff space\nfile"
        for i, tool in enumerate(READERS):
            self.selected(tool, self.base / f"single{i}", {b"a", b"a/sub", b"a/sub/run", raw},
                          "--entry", "a/sub/run", "--entry", raw, "--entry", "a/sub/run")
            self.selected(tool, self.base / f"empty{i}", {b"a", b"alias", b"empty"},
                          "--entry", "a", "--entry", "alias", "--entry", "empty")
            self.selected(tool, self.base / f"all{i}",
                          {p for p in TREE if p.startswith(b"a/")} | {b"a", b"link"},
                          "--tree", "a/sub", "--entry", "a", "--tree", "a", "--entry", "link")
            self.selected(tool, self.base / f"nested{i}", {b"a", b"a/empty"},
                          "--tree", "a/empty")

    def test_union_matches_an_independent_path_model(self):
        rng = random.Random(603)
        extra = {b"z": ("d", None)}
        for number in range(75):
            parent = rng.choice([p for p in extra if extra[p][0] == "d"])
            path = parent + b"/" + rng.choice([b"a-", b"n", b".x"]) + str(number).encode()
            extra[path] = (("d", None) if number % 3 == 0 else
                           ("f", rng.randbytes(49)) if number % 2 else ("x", b"common"))
        populate(self.source, extra)
        self.tree.update(extra)
        self.oid = self.save()
        for trial in range(24):
            flags, wanted = [], set()
            for name in rng.sample(sorted(self.tree), 7):
                subtree = self.tree[name][0] == "d" and rng.choice([False, True])
                flags.extend(["--tree" if subtree else "--entry", name])
                if subtree:
                    wanted.update(k for k in self.tree if k.startswith(name + b"/"))
                wanted.add(name)
                while b"/" in name:
                    name = name.rsplit(b"/", 1)[0]
                    wanted.add(name)
            self.selected(READERS[trial % 2], self.base / f"trial{trial}", wanted, *flags)

    def test_partial_store_and_corrupt_selected_bytes(self):
        lost = self.store / "blobs" / sha(TREE[b"link"][1])
        lost.unlink()
        for i, tool in enumerate(READERS):
            self.assertNotEqual(self.command(tool, "verify", self.store, self.oid).returncode, 0)
            self.selected(tool, self.base / f"remaining{i}", {b"a", b"a/sub", b"a/sub/run"},
                          "--tree", "a/sub")
            self.reject(tool, "--entry", "a", "--entry", "link")
        payload = self.store / "blobs" / sha(TREE[b"a/sub/run"][1])
        payload.chmod(0o600)
        payload.write_bytes(b"corrupt")
        for tool in READERS:
            self.reject(tool, "--tree", "a")
        payload.unlink()
        payload.symlink_to(self.source / "a/sub/run")
        for tool in READERS:
            self.reject(tool, "--entry", "a/sub/run")

    def test_broken_manifest_rejected_even_outside_selection(self):
        data = (self.store / "snapshots" / self.oid).read_bytes()
        for invalid in (data + record("f", sha(b""), b"z/missing-parent"),
                        data + record("d", "-", b"a"), data + b"extra",
                        data.replace(b"yard-snapshot-v1", b"yard-snapshot-v2")):
            oid = sha(invalid)
            (self.store / "snapshots" / oid).write_bytes(invalid)
            for tool in READERS:
                self.reject(tool, "--entry", "empty", oid=oid)
        path = self.store / "snapshots" / self.oid
        path.chmod(0o600)
        path.write_bytes(roundtrip.HEADER + record("f", sha(b""), b"empty"))
        for tool in READERS:
            self.reject(tool, "--entry", "empty")

    def test_v2_keeps_link_depth_and_never_follows(self):
        (self.source / "a/sub/up").symlink_to("../../empty")
        self.tree[b"a/sub/up"] = ("l", b"../../empty")
        self.oid = self.save()
        for i, tool in enumerate(READERS):
            dest = self.base / f"up{i}"
            self.selected(tool, dest, {b"a", b"a/sub", b"a/sub/up"}, "--entry", "a/sub/up")
            self.assertFalse((dest / "a/sub/up").exists())
            self.reject(tool, "--entry", "alias/sub/run")
            self.reject(tool, "--tree", "alias")
        # A correctly hashed target can still be invalid at this depth.
        data = (self.store / "snapshots" / self.oid).read_bytes()
        target = b"../../../empty"
        (self.store / "blobs" / sha(target)).write_bytes(target)
        data = data.replace(sha(b"../../empty").encode(), sha(target).encode())
        (self.store / "snapshots" / sha(data)).write_bytes(data)
        for tool in READERS:
            self.reject(tool, "--tree", "a", oid=sha(data))

    def test_refuse_ambiguous_selector_or_occupied_destination(self):
        parent = self.base / "through"
        parent.symlink_to(self.base)
        self.dest.mkdir()
        (self.dest / "keep").write_bytes(b"preserve")
        for tool in READERS:
            self.reject(tool, "--entry", "a")
            self.reject(tool, "--entry", "a", dest=self.store / "leak")
            self.reject(tool, "--entry", "a", dest=parent / "leak")
            self.assertFalse((self.store / "leak").exists())
            self.assertEqual((self.dest / "keep").read_bytes(), b"preserve")
            for flags in ([], ["--tree"], ["--all", "a"], ["--tree", "empty"], ["--entry", ""],
                          ["--entry", "."], ["--entry", "/a"], ["--tree", "a/"],
                          ["--entry", "a/../empty"], ["--entry", "a//empty"],
                          ["--entry", "a", "--entry", "missing"], ["--tree", "a", "--entry"]):
                self.reject(tool, *flags, dest=self.base / "absent")
        empty = self.base / "void"
        empty.mkdir()
        oid = subprocess.check_output([READERS[0], "save", self.store, empty]).strip()
        for tool in READERS:
            self.reject(tool, "--entry", "file", oid=oid, dest=self.base / "absent")

    def test_only_one_publication_wins(self):
        def attempt(i):
            return self.run_extract(READERS[i % 2], "--entry", "a/sub/run")
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(attempt, range(12)))
        self.assertEqual(sum(r.returncode == 0 for r in replies), 1)
        self.assertTrue(all(r.returncode == 0 or (r.returncode > 0 and not r.stdout) for r in replies))
        names = [b"a", b"a/sub", b"a/sub/run"]
        roundtrip.RoundTrip.check_tree(self, self.dest, {p: TREE[p] for p in names})
        self.assertFalse(any(p.name.startswith(".yard-recover-") for p in self.base.iterdir()))


if __name__ == "__main__":
    unittest.main()

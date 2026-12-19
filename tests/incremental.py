"""Missing-object transfers, canonical indexes and retention without deletion."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from backup import ABSENT, RECOVER, YARD, edit, flip, record, run, sha, tree

POOL = ".yard-pool-v1"
AREAS = {"a": "records/blobs", "b": "store/blobs", "c": "checkpoints/blobs",
         "d": "decisions/blobs", "k": "checkpoints/snapshots", "s": "store/snapshots"}


def members(vault):
    """Count each real file once within its storage role."""
    return {(area, obj.name): obj.read_bytes() for area, path in AREAS.items()
            for obj in (vault / POOL / path).iterdir()}


def amounts(items):
    return {"objects": len(items), "bytes": sum(map(len, items.values()))}


def inode_map(vault):
    return {p.relative_to(vault): (p.stat().st_ino, p.stat().st_mtime_ns)
            for p in vault.rglob("*") if p.is_file()}


def catalog(generation, head, files, records):
    rows = []
    for (tag, oid), data in files.items():
        assert sha(data) == oid
        key = records[oid] + " " if tag == "a" else ""
        rows.append(f"{tag} {key}{oid} {len(data)}")
    lines = ["yard-transfer-v1", generation, head, *sorted(rows)]
    return ("\n".join(lines) + "\n").encode()


class Incremental(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = home = Path(tmp.name).resolve()
        cls.store, cls.runs = store, runs = home / "store", home / "runs"
        cls.vault = vault = home / "vault"
        source = home / "input"
        (source / "sub").mkdir(parents=True)
        (source / "sub/up").symlink_to("../file")
        (source / "file").write_bytes(b"keep")
        (source / "empty").touch()
        cls.base = base = run(YARD, "save", store, source).strip().decode()
        cls.seed = record("seed", store, runs, base)
        record("start", store, runs, "w", "job", base, "--allow", "file")
        cls.first = record("checkpoint", store, runs, "w")["checkpoint"]
        cls.before = record("backup", store, runs, vault, "--incremental")
        cls.ga = cls.before["generation"]
        cls.a = members(vault)
        cls.initial = inode_map(vault)
        # Change exactly three objects. Leave a fourth, unsaved edit behind.
        file = runs / "w/work/file"
        file.write_bytes(b"new checkpoint bytes")
        cls.second = record("checkpoint", store, runs, "w")["checkpoint"]
        file.write_bytes(b"not checkpointed")
        cls.plan = record("backup", store, runs, vault, "--dry-run", "--incremental")
        cls.after = record("backup", store, runs, vault, "--incremental")
        cls.gb = cls.after["generation"]
        cls.b = {key: value for key, value in members(vault).items()
                 if key not in cls.a or key[0] not in ("a", "k") and key != ("c", sha(b"keep"))}
        cls.all = cls.a | cls.b

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_exact_increment_and_second_copy(self):
        a, b, all_objects = self.a, self.b, self.all
        delta = {k: b[k] for k in b.keys() - a.keys()}
        self.assertEqual(sorted(k[0] for k in delta), ["a", "c", "k"])
        self.assertEqual(set(a) & set(b), {k for k in a if k[0] in "bds" or
                         k in {("c", sha(b"")), ("c", sha(b"../file"))}})
        self.assertEqual(self.base, self.first)
        for tag in ("b", "c"):
            self.assertEqual(a[tag, sha(b"keep")], b"keep")
        for gen, wanted in ((self.ga, a), (self.gb, b)):
            path = self.vault / gen
            digest, = (oid for area, oid in wanted if area == "a")
            expected = catalog(gen, self.seed["id"], wanted, {digest: "w"})
            self.assertEqual(tree(path), {"index": expected})
        self.assertEqual(self.before["copied_bytes"], amounts(a)["bytes"])
        self.assertEqual(self.plan["status"], "planned")
        self.assertEqual(self.plan["copied_bytes"], 0)
        for kind, n in amounts(delta).items():
            self.assertEqual(self.plan["missing_" + kind], n)
            self.assertEqual(self.after["copied_" + kind], n)
        self.assertEqual(members(self.vault), all_objects)
        initial = inode_map(self.vault)
        self.assertTrue(self.initial.items() <= initial.items())
        again = record("backup", self.store, self.runs, self.vault, "--incremental",
                       "--require", self.base, "--expect", self.gb)
        self.assertEqual((again["status"], again["copied_bytes"], again["copied_objects"]),
                         ("existing", 0, 0))
        self.assertEqual(again["reused_bytes"], amounts(b)["bytes"])
        self.assertEqual(initial, inode_map(self.vault))

    def test_independent_restore_without_the_previous_index(self):
        vault = self.root / "separate"
        r = record("transfer", self.vault, self.gb, vault)
        self.assertEqual(r["copied_bytes"], amounts(self.b)["bytes"])
        self.assertEqual(members(vault), self.b)
        self.assertFalse((vault / self.ga).exists())
        out = self.root / "runner"
        record("restore-runner", vault, self.gb, out)
        self.assertTrue(all(p.stat().st_nlink == 1 for d in (vault, out)
                            for p in d.rglob("*") if p.is_file()))
        run(RECOVER, "restore", vault / POOL / "store", self.base, self.root / "base")
        self.assertEqual(os.readlink(self.root / "base/sub/up"), "../file")
        shutil.rmtree(vault)
        record("resume", out / "store", out / "runs", "new", "w")
        self.assertEqual((out / "runs/new/work/file").read_bytes(), b"new checkpoint bytes")
        # Even a vault with both generations can reconstruct either one alone.
        other = self.root / "both"
        shutil.copytree(self.vault, other)
        shutil.rmtree(other / self.gb)
        record("verify-backup", other, self.ga)
        self.assertEqual(record("retention", other)["unreferenced"],
                         amounts({k: self.b[k] for k in self.b.keys() - self.a.keys()}))

    def test_retention_counts_a_union_and_never_deletes(self):
        vault = self.root / "vault"
        shutil.copytree(self.vault, vault)
        loose = b"unpublished"
        (vault / POOL / "records/blobs" / sha(loose)).write_bytes(loose)
        (vault / (".yard-backup-" + "f" * 32)).mkdir()
        before = tree(vault), inode_map(vault)
        for subset in ([], [self.ga], [self.gb], [self.gb, self.ga]):
            flags = [arg for g in subset for arg in ("--keep", g)]
            report = record("retention", vault, *flags)
            self.assertEqual((report["type"], report["stages"]), ("retention.v1", 1))
            self.assertEqual(report["unreferenced"], {"objects": 1, "bytes": len(loose)})
            self.assertEqual(report["reachable"], amounts(self.all))
            self.assertEqual(report["shared"], amounts({k: self.b[k] for k in self.b if k in self.a}))
            self.assertEqual(report["pool"], amounts(self.all | {"extra": loose}))
            keep = set(subset or [self.ga, self.gb])
            target = {self.ga: self.a, self.gb: self.b}
            wanted = {}
            for g in keep:
                wanted.update(target[g])
            self.assertEqual(report["retained"], amounts(wanted))
            self.assertEqual(report["newly_unreferenced"],
                             amounts({k: self.all[k] for k in self.all.keys() - wanted.keys()}))
            self.assertEqual(report["generations"], [
                {"generation": g, "keep": g in keep, "index_bytes": (vault / g / "index").stat().st_size,
                 **amounts(target[g])} for g in sorted(target)])
        self.assertEqual((tree(vault), inode_map(vault)), before)

    def test_corrupt_object_is_never_reused(self):
        for area in AREAS:
            with self.subTest(area=area):
                vault = self.root / area
                shutil.copytree(self.vault, vault)
                key = next(k for k in self.b if k[0] == area and self.b[k])
                flip(vault / POOL / AREAS[area] / key[1])
                before = tree(vault)
                dest = self.root / "replacement"
                for op in (("backup", self.store, self.runs, vault, "--incremental"),
                           ("transfer", self.vault, self.gb, vault, "--dry-run"),
                           ("restore-runner", vault, self.gb, dest),
                           ("retention", vault, "--keep", self.ga)):
                    run(YARD, *op, code=1)
                self.assertEqual(tree(vault), before)
                self.assertFalse(dest.exists())

    def test_canonical_index_and_scope_are_enforced(self):
        root = self.root / "bad"
        shutil.copytree(self.vault, root)
        index = root / self.gb / "index"
        raw = index.read_bytes()
        rows = raw.splitlines(keepends=True)
        extra = next(line for line in (root / self.ga / "index").read_bytes().splitlines(True)
                     if line.startswith(b"k "))
        mutants = [raw[:-1], raw + b"\n", raw.replace(b"v1", b"v2", 1),
                   raw.replace(self.gb.encode(), self.ga.encode(), 1),
                   raw.replace(b"a w ", b"a ../ ", 1), raw.replace(b"a w ", b"a z ", 1),
                   raw.replace(b" 0\n", b" 00\n", 1), raw.replace(b" 0\n", b" 1\n", 1),
                   raw.replace(b" 0\n", b" 18446744073709551616\n", 1),
                   b"".join(rows[:3] + sorted(rows[3:] + [extra])),
                   b"".join(rows[:3] + rows[3:][::-1]), raw + rows[-1]]
        # All missing objects still exist in the pool. No other generation
        # may fill a hole in this generation's index.
        for tag in AREAS:
            omitted = next(line for line in rows[3:] if line.startswith(tag.encode() + b" "))
            mutants.append(raw.replace(omitted, b""))
        for i, bad in enumerate(mutants):
            with self.subTest(i=i):
                self.assertNotEqual(raw, bad)
                edit(index, lambda _: bad)
                run(YARD, "verify-backup", root, self.gb, code=1)
                run(YARD, "transfer", root, self.gb, self.root / "dest", code=1)
                self.assertFalse((self.root / "dest").exists())
        edit(index, lambda _: raw)
        record("verify-backup", root, self.gb)

    def test_links_missing_objects_and_unexpected_layout(self):
        for kind in ("extra", "index-link", "hard-link", "gone", "blob-link", "record-dir"):
            with self.subTest(kind=kind):
                root = self.root / kind
                shutil.copytree(self.vault, root)
                index = root / self.gb / "index"
                data = root / POOL / "store/blobs" / sha(b"keep")
                if kind == "extra":
                    (index.parent / "unexpected").touch()
                elif kind == "index-link":
                    index.unlink()
                    index.symlink_to(self.vault / self.gb / "index")
                elif kind == "hard-link":
                    os.link(data, self.root / "extra-link")
                elif kind == "gone":
                    data.unlink()
                elif kind == "blob-link":
                    data.unlink()
                    data.symlink_to(self.vault / POOL / "store/blobs" / data.name)
                else:
                    (root / POOL / "records/snapshots").rmdir()
                before = tree(root)
                run(YARD, "restore-runner", root, self.gb, self.root / "out", code=1)
                run(YARD, "backup", self.store, self.runs, root, "--incremental", code=1)
                self.assertEqual(tree(root), before)
                self.assertFalse((self.root / "out").exists())

    def test_invalid_flags_and_vault_overlap(self):
        before = tree(self.vault)
        full = self.root / "classic"
        record("backup", self.store, self.runs, full)
        old = tree(full)
        for args in (("transfer", self.vault, self.ga, self.vault),
                     ("transfer", self.vault, self.ga, self.vault / "nested"),
                     ("transfer", self.vault, self.ga, self.root / "other", "--require", ABSENT),
                     ("transfer", full, self.gb, self.vault / self.ga / "nested"),
                     ("transfer", full, self.gb, self.vault / POOL / "nested"),
                     ("transfer", full, self.gb, self.root / "other", "--expect", self.gb),
                     ("retention", full), ("retention", self.vault, "--keep", ABSENT),
                     ("retention", self.vault, "--keep", self.ga, "--keep", self.ga),
                     ("retention", self.vault, "--delete", self.ga),
                     ("backup", self.store, self.runs, self.vault),
                     ("backup", self.store, self.runs, full, "--incremental"),
                     ("backup", self.store, self.runs, self.root / "other", "--dry-run"),
                     ("backup", self.store, self.runs, self.root / "other", "--incremental",
                      "--incremental")):
            with self.subTest(args=args):
                run(YARD, *args, code=1)
        self.assertEqual(tree(self.vault), before)
        self.assertEqual(tree(full), old)
        self.assertFalse((self.root / "other").exists())


if __name__ == "__main__":
    unittest.main()

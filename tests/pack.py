"""Offline incremental deliveries and an independent decoder of the wire format."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from backup import ABSENT, RECOVER, YARD, flip, record, run, sha, tree
from incremental import POOL, inode_map, members


MAGIC = b"yard-pack-v1\n"


def sealed(data):
    return data + sha(data).encode() + b"\n"


def literal(data):
    return b"f %d\n" % len(data) + data


def patch(size, data):
    return b"d %d %d\n" % (size, len(data)) + data


def expand(data, base):
    """Decode one frame without running any Yard tools."""
    line, rest = data.split(b"\n", 1)
    if line.startswith(b"f "):
        length = int(line[2:])
        return rest[:length], rest[length:]
    verb, size, length = line.split()
    assert verb == b"d"
    recipe, rest = rest[:int(length)], rest[int(length):]
    output = bytearray()
    cursor = 0
    while recipe:
        line, recipe = recipe.split(b"\n", 1)
        if line.startswith(b"= "):
            start, length = map(int, line[2:].split())
            assert cursor <= start < start + length <= len(base)
            cursor = start + length
            output.extend(base[start:cursor])
        else:
            assert line.startswith(b"+ ")
            length = int(line[2:])
            output.extend(recipe[:length])
            recipe = recipe[length:]
    assert len(output) == int(size)
    return bytes(output), rest


class Packs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        cls.home = root
        cls.sender = sender = root / "sender"
        cls.seed = seed = root / "initial"
        source, store, runs = root / "source", root / "store", root / "runs"
        (source / "nested").mkdir(parents=True)
        for i in range(320):
            (source / f"file-{i:03}").write_bytes(f"{i} item\n".encode())
        base = run(YARD, "save", store, source).strip().decode()
        initial = record("seed", store, runs, base)
        outputs = ["file-001", "file-308", "empty", "nested/up", "nested/strange\nname"]
        flags = [v for path in outputs + ["file-002"] for v in ("--allow", path)]
        record("start", store, runs, "edit", "test", base, *flags, "--check", "/bin/true")
        record("checkpoint", store, runs, "edit")
        cls.ga = record("backup", store, runs, sender, "--incremental")["generation"]
        record("transfer", sender, cls.ga, seed)
        cls.before = members(seed)
        cls.old_index = (seed / cls.ga / "index").read_bytes()
        work = runs / "edit/work"
        (work / "file-001").write_bytes(b"new\n")
        (work / "file-002").unlink()
        (work / "file-308").chmod(0o755)
        (work / "empty").touch()
        (work / "nested/up").symlink_to("../file-001")
        (work / "nested/strange\nname").write_bytes(b"\0abc\n\xff")
        cls.expected = tree(work)
        cls.checkpoint = record("checkpoint", store, runs, "edit")["checkpoint"]
        flags = [v for path in outputs for v in ("--output", path)]
        cls.candidate = record("finish", store, runs, "edit", "ready", *flags,
                               "--delete", "file-002")["candidate"]
        record("adopt", store, runs, "edit", initial["id"])
        after = record("backup", store, runs, sender, "--incremental")
        cls.gb = after["generation"]
        cls.new_index = (sender / cls.gb / "index").read_bytes()
        cls.changes = {k: v for k, v in members(sender).items() if k not in cls.before}
        cls.packet = root / "change.pack"
        cls.receipt = record("pack", sender, cls.ga, cls.gb, cls.packet)
        cls.data = cls.packet.read_bytes()
        cls.header = MAGIC + f"{cls.ga}\n{cls.gb}\n".encode()
        shutil.rmtree(store)
        shutil.rmtree(runs)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / "receiver"
        shutil.copytree(self.seed, self.vault)

    def test_exact_wire_bytes_and_independent_restore(self):
        packed = self.receipt
        self.assertEqual((packed["status"], packed["type"], packed["manifest_deltas"]),
                         ("packed", "pack.v1", 2))
        self.assertEqual(packed["pack_bytes"], len(self.data))
        self.assertLess(len(self.data), len(self.new_index) // 4)
        self.assertEqual(packed["object_bytes"], sum(map(len, self.changes.values())))
        self.assertEqual(packed["objects"], len(self.changes))
        self.assertEqual(sealed(self.data[:-65]), self.data)
        self.assertTrue(self.data.startswith(self.header))
        index, body = expand(self.data[len(self.header):-65], self.old_index)
        self.assertEqual(index, self.new_index)
        for row in index.splitlines()[3:]:
            tag, *_, oid, size = row.decode().split()
            if (tag, oid) in self.before:
                continue
            donor = next((v for (kind, _), v in self.before.items() if kind == tag and tag in "ks"), b"")
            content, body = expand(body, donor)
            self.assertEqual((content, sha(content), len(content)),
                             (self.changes[tag, oid], oid, int(size)))
        self.assertEqual(body, b"")
        frozen = inode_map(self.vault)
        received = record("unpack", self.packet, self.gb, self.vault, "--require", self.candidate)
        self.assertEqual(received, {**packed, "status": "created"})
        self.assertTrue(frozen.items() <= inode_map(self.vault).items())
        self.assertEqual(members(self.vault), self.before | self.changes)
        self.assertEqual((self.vault / self.gb / "index").read_bytes(), self.new_index)
        published = inode_map(self.vault)
        self.assertEqual(record("unpack", self.packet, self.gb, self.vault)["status"], "existing")
        self.assertEqual(inode_map(self.vault), published)
        shutil.rmtree(self.vault / self.ga)
        dest = self.root / "replacement"
        record("restore-runner", self.vault, self.gb, dest)
        record("inspect", dest / "store", dest / "runs", "--expect", self.gb)
        check = self.root / "checkpoint"
        run(RECOVER, "restore", dest / "runs/.checkpoints", self.checkpoint, check)
        self.assertEqual(tree(check), self.expected)
        self.assertTrue(os.access(check / "file-308", os.X_OK))
        self.assertEqual(record("retention", self.vault)["generations"][0]["generation"], self.gb)

    def test_reproducible_plans_and_refusals(self):
        path = self.root / "new pack"
        args = ["pack", self.sender, self.ga, self.gb, path]
        before = inode_map(self.sender)
        self.assertEqual(record(*args, "--dry-run"), {**self.receipt, "status": "planned"})
        self.assertFalse(path.exists())
        for suffix in (["--require", ABSENT], ["--dry-run", "--dry-run"], ["--unknown"]):
            run(YARD, *args, *suffix, code=1)
            self.assertFalse(path.exists())
        self.assertEqual(record(*args, "--require", self.candidate), self.receipt)
        self.assertEqual(path.read_bytes(), self.data)
        self.assertEqual(path.stat().st_mode & 0o777, 0o400)
        for dest in [path, self.sender / "pack", self.sender / self.gb / "extra"]:
            run(YARD, *args[:-1], dest, code=1)
            run(YARD, *args[:-1], dest, "--dry-run", code=1)
        self.assertEqual(inode_map(self.sender), before)
        paths = self.root / "link"
        paths.symlink_to(self.packet)
        before = inode_map(self.vault)
        for delivery in [(self.packet, self.ga, self.vault), (paths, self.gb, self.vault),
                         (self.packet, self.gb, self.vault, "--require", ABSENT),
                         (self.packet, self.gb, self.vault, "--dry-run")]:
            run(YARD, "unpack", *delivery, code=1)
        self.assertEqual(inode_map(self.vault), before)
        empty = self.root / "missing"
        run(YARD, "unpack", self.packet, self.gb, empty, code=1)
        self.assertFalse(empty.exists())

    def test_concurrent_delivery_and_corrupt_reuse(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: record("unpack", self.packet, self.gb, self.vault), range(3)))
        self.assertEqual(sorted(r["status"] for r in results), ["created", "existing", "existing"])
        obj = self.vault / POOL / "store/snapshots" / self.candidate
        flip(obj)
        broken = obj.read_bytes()
        run(YARD, "unpack", self.packet, self.gb, self.vault, code=1)
        self.assertEqual(obj.read_bytes(), broken)
        obj.unlink()
        run(YARD, "unpack", self.packet, self.gb, self.vault, code=1)
        self.assertFalse(obj.exists())
        record("verify-backup", self.vault, self.ga)

    def test_bad_frames_and_forged_index_fail_without_publication(self):
        packet = self.root / "broken"
        base = self.header
        # Recompute checksums so envelope validation cannot hide a bad
        # frame, a changed object or a noncanonical reconstructed index.
        bogus = [
            b"d 999999999999999999999999999999 1\n-",
            b"f 02\nxx", b"f 99\n", b"x 0\n", b"d 4 4\njunk",
            patch(1000, b"= 0 1001\n"), patch(1000, b"= 0 500\n= 20 500\n"),
            patch(1000, b"= 4294967296 1000\n"), patch(1000, b"= 0 0\n"),
            patch(1000, b"+ 12\nshort"), patch(1000, b"? 12\n" + b"x"*12),
            patch(1000, b"= 0 999\n"), patch(1000, b"= 00 1000\n"),
            literal(self.new_index + self.new_index.splitlines(True)[-1]),
            literal(self.new_index.replace(self.gb.encode(), self.ga.encode())),
            literal(self.new_index.replace(b"a edit ", b"a ../bad ")),
            literal(self.new_index.replace(b"b ", b"p ", 1)),
        ]
        intact = self.data[len(base):-65]
        original = inode_map(self.vault)
        errors = [b"", self.data[:-1], self.data[:-66] + self.data[-65:],
                  sealed(self.data[:-65].replace(self.ga.encode(), ABSENT.encode(), 1))]
        for raw in errors + [sealed(base + value) for value in bogus]:
            packet.write_bytes(raw)
            run(YARD, "unpack", packet, self.gb, self.vault, code=1)
        self.assertEqual(inode_map(self.vault), original)
        for payload in (intact[:-1], intact+b"extra", intact.replace(b"new\n", b"bad\n", 1)):
            self.assertNotEqual(payload, intact)
            packet.write_bytes(sealed(base+payload))
            run(YARD, "unpack", packet, self.gb, self.vault, code=1)
            self.assertFalse((self.vault / self.gb).exists())
            self.assertEqual(inode_map(self.vault), original)
        record("verify-backup", self.vault, self.ga)
        self.assertEqual(record("unpack", self.packet, self.gb, self.vault)["status"], "created")

    def test_identity_and_reverse_delivery(self):
        # The target need not be newer. No mutable runner pointer is moved.
        path = self.root / "same"
        result = record("pack", self.sender, self.ga, self.ga, path)
        self.assertEqual((result["objects"], result["object_bytes"]), (0, 0))
        self.assertEqual(record("unpack", path, self.ga, self.vault)["status"], "existing")
        reverse = self.root / "back"
        recipient = self.root / "peer"
        record("transfer", self.sender, self.gb, recipient)
        record("pack", self.sender, self.gb, self.ga, reverse)
        record("unpack", reverse, self.ga, recipient)
        self.assertEqual((recipient / self.ga / "index").read_bytes(), self.old_index)
        record("verify-backup", recipient, self.gb)
        record("verify-backup", recipient, self.ga)


if __name__ == "__main__":
    unittest.main()

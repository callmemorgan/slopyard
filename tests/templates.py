"""Opting in to exact public examples never authorizes a directory or a new value."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from roundtrip import HEADER, record, sha

ROOT = Path(__file__).resolve().parents[1]
YARD, WRITER = ROOT / "yard", ROOT / "yard-io"
SAMPLE = b"ENDPOINT=https://example.invalid/\n"
OTHER = b"unapproved test bytes"
EXAMPLE = ".env.example"


class Templates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.store, self.runs, self.tree = (self.base / x for x in ("store", "runs", "src"))
        self.tree.mkdir()
        self.target = self.tree / EXAMPLE
        self.target.write_bytes(SAMPLE)
        self.flags = ("--template", EXAMPLE, sha(SAMPLE))

    def call(self, *args, fail=False, tool=YARD):
        p = subprocess.run([tool, *args], cwd=self.base, env={"PATH": ""},
                           capture_output=True, check=False, timeout=15)
        if fail:
            self.assertNotEqual(p.returncode, 0, args)
            self.assertEqual(p.stdout, b"")
            self.assertTrue(p.stderr)
        else:
            self.assertEqual(p.returncode, 0, (args, p.stderr))
        return p.stdout.strip()

    def save(self, *args, fail=False):
        return self.call("save", self.store, self.tree, *args, fail=fail).decode()

    def test_exact_paths_and_bytes(self):
        (self.tree / "nested").mkdir()
        inner = "nested/" + EXAMPLE
        (self.tree / inner).write_bytes(OTHER)
        more = ("--template", inner, sha(OTHER))
        self.save(fail=True)
        self.save(*self.flags, fail=True)
        self.save(*more, fail=True)
        self.assertEqual(list((self.store / "blobs").iterdir()), [])
        expected = HEADER + record("f", sha(SAMPLE), b".env.example") + record("d", "-", b"nested")
        expected += record("f", sha(OTHER), inner.encode())
        oid = self.save(*more, *self.flags)
        self.assertEqual(oid, sha(expected))
        self.assertEqual(oid, self.save(*self.flags, *more))
        self.call("restore", self.store, oid, self.base / "copy", tool=ROOT / "yard-recover")
        self.assertEqual((self.base / "copy" / inner).read_bytes(), OTHER)
        self.save(fail=True)  # No persistent approval on disk.

    def test_refusals_never_install_mismatched_bytes(self):
        for opts in [self.flags * 2, ("--template", EXAMPLE, sha(SAMPLE).upper()),
                     ("--template", EXAMPLE, sha(OTHER)), ("--template", "./" + EXAMPLE, sha(SAMPLE)),
                     ("--template", EXAMPLE), ("--other", EXAMPLE, sha(SAMPLE)),
                     (*self.flags, "--template", "absent/" + EXAMPLE, sha(SAMPLE))]:
            with self.subTest(opts=opts):
                self.save(*opts, fail=True)
        self.target.chmod(0o755)
        self.save(*self.flags, fail=True)
        self.target.unlink()
        self.target.symlink_to("absent")
        self.save(*self.flags, fail=True)
        self.target.unlink()
        self.target.mkdir()
        self.save(*self.flags, fail=True)
        self.target.rmdir()
        for name in (".env", ".env.local", ".env.example.bak", "regular"):
            path = self.tree / name
            path.write_bytes(SAMPLE)
            self.save("--template", name, sha(SAMPLE), fail=True)
            path.unlink()
        self.assertEqual(list((self.store / "snapshots").iterdir()), [])
        self.assertEqual(list((self.store / "blobs").iterdir()), [])

    def test_checkpoint_inherits_only_approved_contents(self):
        (self.tree / "x").write_bytes(b"base")
        base = self.save(*self.flags)
        self.call("start", self.store, self.runs, "a", "job", base, "--fixed", "x")
        work = self.runs / "a/work"
        (work / "x").write_bytes(b"edit")
        saved = json.loads(self.call("checkpoint", self.store, self.runs, "a"))
        (work / EXAMPLE).write_bytes(OTHER)
        self.call("checkpoint", self.store, self.runs, "a", fail=True)
        self.call("finish", self.store, self.runs, "a", "partial", fail=True)
        self.assertEqual(json.loads(self.call("status", self.store, self.runs, "a")), saved)
        self.assertFalse((self.runs / ".checkpoints/blobs" / sha(OTHER)).exists())
        self.call("resume", self.store, self.runs, "b", "a")
        self.assertEqual((self.runs / "b/work" / EXAMPLE).read_bytes(), SAMPLE)
        result = json.loads(self.call("finish", self.store, self.runs, "a", "ready"))
        self.assertEqual(result["candidate"], saved["checkpoint"])
        self.assertFalse((self.store / "blobs" / sha(OTHER)).exists())

    def test_batch_pins_are_checked_before_linking(self):
        self.call("init", self.store, self.tree, tool=WRITER)
        for name, pin in [(EXAMPLE, "-"), (EXAMPLE, sha(OTHER)), ("x", sha(SAMPLE)),
                          (".env", sha(SAMPLE)), (".env.example/x", "-")]:
            self.call("put-batch", self.store, self.tree, name, pin, fail=True, tool=WRITER)
        self.assertEqual(list((self.store / "blobs").iterdir()), [])
        self.assertEqual(self.call("put-batch", self.store, self.tree, EXAMPLE,
                                   sha(SAMPLE), tool=WRITER), b"f " + sha(SAMPLE).encode())

    def test_writer_batch_boundaries_and_duplicate_blobs(self):
        flags = list(self.flags)
        rows = {b".env.example": ("f", sha(SAMPLE))}
        for i in range(253):
            name = f"x{i:03}"
            (self.tree / name).write_bytes(SAMPLE)
            rows[name.encode()] = ("f", sha(SAMPLE))
        for directory in ("y", "z"):
            (self.tree / directory).mkdir()
            path = directory + "/" + EXAMPLE
            (self.tree / path).write_bytes(OTHER)
            flags.extend(["--template", path, sha(OTHER)])
            rows[directory.encode()] = ("d", "-")
            rows[path.encode()] = ("f", sha(OTHER))
        # The last template in the first group occupies slot 255. The
        # next group must start its own pin table at zero.
        expected = HEADER + b"".join(record(*rows[path], path) for path in sorted(rows))
        for _ in range(2):
            self.assertEqual(self.save(*flags), sha(expected))
        self.assertEqual(len(list((self.store / "blobs").iterdir())), 2)
        blob = self.store / "blobs" / sha(OTHER)
        blob.chmod(0o600)
        blob.write_bytes(b"damaged")
        self.save(*flags, fail=True)
        self.assertEqual(blob.read_bytes(), b"damaged")


if __name__ == "__main__":
    unittest.main()

"""Run the shared Slop store contract and exercise local process boundaries."""

import json
import resource
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from roundtrip import BINARY, HEADER, TREE, manifest, populate, record, sha

ROOT = Path(__file__).resolve().parents[1]
YARD, WRITER, READER = (ROOT / name for name in ("yard", "yard-io", "yard-recover"))


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.store = self.base / "store"
        self.empty = self.base / "empty"
        self.source = self.base / "source"
        self.empty.mkdir()
        populate(self.source, TREE)
        self.args = ("capture", self.store, self.source, "builds", "job/1")

    def cli(self, *args, data=None, fail=False, **kwargs):
        result = subprocess.run(
            args, input=data, cwd=self.base, capture_output=True, timeout=30, check=False, **kwargs
        )
        if fail:
            self.assertGreater(result.returncode, 0, args)
            self.assertTrue(result.stderr, args)
            self.assertEqual(result.stdout, b"", args)
            return result.stderr
        self.assertEqual(result.returncode, 0, (args, result.stderr))
        return result.stdout

    def test_store_contract(self):
        contents = manifest(TREE)
        ids = sorted([sha(HEADER), sha(contents)])
        expected = ("\n".join(ids) + "\n").encode() + HEADER + contents + BINARY
        for backend in ("memory", "disk"):
            with self.subTest(backend=backend):
                output = self.cli(STAGE / backend, self.empty, self.source, sha(BINARY), self.store)
                self.assertEqual(output, expected)
                if backend == "memory":
                    self.assertFalse(self.store.exists())

    def test_parent_link_store_parity(self):
        (self.source / "a/up").symlink_to("../a-")
        tree = {**TREE, b"a/up": ("p", b"../a-")}
        contents = manifest(tree).replace(HEADER, b"yard-snapshot-v2\n", 1)
        ids = sorted([sha(HEADER), sha(contents)])
        expected = ("\n".join(ids) + "\n").encode() + HEADER + contents + BINARY
        for backend in ("memory", "disk"):
            with self.subTest(backend=backend):
                output = self.cli(STAGE / backend, self.empty, self.source, sha(BINARY), self.store)
                self.assertEqual(output, expected)

    def test_install_checks_the_private_manifest_and_dependencies(self):
        self.cli(WRITER, "init", self.store, self.source)
        dangling = HEADER + record("f", sha(BINARY), b"bin")
        for data in (b"yard-snapshot-v2\n", HEADER + b"\0", HEADER + b"d - 61", dangling):
            with self.subTest(data=data):
                self.cli(WRITER, "seal", self.store, data=data, fail=True)
        blob = self.store / "blobs" / sha(BINARY)
        blob.write_bytes(b"wrong bytes")
        self.cli(WRITER, "seal", self.store, data=dangling, fail=True)
        self.assertEqual(self.cli(YARD, "list", self.store), b"")
        blob.write_bytes(BINARY)
        self.assertEqual(
            self.cli(WRITER, "seal", self.store, data=dangling), (sha(dangling) + "\n").encode()
        )
        self.cli(READER, "verify-blob", self.store, sha(BINARY))
        self.assertIn(b"missing", self.cli(READER, "verify", self.store, sha(BINARY), fail=True))
        blob.write_bytes(b"corrupt")
        self.assertIn(b"invalid", self.cli(READER, "verify", self.store, sha(dangling), fail=True))
        blob.unlink()
        self.assertIn(b"missing", self.cli(READER, "verify", self.store, sha(dangling), fail=True))

    def test_read_back_verifies_returned_bytes(self):
        # A manifest can be larger than Slop's subprocess output limit. Use
        # directory records to avoid creating thousands of files on disk.
        self.cli(WRITER, "init", self.store, self.source)
        data = HEADER + b"".join(
            record("d", "-", b"a" * 200 + str(i).encode()) for i in range(1000, 4000)
        )
        self.assertGreater(len(data), 1024 * 1024)
        oid = sha(data)
        self.assertEqual(self.cli(WRITER, "seal", self.store, data=data), (oid + "\n").encode())
        self.assertEqual(self.cli(YARD, "manifest", self.store, oid), data)
        self.assertEqual(self.cli(YARD, "diff", self.store, oid, oid), b"")

        # Replace the manifest just after a successful verification. Even
        # when the replacement is well formed, it must not reach stdout.
        worker = self.base / "yard"
        shutil.copy2(YARD, worker)
        (self.base / "yard-io").symlink_to(WRITER)
        reader = self.base / "yard-recover"
        reader.write_text(
            '#!/bin/sh\nset -eu\n"$READER" "$@"\nmv "$2/replacement" "$2/snapshots/$3"\n'
        )
        reader.chmod(0o700)
        (self.store / "replacement").write_bytes(HEADER)
        self.cli(worker, "manifest", self.store, oid, fail=True, env={"READER": str(READER)})
        self.assertEqual((self.store / "snapshots" / oid).read_bytes(), HEADER)

    def test_concurrent_first_install(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(lambda _: self.cli(YARD, *self.args), range(8)))
        self.assertEqual(len(set(receipts)), 1)
        oid = sha(manifest(TREE))
        self.assertEqual(json.loads(receipts[0])["snapshot"]["id"], oid)
        self.assertEqual(self.cli(YARD, "list", self.store), (oid + "\n").encode())
        self.cli(READER, "verify", self.store, oid)

    def test_interrupted_capture(self):
        old = self.cli(YARD, "save", self.store, self.empty)
        expected = sha(manifest(TREE))
        # The wrapper interrupts the seal request at deterministic boundaries.
        # No fault-injection flags are built into the production tools.
        worker = self.base / "yard"
        shutil.copy2(YARD, worker)
        (self.base / "yard-recover").symlink_to(READER)
        shim = self.base / "yard-io"
        shim.write_text(
            "#!/bin/sh\nset -eu\n"
            'if [ "$1" != seal ]; then exec "$WRITER" "$@"; fi\n'
            'if [ "$STOP" = after ]; then "$WRITER" "$@" >/dev/null; fi\n'
            "kill -KILL $$\n"
        )
        shim.chmod(0o700)
        for stop in ("before", "after"):
            env = {"WRITER": str(WRITER), "STOP": stop, "PATH": ""}
            err = self.cli(worker, *self.args, fail=True, env=env)
            self.assertIn(b"interrupted", err)
            self.assertTrue((self.store / "blobs" / sha(BINARY)).is_file())
            visible = self.cli(YARD, "list", self.store).splitlines()
            self.assertIn(old.strip(), visible)
            self.assertEqual(expected.encode() in visible, stop == "after")
        self.cli(READER, "verify", self.store, expected)
        # A failed read-back after installation must also suppress the receipt.
        shim.unlink()
        shim.symlink_to(WRITER)
        (self.base / "yard-recover").unlink()
        self.cli(worker, *self.args, fail=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            retries = list(pool.map(lambda _: self.cli(YARD, *self.args), range(4)))
        self.assertEqual(len(set(retries)), 1)
        self.assertEqual(json.loads(retries[0])["snapshot"]["id"], expected)
        self.assertEqual(self.cli(YARD, "list", self.store).splitlines(), visible)

    def test_failed_restore_is_retryable(self):
        receipt = self.cli(YARD, *self.args)
        oid = json.loads(receipt)["snapshot"]["id"]
        dest = self.base / "result"
        args = (READER, "restore", self.store, oid, dest)
        # Force a short write in the private staging directory.
        self.cli(
            *args, fail=True, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1, 1))
        )
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.base.glob(".yard-recover-*")), [])
        self.cli(*args, env={"PATH": ""})
        self.assertEqual((dest / "a-").read_bytes(), BINARY)


if __name__ == "__main__":
    STAGE = Path(sys.argv.pop(1)).resolve()
    unittest.main()

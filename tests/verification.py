"""A recovery scan may reuse verified bytes only inside one storage area and one call."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from backup import ROOT, YARD, record, run, sha, tree


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store, self.runs = self.home / "store", self.home / "runs"
        self.checkpoints = self.runs / ".checkpoints"
        folder = self.home / "input"
        (folder / "dir").mkdir(parents=True)
        (folder / "dir/link").symlink_to("../value")
        (folder / "same-target").write_bytes(b"../value")
        for i in range(36):
            (folder / str(i)).write_bytes(b"duplicate")
        (folder / "value").write_bytes(b"initial")
        self.initial = run(YARD, "save", self.store, folder).decode().strip()
        record("seed", self.store, self.runs, self.initial)
        for name, path in [("change", "value"), ("other", "0")]:
            record("start", self.store, self.runs, name, "job", self.initial,
                   "--fixed", path, "--check", "/bin/true")
            work = self.runs / name / "work"
            (work / path).write_text(name)
            record("checkpoint", self.store, self.runs, name)
            record("finish", self.store, self.runs, name, "ready")
            record("clean", self.store, self.runs, name)
        self.report = record("inspect", self.store, self.runs)

    def test_distinct_content_lists_and_short_reply(self):
        # Observe the writer protocol from a disposable installation.
        for name in ("yard", "yard-recover", "yard-run"):
            shutil.copy2(ROOT / name, self.home / name)
        helper = self.home / "yard-io"
        helper.write_text("""#!/bin/sh
set -eu
if test "$1" = check-contents; then
    if test "$2" = "$STORE"; then dest="$OUT/source"; else dest="$OUT/private"; fi
    test ! -e "$dest"
    "$CAT" > "$dest"
    if test "$SHORT" = 1; then echo 0; exit 0; fi
    exec "$IO" "$@" < "$dest"
fi
exec "$IO" "$@"
""")
        helper.chmod(0o700)
        baseline = tree(self.store), tree(self.runs)
        for short in ("0", "1"):
            dest = self.home / short
            dest.mkdir()
            result = subprocess.run([self.home / "yard", "inspect", self.store, self.runs],
                                    env={"PATH": "", "CAT": shutil.which("cat"), "IO": ROOT / "yard-io",
                                         "STORE": self.store, "OUT": dest, "SHORT": short},
                                    cwd="/", capture_output=True, timeout=30)
            if short == "1":
                self.assertEqual((result.returncode, result.stdout), (1, b""), result)
                self.assertIn(b"incomplete blob verification", result.stderr)
            else:
                self.assertEqual((result.returncode, result.stderr), (0, b""), result)
                self.assertEqual(json.loads(result.stdout), self.report)
                for output, store in (("source", self.store), ("private", self.checkpoints)):
                    ids = (dest / output).read_text().splitlines()
                    self.assertEqual(len(ids), len(set(ids)))
                    self.assertEqual(set(ids), set(os.listdir(store / "blobs")))
                    self.assertEqual(ids.count(sha(b"duplicate")), 1)
        self.assertEqual((tree(self.store), tree(self.runs)), baseline)

    def test_a_new_scan_detects_changed_bytes_in_each_store(self):
        for root in (self.checkpoints, self.store):
            path = root / "blobs" / sha(b"duplicate")
            self.assertEqual(record("inspect", self.store, self.runs), self.report)
            path.chmod(0o600)
            path.write_bytes(b"different")
            run(YARD, "inspect", self.store, self.runs, code=1)
            run(YARD, "backup", self.store, self.runs, self.home / "vault", "--incremental", code=1)
            path.write_bytes(b"duplicate")
            path.chmod(0o400)
            self.assertEqual(record("inspect", self.store, self.runs), self.report)
        self.assertFalse((self.home / "vault").exists())

    def test_link_target_must_be_checked_at_every_depth(self):
        # A regular file and a valid nested link already use these
        # bytes. An additional parent traversal from the root is invalid.
        oid = sha(b"../value")
        data = f"yard-snapshot-v2\np {oid} {b'root-link'.hex()}\n".encode()
        wrong = self.store / "snapshots" / sha(data)
        wrong.write_bytes(data)
        run(YARD, "inspect", self.store, self.runs, code=1)
        run(YARD, "verify", self.store, wrong.name, code=1)
        wrong.unlink()
        self.assertEqual(record("inspect", self.store, self.runs), self.report)

    def test_no_incomplete_content_or_partial_id_list(self):
        writer = ROOT / "yard-io"
        oid = sha(b"initial").encode()
        for invalid in [b"bad\n", oid, oid + b"x\n", oid.upper() + b"\n",
                        oid + b"\nmore", oid + b"\0\n", b"../" + oid + b"\n"]:
            done = subprocess.run([writer, "check-contents", self.store], input=invalid,
                                  capture_output=True, timeout=10)
            self.assertEqual((done.returncode, done.stdout), (1, b""), done)
        run(writer, "layout", self.store, "../snapshots/" + self.initial, code=1)
        corrupted = self.store / "blobs" / sha(b"other")
        corrupted.chmod(0o600)
        corrupted.write_bytes(b"wrong")
        run(YARD, "combine", self.store, self.runs, "bad", "check", self.initial, "change", "other", code=1)
        self.assertFalse((self.runs / "bad").exists())
        run(YARD, "inspect", self.store, self.runs, code=1)
        corrupted.write_bytes(b"other")
        combined = record("combine", self.store, self.runs, "bad", "check", self.initial, "change", "other")
        self.assertEqual(combined["outputs"], ["0", "value"])


if __name__ == "__main__":
    unittest.main()

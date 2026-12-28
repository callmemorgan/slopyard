"""Read-only inspection, with identities independently computed from disk."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

YARD = Path(__file__).resolve().parents[1] / "yard"
BEFORE = b"before-7f3\n"
AFTER = b"after-7f3\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(*roots):
    return {p: sha(p.read_bytes()) if p.is_file() else None
            for root in roots for p in root.rglob("*")}


def scope(store, snapshots):
    """Count the included manifests and their distinct blobs once each."""
    ids = set()
    total = 0
    for snapshot in snapshots:
        data = (store / "snapshots" / snapshot).read_bytes()
        total += len(data)
        for line in data.splitlines()[1:]:
            kind, oid, _ = line.split()
            if kind != b"d":
                ids.add(oid.decode())
    total += sum((store / "blobs" / oid).stat().st_size for oid in ids)
    return {
        "snapshots": sorted(snapshots),
        "blobs": len(ids),
        "bytes": total,
        "loose_blobs": len(os.listdir(store / "blobs")) - len(ids),
        "unreferenced_snapshots": len(os.listdir(store / "snapshots")) - len(snapshots),
    }


class Inspect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        self.runs = self.root / "project runs"
        self.private = self.runs / ".checkpoints"
        self.log = self.runs / ".adoptions"
        self.base = self.save("input", x=BEFORE)
        self.seed = self.call("seed", self.base)

    def invoke(self, *args, code=0):
        result = subprocess.run([YARD, *args], capture_output=True, check=False,
                                timeout=15, cwd=self.root, env={"PATH": ""})
        self.assertEqual(result.returncode, code, result)
        if code == 0:
            self.assertEqual(result.stderr, b"", result)
        if code == 1:
            self.assertEqual(result.stdout, b"", result)
            self.assertTrue(result.stderr, result)
        return result

    def save(self, directory, **files):
        source = self.root / directory
        source.mkdir()
        for name, data in files.items():
            (source / name).write_bytes(data)
        return self.invoke("save", self.store, source).stdout.strip().decode()

    def call(self, op, *args):
        return json.loads(self.invoke(op, self.store, self.runs, *args).stdout)

    def inspect(self, *args, code=0):
        result = self.invoke("inspect", self.store, self.runs, *args, code=code)
        if code == 1:
            return result.stderr
        report = json.loads(result.stdout)
        self.assertEqual(result.stdout, (json.dumps(report, separators=(",", ":")) + "\n").encode())
        self.assertEqual(report["type"], "inspection.v1")
        self.assertIs(report["complete"], code == 0)
        self.assertNotIn("project", report)
        return report

    def generation(self):
        head = (self.log / "state").read_text().strip()
        lines = ["yard-generation-v1", f"decision {head}"]
        for path in sorted(self.runs.iterdir()):
            if path.name.startswith("."):
                continue
            state = path / "state"
            if state.exists():
                digest, payload = state.read_bytes().split(b"\n", 1)
                self.assertEqual(digest.decode(), sha(payload))
                lines.append(f"attempt {path.name} {sha(payload)}")
            else:
                lines.append(f"ambiguous {path.name}")
        lines += [f"snapshot {p.name}" for p in sorted((self.store / "snapshots").iterdir())]
        return sha("".join(line + "\n" for line in lines).encode("ascii"))

    def submit(self, *checks):
        flags = [arg for path in checks for arg in ("--check", path)]
        self.call("start", "a", "edit", self.base, "--fixed", "x", *flags)
        work = self.runs / "a/work"
        (work / "x").write_bytes(AFTER)
        (work / "scratch").write_text("private scratch")
        self.call("checkpoint", "a", "--note", "private note")
        return self.call("finish", "a", "ready")

    def test_inventory_without_side_effects(self):
        saved = self.root / "stored program"
        saved.write_text("#!/bin/sh\nexit 0\n")
        saved.chmod(0o700)
        a = self.submit("/bin/true", saved)
        decision = self.call("adopt", "a", self.seed["id"])
        sentinel = self.root / "executed"
        loose = self.root / "loose program"
        loose.write_text(f"#!/bin/sh\n: > '{sentinel}'\n")
        loose.chmod(0o700)
        b = self.call("start", "b", "other", decision["snapshot"], "--check", loose)
        standalone = self.save("standalone", x=AFTER, checker=saved.read_bytes())
        # One checker is missing, one reachable, and one only a loose blob.
        loose_id = sha(loose.read_bytes())
        (self.store / "blobs" / loose_id).write_bytes(loose.read_bytes())
        saved.unlink()
        before = fingerprint(self.store, self.runs)
        report = self.inspect()
        self.assertEqual(self.inspect(), report)
        self.assertEqual(fingerprint(self.store, self.runs), before)
        self.assertFalse(sentinel.exists())
        self.assertEqual(report["generation"], self.generation())
        self.assertEqual(report["decision"], decision["id"])
        self.assertEqual(report["snapshot"], a["candidate"])
        self.assertEqual(report["decisions"], 2)
        self.assertEqual(report["source"], scope(self.store, {self.base, a["candidate"], standalone}))
        self.assertEqual(report["checkpoints"], scope(self.private, {a["checkpoint"]}))
        self.assertEqual([r["attempt"] for r in report["attempts"]], ["a", "b"])
        for item, expected in zip(report["attempts"], (a, b)):
            for key in ("status", "base", "candidate", "from", "checkpoint", "resumed_from"):
                self.assertEqual(item[key], expected[key])
            self.assertEqual(item["pins"], [c["sha256"] for c in expected["checks"]])
            raw = (self.runs / item["attempt"] / "state").read_bytes()
            self.assertEqual(item["digest"], sha(raw[65:]))
        self.assertEqual(
            [(c["sha256"], c["stored"], c["referenced"]) for c in report["checkers"]],
            sorted([(a["checks"][0]["sha256"], False, False),
                    (a["checks"][1]["sha256"], True, True), (loose_id, True, False)]),
        )
        for protected in ("private note", "private scratch", "before-7f3", "after-7f3",
                          str(self.root), "/bin/true"):
            self.assertNotIn(protected, json.dumps(report))
        # A loose object claiming to be the checker must still match its name.
        (self.store / "blobs" / loose_id).write_bytes(b"different program")
        self.assertIn(loose_id.encode(), self.inspect(code=1))

    def test_scratch_and_staging_are_ignored(self):
        self.call("start", "a", "edit", self.base, "--allow", "x")
        before = self.inspect()
        job = self.runs / "a"
        (job / "work/.env").write_text("scratch")
        (job / "work/dangling").symlink_to("missing")
        os.mkfifo(job / "work/pipe")
        (job / "check").mkdir()
        (job / "check/leftover").write_text("scratch")
        (job / ".state.tmp").write_text("stale")
        staging = job / (".yard-recover-" + "a" * 32)
        staging.mkdir()
        self.assertEqual(self.inspect(), before)
        for scratch in (job / "work", job / "check", staging):
            with self.subTest(directory=scratch.name):
                scratch.chmod(0)
                try:
                    self.assertEqual(self.inspect(), before)
                finally:
                    scratch.chmod(0o700)

    def test_scratch_directories_require_a_record(self):
        self.submit("/bin/true")
        self.call("recheck", "derived", "a")
        job = self.runs / "derived"
        (job / "state").unlink()
        self.assertEqual(self.inspect(code=2)["ambiguous"], ["derived"])
        for name in ("work", "check", ".yard-recover-" + "b" * 32):
            with self.subTest(directory=name):
                (job / name).mkdir()
                try:
                    self.assertIn(b"derived", self.inspect(code=1))
                finally:
                    (job / name).rmdir()

    def test_unreferenced_bytes_and_old_checkpoints(self):
        self.call("start", "a", "edit", self.base, "--allow", "x")
        self.call("checkpoint", "a")
        (self.runs / "a/work/x").write_bytes(AFTER)
        kept = self.call("checkpoint", "a")["checkpoint"]
        before = self.inspect()
        for place in (self.store, self.private):
            (place / "blobs" / sha(b"loose")).write_bytes(b"loose")
        report = self.inspect()
        self.assertEqual(report["generation"], before["generation"])
        self.assertEqual(report["source"], scope(self.store, {self.base}))
        self.assertEqual(report["checkpoints"], scope(self.private, {kept}))
        self.assertEqual(report["checkpoints"]["unreferenced_snapshots"], 1)

    def test_ambiguous_name_and_missing_state(self):
        self.call("start", "z", "edit", self.base)
        before = self.inspect()
        self.invoke("start", self.store, self.runs, "alpha", "job", self.base,
                    "--check", self.root / "absent", code=1)
        self.assertEqual(self.inspect(), before)
        self.assertFalse((self.runs / "alpha").exists())
        # Simulate a crash between reserving the name and writing state.
        (self.runs / "alpha").mkdir()
        (self.runs / "alpha/.yard-attempt-v1").touch()
        report = self.inspect("--require", self.base, code=2)
        self.assertEqual(report["ambiguous"], ["alpha"])
        self.assertEqual([row["attempt"] for row in report["attempts"]], ["z"])
        self.assertEqual(report["generation"], self.generation())
        (self.runs / "z/state").unlink()
        self.inspect(code=1)  # A workspace still exists without any state.

    def test_requirements_do_not_move_generation(self):
        generation = self.inspect()["generation"]
        absent = "0" * 64
        report = self.inspect("--require", self.base, "--expect", generation,
                              "--require", absent, "--require", self.base, code=2)
        self.assertEqual(report["required"], [{"id": absent, "present": False},
                                              {"id": self.base, "present": True}])
        self.assertEqual(report["generation"], generation)
        self.save("another", y=b"unrelated")
        self.inspect("--expect", generation, code=1)
        self.assertEqual(self.inspect()["generation"], self.generation())

    def test_attempts_share_a_single_byte_order(self):
        for name in ("a1", "a-", "a", "Z", "4", "a."):
            self.call("start", name, "job", self.base)
        (self.runs / "a_").mkdir()
        (self.runs / "a_/.yard-attempt-v1").touch()
        report = self.inspect(code=2)
        self.assertEqual(report["generation"], self.generation())
        self.assertEqual([a["attempt"] for a in report["attempts"]],
                         ["4", "Z", "a", "a-", "a.", "a1"])

    def test_unknown_roots_and_options(self):
        empty = self.root / "empty"
        empty.mkdir()
        absent = self.root / "absent"
        for store, runs in ((self.store, empty), (self.store, absent), (absent, self.runs),
                            (self.store, self.store)):
            self.invoke("inspect", store, runs, code=1)
        self.assertFalse(absent.exists())
        self.assertEqual(list(empty.iterdir()), [])
        self.invoke("inspect", self.store, code=1)
        for args in (("extra",), ("--bogus", self.base), ("--expect", "zz"), ("--require", "zz"),
                     ("--require",), ("--expect", self.base, "--expect", self.base)):
            self.inspect(*args, code=1)

    def test_required_paths_are_not_followed(self):
        self.submit("/bin/true")
        for path in (self.store / "blobs", self.store / "snapshots", self.log,
                     self.log / "blobs", self.log / "snapshots", self.private / "blobs",
                     self.private / "snapshots", self.runs / "a/state", self.runs / "a/.yard-attempt-v1",
                     self.store / "blobs" / sha(BEFORE)):
            with self.subTest(path=path):
                old = path.rename(self.root / "moved")
                try:
                    self.inspect(code=1)
                    path.symlink_to(old)
                    self.inspect(code=1)
                finally:
                    path.unlink(missing_ok=True)
                    old.rename(path)
        self.inspect()

    def test_corrupt_bytes_never_produce_a_report(self):
        done = self.submit("/bin/true")
        for path in (self.store / "blobs" / sha(AFTER), self.store / "snapshots" / self.base,
                     self.store / "snapshots" / done["candidate"],
                     self.private / "snapshots" / done["checkpoint"], self.runs / "a/state",
                     self.log / "state", self.log / "blobs" / self.seed["id"]):
            with self.subTest(path=path):
                old = path.rename(self.root / "moved")
                try:
                    path.write_bytes(b"truncated")
                    error = self.inspect(code=1)
                    if path.parent == self.store / "blobs":
                        self.assertIn(path.name.encode(), error)
                finally:
                    old.replace(path)
        self.inspect()

    def test_derived_records_and_rechecks(self):
        a = self.submit("/bin/true")
        self.call("replay", "replay", "a", "new-job", self.base)
        self.call("undo", "undo", "replay", "undo-job", a["candidate"])
        self.call("propose", "imported", "new-job", self.base, self.base,
                  a["candidate"], "--allow", "x")
        self.call("recheck", "rechecked", "imported", "--check", "/bin/true")
        self.assertEqual(self.inspect()["generation"], self.generation())
        # These records are valid in isolation. Their parent disagrees.
        for name, field, value in (("replay", 4, b"imported"),  # an unverified parent
                                   ("rechecked", 12, b"changed answer"),
                                   ("undo", -2, b"0" * 64)):  # a different checker pin
            with self.subTest(name=name):
                path = self.runs / name / "state"
                original = path.read_bytes()
                fields = original[65:-1].split(b"\0")
                fields[field] = value
                payload = b"\0".join(fields) + b"\0"
                path.write_bytes(sha(payload).encode() + b"\n" + payload)
                self.assertEqual(self.call("status", name)["status"], "passed")
                self.assertIn(name.encode(), self.inspect(code=1))
                path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()

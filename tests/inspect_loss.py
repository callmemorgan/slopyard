"""Lose the machine, keep a stopped copy: what `yard inspect` must establish."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YARD, RECOVER = ROOT / "yard", ROOT / "yard-recover"
OFFLINE = {"PATH": ""}  # Neither Git, the Slop compiler nor Python can be found.
ADOPTIONS = 34  # A full history page neither reads nor needs the first adoption.
PARENT, ORIGIN, NOTE = 4, 9, 12  # NUL-separated fields of an attempt payload.
RELATIONS = ("status", "base", "candidate", "from", "checkpoint", "resumed_from")
PRIVATE = (b"power loss", b"private note", b"child draft")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(tool, *args):
    return subprocess.run(
        [tool, *args], env=OFFLINE, cwd="/", capture_output=True, timeout=30, check=False
    )


def text(tool, *args):
    done = run(tool, *args)
    if done.returncode or done.stderr:
        raise AssertionError((args, done.returncode, done.stdout, done.stderr))
    return done.stdout.decode()


def record(op, store, runs, *args):
    return json.loads(text(YARD, op, store, runs, *args))


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o755)
    return path


def forge(runs, name, changes):
    """Replace payload fields of an attempt and keep its checksum valid."""
    path = runs / name / "state"
    parts = path.read_bytes()[65:].split(b"\0")
    for index, value in changes.items():
        parts[index] = value.encode()
    payload = b"\0".join(parts)
    path.write_bytes(sha(payload).encode() + b"\n" + payload)


def flip(path):
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.chmod(0o600)
    path.write_bytes(data)


class InspectLoss(unittest.TestCase):
    maxDiff = None
    sound = None

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name).resolve()
        cls.site = cls.home / "site"  # Everything on the machine that is lost.
        cls.store, cls.runs = store, runs = cls.site / "store", cls.site / "runs"
        cls.checkout = cls.site / "checkout"

        # A stand-in for the pinned compiler. It is published on its own. Only
        # the bytes of slop.snapshot in the adopted tree name it.
        tool = script(cls.site / "toolchain/slop", "echo surrogate").parent
        (tool / "std").mkdir()
        (tool / "std/core.slop").write_text("// surrogate\n")
        cls.compiler = text(YARD, "save", store, tool).strip()
        cls.compiler_blob = sha((tool / "slop").read_bytes())

        # One checker travels inside every source snapshot at a stable path.
        # The other was never stored and disappears with the machine.
        ok = script(cls.checkout / "check", "[ -s slop.snapshot ] && [ -f value ]")
        no = script(cls.site / "tools/reject", "exit 1")
        cls.pins = [sha(program.read_bytes()) for program in (ok, no)]
        (cls.checkout / "slop.snapshot").write_text(cls.compiler + "\n")
        (cls.checkout / "value").write_text("v00\n")
        base = text(YARD, "save", store, cls.checkout).strip()

        cls.attempts, cls.decisions = {}, [record("seed", store, runs, base)]
        for i in range(1, ADOPTIONS + 1):
            name, head = f"a{i:02d}", cls.decisions[-1]
            record("start", store, runs, name, "drill/chain", head["snapshot"],
                   "--fixed", "value", "--check", ok)
            (runs / name / "work/value").write_text(f"v{i:02d}\n")
            cls.attempts[name] = record("finish", store, runs, name, "ready")
            cls.decisions.append(record("adopt", store, runs, name, head["id"]))
        head = cls.decisions[-1]

        record("start", store, runs, "failed", "drill/reject", head["snapshot"],
               "--fixed", "value", "--check", ok, "--check", no)
        (runs / "failed/work/value").write_text("bad\n")
        cls.attempts["failed"] = record("finish", store, runs, "failed", "ready")

        def checkpoint(name, draft):
            (runs / name / "work/notes").write_text(draft)
            return record("checkpoint", store, runs, name, "--note", "private note")

        # Parent and child each advance past the checkpoint they once shared.
        # Afterwards only the child's origin still refers to it.
        record("start", store, runs, "parent", "drill/long", head["snapshot"],
               "--allow", "value", "--allow", "notes", "--check", ok)
        cls.origin = checkpoint("parent", "first draft\n")["checkpoint"]
        record("resume", store, runs, "child", "parent")
        checkpoint("parent", "parent draft\n")
        cls.attempts["child"] = checkpoint("child", "child draft\n")
        record("finish", store, runs, "parent", "interrupted", "--note", "power loss")
        cls.attempts["parent"] = record("clean", store, runs, "parent")

        # Damage is applied to copies of this copy, never to the original.
        cls.kept = cls.home / "kept"
        for part in ("store", "runs"):
            shutil.copytree(cls.site / part, cls.kept / part, symlinks=True)

    def copy(self, source=None):
        """Writers are stopped. Take both directories to new names elsewhere."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        away, source = Path(tmp.name).resolve(), source or self.kept
        shutil.copytree(source / "store", away / "vault", symlinks=True)
        shutil.copytree(source / "runs", away / "journal", symlinks=True)
        return away / "vault", away / "journal"

    def inspect(self, store, runs, *args, code=0):
        done = run(YARD, "inspect", store, runs, *args)
        info = (args, done.returncode, done.stdout, done.stderr)
        self.assertEqual(done.returncode, code, info)
        if code == 1:
            self.assertEqual(done.stdout, b"", info)
            self.assertTrue(done.stderr, info)
            return None
        if code == 0:
            self.assertEqual(done.stderr, b"", info)
        self.assertEqual((done.stdout.count(b"\n"), done.stdout[-1:]), (1, b"\n"), info)
        report = json.loads(done.stdout)
        self.assertEqual((report["type"], report["complete"]), ("inspection.v1", code == 0), info)
        for secret in (*map(os.fsencode, (self.home, store, runs)), *PRIVATE):
            self.assertNotIn(secret, done.stdout)
        return report

    def baseline(self):
        """Inspect the original once, while it exists. Every copy starts out identical."""
        cls = type(self)
        if cls.sound is None:
            cls.sound = self.inspect(cls.store, cls.runs)
        return cls.sound

    def broken(self, damage):
        """A single change to a complete copy must end the inspection."""
        self.baseline()
        store, runs = self.copy()
        damage(store, runs)
        self.inspect(store, runs, code=1)
        return store, runs

    def test_stopped_copy_survives_loss_of_the_original(self):
        head, names = self.decisions[-1], sorted(self.attempts)
        child, failed, parent = (self.attempts[name] for name in ("child", "failed", "parent"))
        before = self.baseline()
        self.assertEqual(
            (before["decisions"], before["decision"], before["snapshot"], before["ambiguous"]),
            (ADOPTIONS + 1, head["id"], head["snapshot"], []),
        )

        # Every published snapshot counts. No decision or attempt names the
        # compiler, and the failed candidate was never chosen.
        published = {self.compiler, failed["candidate"], *(d["snapshot"] for d in self.decisions)}
        self.assertEqual(len(published), ADOPTIONS + 3)
        source, points = before["source"], before["checkpoints"]
        self.assertEqual(source["snapshots"], sorted(published))
        self.assertEqual(source["blobs"], len(os.listdir(self.store / "blobs")))
        self.assertEqual(
            (source["loose_blobs"], points["loose_blobs"], points["unreferenced_snapshots"]),
            (0, 0, 0),
        )

        self.assertEqual([seen["attempt"] for seen in before["attempts"]], names)
        for seen in before["attempts"]:
            want = self.attempts[seen["attempt"]]
            digest = (self.runs / seen["attempt"] / "state").read_bytes()[:64].decode()
            self.assertEqual(
                [seen[key] for key in RELATIONS] + [seen["digest"], seen["pins"]],
                [want[key] for key in RELATIONS] + [digest, [c["sha256"] for c in want["checks"]]],
                seen["attempt"],
            )
        status = {seen["attempt"]: seen["status"] for seen in before["attempts"]}
        self.assertEqual({status.pop(name) for name in names[:ADOPTIONS]}, {"passed"})
        self.assertEqual(status, {"child": "working", "failed": "failed", "parent": "interrupted"})

        # The shared first checkpoint is no attempt's latest checkpoint.
        current = {child["checkpoint"], parent["checkpoint"]}
        self.assertEqual((child["resumed_from"], parent["resumed_from"]), (self.origin, None))
        self.assertEqual(len(current | {self.origin}), 3)
        self.assertEqual(points["snapshots"], sorted(current | {self.origin}))
        self.assertEqual(
            [(c["sha256"], c["stored"], c["referenced"]) for c in before["checkers"]],
            sorted([(self.pins[0], True, True), (self.pins[1], False, False)]),
        )

        vault, restored = self.home / "vault", self.home / "restored"
        generation = before["generation"]
        saved = record("backup", self.store, self.runs, vault,
                       "--expect", generation, "--require", self.compiler)
        self.assertEqual(saved["generation"], generation)
        shutil.rmtree(self.site)
        receipt = record("restore-runner", vault, generation, restored, "--require", self.compiler)
        self.assertEqual(receipt["decision"], head["id"])
        store, runs = restored / "store", restored / "runs"
        wanted = sorted((self.compiler, head["snapshot"]))
        after = self.inspect(
            store, runs, *(arg for oid in wanted for arg in ("--require", oid)),
            "--expect", before["generation"],
        )
        self.assertEqual(
            [(r["id"], r["present"]) for r in after["required"]], [(oid, True) for oid in wanted]
        )
        self.assertEqual({**after, "required": []}, {**before, "required": []})

        # The test controls and trusts this fixture's checker. Neither the
        # original program path nor a compiler installation survives.
        checkout = self.home / "new checkout"
        text(RECOVER, "restore", store, after["snapshot"], checkout)
        self.assertEqual((checkout / "value").read_text(), f"v{ADOPTIONS:02d}\n")
        self.assertEqual(sha((checkout / "check").read_bytes()), self.pins[0])
        pin = (checkout / "slop.snapshot").read_text().strip()
        self.assertEqual(pin, self.compiler)
        text(RECOVER, "restore", store, pin, self.home / "toolchain")
        self.assertEqual(text(self.home / "toolchain/slop"), "surrogate\n")

        # Work continues under a new name with the original pins and grant.
        self.assertEqual(record("current", store, runs), head)
        resumed = record("resume", store, runs, "next", "child", "--rebind", checkout / "check")
        self.assertEqual(
            (resumed["from"], resumed["resumed_from"], resumed["checks"]),
            ("child", child["checkpoint"], [{**child["checks"][0], "program": str(checkout / "check")}]),
        )
        self.assertEqual((runs / "next/work/notes").read_text(), "child draft\n")
        (runs / "next/work/value").write_text("after the loss\n")
        outputs = ("--output", "value", "--output", "notes")
        done = record("finish", store, runs, "next", "ready", *outputs)
        self.assertEqual(done["status"], "passed")
        chosen = record("adopt", store, runs, "next", head["id"])
        self.assertEqual((chosen["previous"], chosen["snapshot"]), (head["id"], done["candidate"]))

        final = self.inspect(store, runs, "--require", chosen["snapshot"])
        self.assertEqual(
            (final["decisions"], final["decision"], final["snapshot"]),
            (ADOPTIONS + 2, chosen["id"], chosen["snapshot"]),
        )
        latest = next(seen for seen in final["attempts"] if seen["attempt"] == "next")
        self.assertEqual([latest[key] for key in RELATIONS], [done[key] for key in RELATIONS])
        self.assertEqual(final["checkpoints"]["snapshots"], points["snapshots"])
        self.assertNotEqual(final["generation"], before["generation"])
        self.assertEqual(record("backup", store, runs, vault)["generation"], final["generation"])
        self.assertEqual(record("verify-backup", vault, generation)["decision"], head["id"])

    def test_history_beyond_the_first_page_is_still_evidence(self):
        old = self.decisions[1]
        self.assertEqual(old["attempt"], "a01")
        cases = {
            "attempt removed": lambda s, r: shutil.rmtree(r / "a01"),
            "attempt replaced": lambda s, r: forge(r, "a01", {NOTE: "edited later"}),
            "decision removed": lambda s, r: (r / ".adoptions/blobs" / old["id"]).unlink(),
            "adopted source removed": lambda s, r: (s / "snapshots" / old["snapshot"]).unlink(),
        }
        for case, damage in cases.items():
            with self.subTest(case):
                store, runs = self.broken(damage)
                # A command that follows only the latest decision notices nothing.
                self.assertEqual(record("current", store, runs), self.decisions[-1])

    def test_every_recorded_reference_must_resolve(self):
        candidate = self.attempts["failed"]["candidate"]
        cases = {
            "origin manifest": lambda s, r: (r / ".checkpoints/snapshots" / self.origin).unlink(),
            "origin blob": lambda s, r: flip(r / ".checkpoints/blobs" / sha(b"first draft\n")),
            "parent removed": lambda s, r: shutil.rmtree(r / "parent"),
            # The cleaned parent keeps only its marker. A child still names it.
            "parent without state": lambda s, r: (r / "parent/state").unlink(),
            "unadopted candidate": lambda s, r: (s / "snapshots" / candidate).unlink(),
            "standalone blob": lambda s, r: flip(s / "blobs" / self.compiler_blob),
        }
        for case, damage in cases.items():
            with self.subTest(case):
                self.broken(damage)

    def test_resume_links_cannot_form_a_cycle(self):
        # Each forged record alone is one the runner could have written.
        cases = {
            "pair": ("parent", {PARENT: "child", ORIGIN: self.attempts["child"]["checkpoint"]}),
            "self": ("child", {PARENT: "child"}),
        }
        for case, (name, changes) in cases.items():
            with self.subTest(case):
                store, runs = self.broken(lambda s, r, n=name, fields=changes: forge(r, n, fields))
                self.assertEqual(record("status", store, runs, name)["from"], "child")

    def test_unlinked_snapshot_vanishes_quietly_unless_declared(self):
        before = self.baseline()
        store, runs = self.copy()
        (store / "snapshots" / self.compiler).unlink()
        after = self.inspect(store, runs)
        self.assertNotIn(self.compiler, after["source"]["snapshots"])
        self.assertEqual(after["source"]["loose_blobs"], 2)
        self.assertEqual(
            (after["decision"], after["attempts"]), (before["decision"], before["attempts"])
        )
        # The graph is whole. Only the caller's expectations reveal the loss.
        self.inspect(store, runs, "--expect", before["generation"], code=1)
        partial = self.inspect(store, runs, "--require", self.compiler, code=2)
        self.assertEqual(
            [(r["id"], r["present"]) for r in partial["required"]], [(self.compiler, False)]
        )


if __name__ == "__main__":
    unittest.main()

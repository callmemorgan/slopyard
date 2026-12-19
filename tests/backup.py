"""A stopped runner as a verified generation: backup, verify-backup, restore-runner."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YARD, RECOVER = ROOT / "yard", ROOT / "yard-recover"
OFFLINE = {"PATH": ""}  # Neither Git, a compiler nor Python can be found.
ABSENT = "0" * 64
BEFORE, AFTER, LOOSE = b"before-3a2\n", b"after-3a2\n", b"loose-3a2\n"
SCRATCH = ("a/work", "child/work", "child/check", "child/.state.tmp", ".adoptions/.state.tmp",
           "child/.yard-recover-" + "a" * 32)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*command, code=0):
    """Success prints only to stdout. A refusal exits with code and prints nothing there."""
    done = subprocess.run(command, env=OFFLINE, cwd="/", capture_output=True, timeout=30,
                          check=False)
    if done.returncode != code or (done.stdout if code else done.stderr):
        raise AssertionError((command, done.returncode, done.stdout, done.stderr))
    return done.stdout


def record(*command):
    out = run(YARD, *command)
    if out.count(b"\n") != 1 or not out.endswith(b"\n"):
        raise AssertionError((command, out))
    return json.loads(out)


def tree(root):
    """Every entry below root: file bytes, a link target, or None for a directory."""
    found = {}
    for base, dirs, files in os.walk(root):
        for path in (Path(base, name) for name in dirs + files):
            found[path.relative_to(root).as_posix()] = (
                os.readlink(path) if path.is_symlink()
                else path.read_bytes() if path.is_file() else None)
    return found


def manifest(home, generation, decision):
    """The physical manifest, recomputed from whatever regular files are there."""
    rows = sorted((rel.encode(), data) for rel, data in tree(home).items()
                  if isinstance(data, bytes) and rel.startswith(("store/", "runs/")))
    return "".join([f"yard-backup-v1\n{generation}\n{decision}\n"] + [
        f"{rel.hex()} {len(data)} {sha(data)}\n" for rel, data in rows]).encode()


def reachable(space, ids):
    """The named manifests of one namespace and every blob they refer to."""
    names = {f"snapshots/{oid}" for oid in ids}
    for oid in ids:
        for line in (space / "snapshots" / oid).read_bytes().splitlines()[1:]:
            kind, blob, _ = line.split()
            if kind != b"d":
                names.add("blobs/" + blob.decode())
    return names


def edit(path, change):
    data = path.read_bytes()
    path.chmod(0o600)
    path.write_bytes(change(data))


def flip(path):
    edit(path, lambda data: data[:-1] + bytes([data[-1] ^ 1]))


def swap(data):
    lines = data.splitlines(keepends=True)
    return b"".join(lines[:3] + [lines[4], lines[3]] + lines[5:])


class Backup(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name).resolve()
        cls.site = cls.home / "site"
        cls.store, cls.runs = store, runs = cls.site / "store", cls.site / "runs"
        points = runs / ".checkpoints"
        cls.site.mkdir()

        def save(name, **files):
            (cls.home / name).mkdir()
            for leaf, data in files.items():
                (cls.home / name / leaf).write_bytes(data)
            return run(YARD, "save", store, cls.home / name).decode().strip()

        def checkpoint(name, draft):
            (runs / name / "work/notes").write_text(draft)
            return record("checkpoint", store, runs, name, "--note", "private note")

        base = save("input", x=BEFORE)
        cls.standalone = save("standalone", tool=b"never referenced\n")
        cls.seed = record("seed", store, runs, base)
        # Two passed candidates. A copy of the journal chooses the other one,
        # which leaves a valid decision that the kept history never selects.
        record("start", store, runs, "a", "edit", base, "--fixed", "x", "--check", "/bin/true")
        cls.obsolete = record("checkpoint", store, runs, "a")["checkpoint"]
        (runs / "a/work/x").write_bytes(AFTER)
        record("checkpoint", store, runs, "a")
        cls.a = record("finish", store, runs, "a", "ready")
        record("start", store, runs, "b", "other", base, "--fixed", "x", "--check", "/bin/true")
        (runs / "b/work/x").write_bytes(b"other\n")
        cls.b = record("finish", store, runs, "b", "ready")
        record("clean", store, runs, "b")
        shutil.copytree(runs, cls.home / "side")
        cls.orphan = record("adopt", store, cls.home / "side", "b", cls.seed["id"])["id"]
        cls.head = record("adopt", store, runs, "a", cls.seed["id"])
        shutil.copy(cls.home / "side/.adoptions/blobs" / cls.orphan, runs / ".adoptions/blobs")
        # Parent and child both advance. Only the child's origin names the first checkpoint.
        record("start", store, runs, "parent", "long", cls.head["snapshot"],
               "--allow", "x", "--allow", "notes", "--check", "/bin/true")
        cls.origin = checkpoint("parent", "first draft\n")["checkpoint"]
        record("resume", store, runs, "child", "parent")
        checkpoint("parent", "parent draft\n")
        cls.child = checkpoint("child", "child draft\n")
        record("finish", store, runs, "parent", "interrupted")
        parent = record("clean", store, runs, "parent")
        for place in (store, points):
            (place / "blobs" / sha(LOOSE)).write_bytes(LOOSE)
        (runs / "child/check").mkdir()
        (runs / "child/check/leftover").write_text("verifier scratch")
        (runs / "child/.state.tmp").write_text("stale")
        (runs / ".adoptions/.state.tmp").write_text("stale")
        (runs / SCRATCH[-1]).mkdir()

        cls.excluded = [f"runs/{name}" for name in SCRATCH] + [
            "store/blobs/" + sha(LOOSE), "runs/.checkpoints/blobs/" + sha(LOOSE),
            f"runs/.checkpoints/snapshots/{cls.obsolete}", f"runs/.adoptions/blobs/{cls.orphan}"]
        kept = {cls.a["checkpoint"], cls.origin, parent["checkpoint"], cls.child["checkpoint"]}
        files = {f"store/{name}" for name in reachable(store, os.listdir(store / "snapshots"))}
        files |= {f"runs/.checkpoints/{name}" for name in reachable(points, kept)}
        files |= {f"runs/{name}/{leaf}" for name in ("a", "b", "parent", "child", ".adoptions")
                  for leaf in (".yard-attempt-v1", "state")}
        files |= {"runs/.yard-runs-v1", f"runs/.adoptions/blobs/{cls.seed['id']}",
                  f"runs/.adoptions/blobs/{cls.head['id']}"}
        cls.want = {"runs/.adoptions/snapshots": None}
        for name in files:
            cls.want[name] = (cls.site / name).read_bytes()
            cls.want.update({above.as_posix(): None for above in Path(name).parents[:-1]})

        cls.before = record("inspect", store, runs, "--require", cls.standalone)
        cls.g = cls.before["generation"]
        cls.vault = cls.home / "vault"  # Absent until the first backup. Read-only afterwards.
        cls.made = record("backup", store, runs, cls.vault, "--expect", cls.g,
                          "--require", cls.standalone)

    def scratch(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()

    def reply(self, out, kind, status, generation=None):
        want = (kind, status, generation or self.g, self.head["id"], self.head["snapshot"])
        self.assertEqual(
            tuple(out[key] for key in ("type", "status", "generation", "decision", "snapshot")),
            want)
        return out

    def restore(self, vault, dest, *args):
        out = self.reply(record("restore-runner", vault, self.g, dest, *args),
                         "restore.v1", "restored")
        self.assertRegex(out["instance"], r"\A[0-9a-f]{32}\Z")
        receipt = json.loads((dest / "restore.json").read_bytes())
        self.assertEqual((receipt["generation"], receipt["instance"]), (self.g, out["instance"]))
        return out

    def test_full_archive_and_runner_feed_the_same_incremental_receiver(self):
        root = self.scratch()
        one, two, fresh = root / "from full", root / "from runner", root / "fresh"
        kept = tree(self.vault)
        plan = record("transfer", self.vault, self.g, one, "--dry-run", "--require", self.standalone)
        self.assertFalse(one.exists())
        moved = record("transfer", self.vault, self.g, one, "--require", self.standalone)
        self.assertEqual(moved["copied_bytes"], plan["missing_bytes"])
        saved = record("backup", self.store, self.runs, two, "--incremental", "--expect", self.g)
        self.assertEqual(moved, saved)
        self.assertEqual(tree(one), tree(two))
        again = record("transfer", one, self.g, two)
        self.assertEqual((again["status"], again["copied_objects"]), ("existing", 0))
        self.assertEqual(again["reused_objects"], moved["copied_objects"])
        self.assertEqual(kept, tree(self.vault))
        # Force recovery to rely on the receiving side alone.
        shutil.rmtree(one)
        restored = self.restore(two, fresh, "--require", self.standalone)
        got = tree(fresh)
        self.assertEqual(json.loads(got.pop("restore.json")), restored)
        self.assertEqual(got, self.want)
        self.assertIn(f"runs/.checkpoints/snapshots/{self.origin}", got)
        self.assertFalse(any(name in got for name in self.excluded))

    def test_backup_is_exactly_the_projection(self):
        self.reply(self.made, "backup.v1", "created")
        home = self.vault / self.g
        self.assertEqual(os.listdir(self.vault), [self.g])
        source = tree(self.site)
        got = tree(home)
        for name in self.excluded:
            self.assertIn(name, source)
            self.assertNotIn(name, got)
        self.assertEqual(self.child["resumed_from"], self.origin)
        self.assertIn(f"runs/.checkpoints/snapshots/{self.origin}", got)
        self.assertIn(f"store/snapshots/{self.standalone}", got)
        self.assertEqual(got.pop("manifest"), manifest(home, self.g, self.head["id"]))
        self.assertEqual(got, self.want)
        for path in home.rglob("*"):
            mode = path.lstat()
            self.assertTrue(stat.S_ISDIR(mode.st_mode) or
                            (stat.S_ISREG(mode.st_mode) and mode.st_nlink == 1), path)

        # The pinned identity is the inspected generation, computed here from
        # the logical roots. It is not a digest of the physical manifest.
        lines = ["yard-generation-v1", f"decision {self.head['id']}"]
        for name in sorted(("a", "b", "child", "parent")):
            lines.append(f"attempt {name} {sha((self.runs / name / 'state').read_bytes()[65:])}")
        lines += [f"snapshot {oid}" for oid in sorted(os.listdir(self.store / "snapshots"))]
        self.assertEqual(self.g, sha("".join(line + "\n" for line in lines).encode()))
        self.assertNotIn(self.g, (sha((home / "manifest").read_bytes()), self.head["id"]))
        copy = record("inspect", home / "store", home / "runs", "--expect", self.g,
                      "--require", self.standalone)
        self.assertTrue(copy["complete"])
        for key in ("generation", "decision", "snapshot", "decisions", "attempts", "required"):
            self.assertEqual(copy[key], self.before[key], key)
        for space in ("source", "checkpoints"):
            self.assertEqual(copy[space]["snapshots"], self.before[space]["snapshots"])
            self.assertEqual((copy[space]["loose_blobs"], copy[space]["unreferenced_snapshots"]),
                             (0, 0))

        # The independent C reader needs nothing else to return any tree.
        out = self.scratch()
        for space in (home / "store", home / "runs/.checkpoints"):
            (out / space.name).mkdir()
            for oid in os.listdir(space / "snapshots"):
                run(RECOVER, "restore", space, oid, out / space.name / oid)
        self.assertEqual((out / "store" / self.head["snapshot"] / "x").read_bytes(), AFTER)
        self.assertEqual((out / ".checkpoints" / self.origin / "notes").read_text(),
                         "first draft\n")

    def test_repeats_are_deterministic_and_replace_nothing(self):
        home = self.vault / self.g
        stored, source, node = tree(self.vault), tree(self.site), home.stat().st_ino
        self.reply(record("backup", self.store, self.runs, self.vault), "backup.v1", "existing")
        self.reply(record("verify-backup", self.vault, self.g, "--require", self.standalone),
                   "backup.v1", "verified")
        other = self.scratch() / "vault"
        other.mkdir()
        self.reply(record("backup", self.store, self.runs, other), "backup.v1", "created")
        self.assertEqual(tree(other), stored)
        self.assertEqual((tree(self.vault), tree(self.site), home.stat().st_ino),
                         (stored, source, node))

    def test_refusals_publish_nothing(self):
        box = self.scratch()
        shutil.copytree(self.site, box / "site", symlinks=True)
        store, runs, vault = box / "site/store", box / "site/runs", box / "vault"

        def refuse(*args, code=1, to=vault):
            done = subprocess.run([YARD, "backup", store, runs, to, *args], env=OFFLINE, cwd="/",
                                  capture_output=True, timeout=30, check=False)
            self.assertTrue(done.returncode == code if code else done.returncode, done)
            self.assertEqual(done.stdout, b"", done)
            self.assertFalse(vault.exists() and [n for n in os.listdir(vault) if n[0] != "."])

        refuse("--require", ABSENT)
        refuse("--expect", ABSENT)
        refuse(to=box / "absent/vault")
        (box / "real").mkdir()
        (box / "link").symlink_to(box / "real")
        refuse(to=box / "link")
        (box / "file").write_text("occupied")
        refuse(to=box / "file")
        self.assertEqual(sorted(os.listdir(box)), ["file", "link", "real", "site"])
        # A marker without a record is ambiguous. Only its exit status is left open here.
        (runs / "m").mkdir(mode=0o700)
        (runs / "m/.yard-attempt-v1").touch(mode=0o600)
        refuse(code=None)
        shutil.rmtree(runs / "m")
        blob = store / "blobs" / sha(AFTER)
        flip(blob)
        refuse()
        flip(blob)
        # One more publication makes the caller's pin stale.
        (box / "more").mkdir()
        (box / "more/y").write_text("later\n")
        more = run(YARD, "save", store, box / "more").decode().strip()
        refuse("--expect", self.g)
        g = record("inspect", store, runs)["generation"]
        self.assertNotEqual(g, self.g)
        self.reply(record("backup", store, runs, vault, "--expect", g, "--require", more),
                   "backup.v1", "created", g)
        self.reply(record("verify-backup", vault, g, "--require", more),
                   "backup.v1", "verified", g)
        stored = tree(vault)
        run(YARD, "verify-backup", vault, self.g, code=1)
        run(YARD, "verify-backup", vault, g, "--require", ABSENT, code=1)
        run(YARD, "restore-runner", vault, g, box / "out", "--require", ABSENT, code=1)
        run(YARD, "restore-runner", vault, self.g, box / "out", code=1)
        # A restore destination is never reused, whatever currently holds the name.
        (box / "dangling").symlink_to(box / "nowhere")
        for name in ("real", "file", "dangling", "link"):
            run(YARD, "restore-runner", vault, g, box / name, code=1)
        self.assertEqual(sorted(os.listdir(box)),
                         ["dangling", "file", "link", "more", "real", "site", "vault"])
        self.assertEqual((os.listdir(box / "real"), tree(vault)), ([], stored))

    def test_damaged_generations_are_refused(self):
        g, head, seed, away = self.g, self.head["id"], self.seed["id"], self.scratch()
        blob, shared = "store/blobs/" + sha(AFTER), "runs/.checkpoints/blobs/" + sha(AFTER)

        def fake(home, source):
            shutil.copy(self.site / source, home / source)

        def aside(home, name):
            return (home / name).rename(away / "moved")

        whole = {  # The manifest alone is wrong.
            "version": lambda h: edit(h, lambda d: d.replace(b"backup-v1", b"backup-v2")),
            "generation": lambda h: edit(h, lambda d: d.replace(g.encode(), ABSENT.encode(), 1)),
            "decision": lambda h: edit(h, lambda d: d.replace(head.encode(), seed.encode(), 1)),
            "order": lambda h: edit(h, swap),
            "row dropped": lambda h: edit(h, lambda d: d[:d.rindex(b"\n", 0, -1) + 1]),
            "unterminated": lambda h: edit(h, lambda d: d[:-1]),
            "empty": lambda h: edit(h, lambda d: b""),
            "absent": lambda h: h.unlink(),
            "directory": lambda h: (h.unlink(), h.mkdir()),
        }
        parts = {  # These stay wrong under a manifest recomputed to agree with them.
            "runner version": lambda h: (h / "runs/.yard-runs-v1").rename(h / "runs/.yard-runs-v2"),
            "attempt marker": lambda h: (h / "runs/a/.yard-attempt-v1").unlink(),
            "blob": lambda h: flip(h / blob),
            "source manifest": lambda h: flip(h / "store/snapshots" / self.standalone),
            "record": lambda h: flip(h / "runs/child/state"),
            "decision": lambda h: flip(h / "runs/.adoptions/blobs" / head),
            "older head": lambda h: edit(h / "runs/.adoptions/state",
                                         lambda d: seed.encode() + d[64:]),
            "history": lambda h: (h / "runs/.adoptions/blobs" / seed).unlink(),
            "origin": lambda h: (h / "runs/.checkpoints/snapshots" / self.origin).unlink(),
            "standalone": lambda h: (h / "store/snapshots" / self.standalone).unlink(),
            "attempt": lambda h: shutil.rmtree(h / "runs/b"),
            "empty directory": lambda h: (h / "runs/.adoptions/snapshots").rmdir(),
            "loose blob": lambda h: fake(h, self.excluded[-4]),
            "loose checkpoint blob": lambda h: fake(h, self.excluded[-3]),
            "obsolete checkpoint": lambda h: fake(h, self.excluded[-2]),
            "orphan decision": lambda h: fake(h, self.excluded[-1]),
            "temporary file": lambda h: (h / "runs/child/.state.tmp").write_text("stale"),
            "work directory": lambda h: (h / "runs/child/work").mkdir(),
            "extra file": lambda h: (h / "notes").write_text("extra"),
            "extra root": lambda h: (h / "store/extra").write_text("extra"),
            "stray directory": lambda h: (h / "stray").mkdir(),
            "nested directory": lambda h: (h / "store/blobs/stray").mkdir(),
            "file link": lambda h: (h / blob).symlink_to(aside(h, blob)),
            "directory link": lambda h: (h / "store/snapshots").symlink_to(
                aside(h, "store/snapshots")),
            "dangling link": lambda h: (h / "runs/.adoptions/snapshots/gone").symlink_to("gone"),
            "outside hard link": lambda h: os.link(h / blob, away / "second"),
            "inside hard link": lambda h: ((h / shared).unlink(), os.link(h / blob, h / shared)),
            "renamed": lambda h: h.rename(h.parent / ABSENT),
        }
        # Both readers share one check. Each case meets both, and three meet a retried backup.
        cases = [("manifest " + name, lambda h, f=damage: f(h / "manifest"), None)
                 for name, damage in whole.items()]
        cases += [(name, damage, forged) for name, damage in parts.items()
                  for forged in (False, True)]
        for name, damage, forged in cases:
            with self.subTest(name, forged=forged):
                for leftover in away.iterdir():
                    shutil.rmtree(leftover) if leftover.is_dir() else leftover.unlink()
                vault, dest = away / "vault", away / "dest"
                shutil.copytree(self.vault, vault, symlinks=True)
                damage(vault / g)
                claim = ABSENT if name == "renamed" else g
                if forged:
                    path = vault / claim / "manifest"
                    path.chmod(0o600)
                    path.write_bytes(manifest(vault / claim, claim, head))
                kept = tree(vault)
                if forged is not False:
                    run(YARD, "verify-backup", vault, claim, code=1)
                if not forged:
                    run(YARD, "restore-runner", vault, claim, dest, code=1)
                if name in ("manifest order", "blob", "extra file") and not forged:
                    run(YARD, "backup", self.store, self.runs, vault, code=1)  # Never repaired.
                self.assertEqual((tree(vault), dest.exists()), (kept, False))

    def test_restores_are_independent_of_everything_else(self):
        box = self.scratch()
        shutil.copytree(self.site, box / "site", symlinks=True)
        vault, one, two = box / "vault", box / "one", box / "two"
        self.reply(record("backup", box / "site/store", box / "site/runs", vault),
                   "backup.v1", "created")
        stored = tree(vault)
        self.assertEqual(stored, tree(self.vault))
        first = self.restore(vault, one, "--require", self.standalone)
        second = self.restore(vault, two)
        self.assertNotEqual(first["instance"], second["instance"])
        self.assertEqual(tree(vault), stored)
        shutil.rmtree(box / "site")
        shutil.rmtree(vault)

        # Durable bytes arrive unchanged. A working record stays working with no workspace.
        receipt = (two / "restore.json").read_bytes()
        for dest in (one, two):
            got = tree(dest)
            got.pop("restore.json")
            self.assertEqual(got, self.want)
            seen = record("inspect", dest / "store", dest / "runs", "--expect", self.g)
            self.assertEqual(seen["decision"], self.head["id"])
        status = record("status", one / "store", one / "runs", "child")["status"]
        self.assertEqual(status, "working")
        self.assertEqual(sorted(os.listdir(one / "runs/child")), [".yard-attempt-v1", "state"])

        out = box / "out"
        out.mkdir()
        run(RECOVER, "restore", one / "store", self.head["snapshot"], out / "adopted")
        run(RECOVER, "restore", one / "runs/.checkpoints", self.origin, out / "origin")
        self.assertEqual((out / "adopted/x").read_bytes(), AFTER)
        self.assertEqual((out / "origin/notes").read_text(), "first draft\n")

        # The frozen work continues under a new attempt, in one restore only.
        store, runs = one / "store", one / "runs"
        self.assertEqual(record("current", store, runs), self.head)
        resumed = record("resume", store, runs, "next", "child")
        self.assertEqual((resumed["from"], resumed["resumed_from"]),
                         ("child", self.child["checkpoint"]))
        self.assertEqual((runs / "next/work/notes").read_text(), "child draft\n")
        done = record("finish", store, runs, "next", "ready", "--output", "notes")
        self.assertEqual(done["status"], "passed")
        chosen = record("adopt", store, runs, "next", self.head["id"])
        self.assertEqual(chosen["previous"], self.head["id"])
        self.assertNotEqual(record("inspect", store, runs)["generation"], self.g)
        self.assertEqual(self.want["runs/child/state"], (runs / "child/state").read_bytes())
        got = tree(two)
        self.assertEqual(got.pop("restore.json"), receipt)
        self.assertEqual(got, self.want)
        record("inspect", two / "store", two / "runs", "--expect", self.g)


if __name__ == "__main__":
    unittest.main()

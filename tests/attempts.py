"""Black-box acceptance tests for Yard 2 runner attempts, checkpoints and checks."""

import json
import os
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from roundtrip import manifest, populate, sha

ROOT = Path(__file__).resolve().parents[1]
YARD, RECOVER = ROOT / "yard", ROOT / "yard-recover"
FIELDS = ("job", "attempt", "base", "kind", "status", "candidate", "checkpoint")
HEX = frozenset("0123456789abcdef")
TREE = {b"drop": ("f", b"drop\n"), b"keep": ("f", b"keep\n"), b"main": ("f", b"v1\n")}
WORKER = (
    "import sys; from pathlib import Path; w = Path(sys.argv[1])\n"
    "(w/'main').write_bytes(b'step1\\n'); print('1', flush=True)\n"
    "assert sys.stdin.readline().strip() == 'go'\n"
    "(w/'main').write_bytes(b'step2\\n'); (w/'extra').write_bytes(b'e2\\n')\n"
    "(w/'keep').write_bytes(b'dirty\\n'); (w/'wip.tmp').write_bytes(b'wip\\n')\n"
    "print('2', flush=True); assert sys.stdin.readline().strip() == 'go'\n"
    "(w/'main').write_bytes(b'corrupt\\n'); (w/'crash.tmp').write_bytes(b'lost\\n')\n"
    "print('3', flush=True); sys.stdin.readline()\n"
)


def is_oid(value):
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX


def tree_bytes(root):
    return {
        str((Path(p) / n).relative_to(root)): None if (Path(p) / n).is_dir() else (Path(p) / n).read_bytes()
        for p, ds, fs in os.walk(root)
        for n in ds + fs
    }


def wait_line(stream, timeout=15):
    if not select.select([stream], [], [], timeout)[0]:
        raise TimeoutError(f"worker produced no output within {timeout}s")
    return stream.readline().strip()


class Attempts(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.store, self.runs = self.work / "store", self.work / "runs"
        self.checks, self.caller = self.work / "checks", self.work / "caller"
        self.checks.mkdir()
        self.caller.mkdir()
        self._n = 0
        self.base = self.save(TREE)

    def cli(self, *args, fail=False, cwd=None, env=None):
        res = subprocess.run(
            [str(a) for a in args],
            cwd=cwd or self.work, env=env, capture_output=True, timeout=30, check=False,
        )
        info = (args, res.returncode, res.stdout, res.stderr)
        if fail:
            self.assertGreater(res.returncode, 0, info)
            self.assertEqual(res.stdout, b"", info)
            self.assertTrue(res.stderr, info)
            return res.stderr
        self.assertEqual((res.returncode, res.stderr), (0, b""), info)
        return res.stdout

    def op(self, cmd, *args, fail=False, store=None, cwd=None, env=None):
        out = self.cli(YARD, cmd, store or self.store, self.runs, *args, fail=fail, cwd=cwd, env=env)
        if fail:
            return out
        obj = json.loads(out.decode("utf-8"))
        self.assertIsInstance(obj, dict, obj)
        for field in FIELDS:
            self.assertIn(field, obj, obj)
        self.assertTrue(is_oid(obj["base"]), obj)
        self.assertTrue(obj["candidate"] is None or is_oid(obj["candidate"]), obj)
        self.assertTrue(obj["checkpoint"] is None or is_oid(obj["checkpoint"]), obj)
        return obj

    def save(self, tree):
        self._n += 1
        src = self.work / f"seed-{self._n}"
        populate(src, tree)
        oid = self.cli(YARD, "save", self.store, src).strip().decode("ascii")
        self.assertEqual(oid, sha(manifest(tree)))
        return oid

    def verify(self, oid, tree=None, *, store=None):
        target, want = store or self.store, (oid + "\n").encode("ascii")
        self.assertEqual(self.cli(RECOVER, "verify", target, oid), want)
        if tree is not None:
            self.assertEqual(oid, sha(manifest(tree)))
            self._n += 1
            dest = self.work / f"out-{self._n}"
            self.assertEqual(self.cli(RECOVER, "restore", target, oid, dest), want)
            self.assertEqual(tree_bytes(dest), {k.decode(): v for k, (_, v) in tree.items()})

    def checker(self, name, body):
        path = self.checks / name
        path.write_text(f"#!/bin/sh\nset -eu\n{body.rstrip()}\n", encoding="utf-8")
        path.chmod(0o755)
        return path.resolve()

    def parallel(self, count, fn):
        bar = threading.Barrier(count)
        with ThreadPoolExecutor(max_workers=count) as pool:
            return list(pool.map(lambda i: (bar.wait(timeout=15), fn(i))[1], range(count)))

    def assert_rec(self, rec, job, attempt, kind, status, candidate=None, checkpoint=None):
        want = {
            "job": job, "attempt": attempt, "base": self.base, "kind": kind,
            "status": status, "candidate": candidate, "checkpoint": checkpoint,
        }
        self.assertEqual({k: rec[k] for k in want}, want)

    def test_eight_simultaneous_starts_and_private_changes(self):
        self.assertFalse(self.runs.exists())
        checks = [
            self.checker(
                f"c{i}",
                f'[ "$#" -eq 0 ] && IFS= read -r m < main && [ "$m" = "w{i}" ]\n'
                f'IFS= read -r o < out-{i} && [ "$o" = "p{i}" ] && IFS= read -r k < keep && [ "$k" = "keep" ]\n'
                f"[ ! -e scratch ]",
            )
            for i in range(8)
        ]

        started = self.parallel(
            8,
            lambda i: self.op(
                "start", f"w-{i}", f"batch/w-{i}", self.base,
                "--allow", "main", "--allow", f"out-{i}", "--check", checks[i],
            ),
        )
        for i, rec in enumerate(started):
            self.assert_rec(rec, f"batch/w-{i}", f"w-{i}", "working", "working")
            w = self.runs / f"w-{i}" / "work"
            self.assertEqual(tree_bytes(w), {"drop": b"drop\n", "keep": b"keep\n", "main": b"v1\n"})
            (w / "main").write_bytes(f"w{i}\n".encode())
            (w / f"out-{i}").write_bytes(f"p{i}\n".encode())
            (w / "keep").write_bytes(f"dirty-{i}\n".encode())
            (w / "scratch").write_bytes(b"tmp\n")
        for i in range(8):
            w = self.runs / f"w-{i}" / "work"
            self.assertEqual((w / "main").read_bytes(), f"w{i}\n".encode())
            self.assertFalse((w / f"out-{(i + 1) % 8}").exists())

        finished = self.parallel(
            8, lambda i: self.op("finish", f"w-{i}", "ready", "--output", "main", "--output", f"out-{i}")
        )
        cands = set()
        for i, rec in enumerate(finished):
            want = {**TREE, b"main": ("f", f"w{i}\n".encode()), f"out-{i}".encode(): ("f", f"p{i}\n".encode())}
            self.assert_rec(rec, f"batch/w-{i}", f"w-{i}", "ready", "passed", sha(manifest(want)))
            cands.add(rec["candidate"])
            self.verify(rec["candidate"], want)
            self.assertEqual(self.op("status", f"w-{i}"), rec)
        self.assertEqual(len(cands), 8)
        self.verify(self.base, TREE)

    def test_checkpoint_worker_death_and_recovery(self):
        cp_store = self.runs / ".checkpoints"
        chk = self.checker(
            "rec",
            '[ "$#" -eq 0 ] && IFS= read -r m < main && [ "$m" = "step3" ]\n'
            'IFS= read -r e < extra && [ "$e" = "e2" ] && IFS= read -r k < keep && [ "$k" = "keep" ]\n'
            "[ ! -e drop ] && [ ! -e wip.tmp ] && [ ! -e crash.tmp ]",
        )
        self.op(
            "start", "a1", "pipe/build-1", self.base,
            "--allow", "main", "--allow", "extra", "--allow", "drop", "--check", chk,
        )
        w1 = self.runs / "a1" / "work"
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", WORKER, str(w1)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def reap():
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()

        self.addCleanup(reap)

        self.assertEqual(wait_line(proc.stdout), "1")
        cp1 = self.op("checkpoint", "a1")["checkpoint"]
        self.verify(cp1, store=cp_store)
        self.assertEqual(self.cli(YARD, "list", self.store).decode().splitlines(), [self.base])

        proc.stdin.write("go\n")
        proc.stdin.flush()
        self.assertEqual(wait_line(proc.stdout), "2")
        cp2 = self.op("checkpoint", "a1")["checkpoint"]
        self.assertNotEqual(cp2, cp1)
        self.verify(cp2, store=cp_store)

        proc.stdin.write("go\n")
        proc.stdin.flush()
        self.assertEqual(wait_line(proc.stdout), "3")
        proc.kill()
        self.assertEqual(proc.wait(timeout=10), -signal.SIGKILL)

        dead = self.op("finish", "a1", "interrupted", "--note", "killed")
        self.assert_rec(dead, "pipe/build-1", "a1", "interrupted", "interrupted", checkpoint=cp2)
        before_a1 = tree_bytes(self.runs / "a1")

        # Resume in a2 at latest checkpoint without altering a1.
        a2 = self.op("resume", "a2", "a1")
        self.assertIn(a2["checkpoint"], (None, cp2))
        self.assert_rec(a2, "pipe/build-1", "a2", "working", "working", checkpoint=a2["checkpoint"])
        self.assertEqual(tree_bytes(self.runs / "a1"), before_a1)
        self.assertEqual(self.op("status", "a1"), dead)

        w2 = self.runs / "a2" / "work"
        self.assertEqual(((w2 / "main").read_bytes(), (w2 / "extra").read_bytes()), (b"step2\n", b"e2\n"))
        self.assertFalse((w2 / "crash.tmp").exists())
        self.op("finish", "a2", "ready", "--output", "keep", fail=True)
        (w2 / "main").write_bytes(b"step3\n")
        (w2 / "drop").unlink()
        want = {b"extra": ("f", b"e2\n"), b"keep": ("f", b"keep\n"), b"main": ("f", b"step3\n")}
        done = self.op("finish", "a2", "ready", "--output", "main", "--output", "extra", "--delete", "drop")
        self.assert_rec(done, "pipe/build-1", "a2", "ready", "passed", sha(manifest(want)), a2["checkpoint"])
        self.verify(done["candidate"], want)
        self.assertEqual(tree_bytes(self.runs / "a1"), before_a1)

        # Resume still works after cleaning a1, and retained verifier rejects incomplete output.
        self.assertEqual(self.op("clean", "a1"), dead)
        self.assertFalse(w1.exists())
        a3 = self.op("resume", "a3", "a1")
        want_a3 = {**TREE, b"main": ("f", b"step2\n")}
        self.assert_rec(
            self.op("finish", "a3", "ready", "--output", "main"),
            "pipe/build-1", "a3", "ready", "failed", sha(manifest(want_a3)), a3["checkpoint"],
        )

    def test_non_ready_outcomes(self):
        sentinel = self.work / "ran"
        never = self.checker("never", f": > {shlex.quote(str(sentinel))}\nexit 1")
        for att, job, kind, note, do_cp in (
            ("r1", "j/rep", "report", "root cause", False),
            ("r2", "j/rep", "report", None, False),
            ("i1", "j/inf", "infeasible", "missing dep", False),
            ("p1", "j/part", "partial", "phase 1", True),
            ("x1", "j/int", "interrupted", "timeout", True),
        ):
            self.op("start", att, job, self.base, "--allow", "main", "--check", never)
            cp = None
            if do_cp:
                (self.runs / att / "work" / "main").write_bytes(f"wip-{att}\n".encode())
                cp = self.op("checkpoint", att)["checkpoint"]
            rec = self.op("finish", att, kind, *(("--note", note) if note is not None else ()))
            self.assert_rec(rec, job, att, kind, kind, checkpoint=cp)
            self.assertEqual(self.op("status", att), rec)
        self.assertFalse(sentinel.exists())
        self.assertEqual(self.cli(YARD, "list", self.store).decode().splitlines(), [self.base])
        self.op("resume", "p2", "p1")
        self.assertEqual((self.runs / "p2" / "work" / "main").read_bytes(), b"wip-p1\n")

    def test_terminal_cleanup_and_fresh_status_lookup(self):
        ok, bad = self.checker("ok", "exit 0"), self.checker("bad", "exit 1")
        self.op("start", "open", "ops/open", self.base, "--allow", "main")
        (self.runs / "open" / "work" / "main").write_bytes(b"live\n")
        self.op("clean", "open", fail=True)

        recs = {}
        for att, chk, data, want_st in (
            ("ok", ("--check", ok), b"p\n", "passed"),
            ("bad", ("--check", bad), b"f\n", "failed"),
            ("unv", (), b"u\n", "unverified"),
        ):
            self.op("start", att, f"ops/{att}", self.base, "--allow", "main", *chk)
            (self.runs / att / "work" / "main").write_bytes(data)
            recs[att] = self.op("finish", att, "ready", "--output", "main")
            self.assertEqual(recs[att]["status"], want_st)
        self.op("start", "rep", "ops/rep", self.base)
        recs["rep"] = self.op("finish", "rep", "report", "--note", "done")
        self.op("start", "int", "ops/int", self.base, "--allow", "main")
        self.op("checkpoint", "int")
        recs["int"] = self.op("finish", "int", "interrupted")

        fresh = {"PATH": os.environ.get("PATH", "")}
        for att, want in recs.items():
            self.assertEqual(self.op("clean", att), want)
            self.assertFalse((self.runs / att / "work").exists())
            self.assertEqual(self.op("status", att, cwd=self.caller, env=fresh), want)
            self.op("checkpoint", att, fail=True, cwd=self.caller, env=fresh)
        self.assertEqual((self.runs / "open" / "work" / "main").read_bytes(), b"live\n")
        for att, data in (("ok", b"p\n"), ("bad", b"f\n"), ("unv", b"u\n")):
            self.verify(recs[att]["candidate"], {**TREE, b"main": ("f", data)})
        self.verify(recs["int"]["checkpoint"], store=self.runs / ".checkpoints")

    def test_replay_and_incompatible_retries(self):
        other = self.save({**TREE, b"main": ("f", b"other\n")})
        hits = self.work / "hits"
        count = self.checker("count", f"printf x >> {shlex.quote(str(hits))}")

        for bad in ("", ".a", "-a", "_a", "a/b", "../x", "a b", "café"):
            self.op("start", bad, "j/1", self.base, fail=True)
        self.op("start", "0_a-b.c", "team/proj/1", self.base, "--allow", "main", "--allow", "drop", "--check", count)
        self.op("start", "0_a-b.c", "team/proj/1", self.base, fail=True)
        self.op("start", "0_a-b.c", "other/job", other, fail=True)

        res = self.parallel(
            4,
            lambda i: subprocess.run(
                [str(YARD), "start", str(self.store), str(self.runs), "race", f"r/{i}", self.base],
                cwd=self.work, capture_output=True, timeout=30, check=False,
            ),
        )
        self.assertEqual(sum(r.returncode == 0 for r in res), 1)
        for loss in (r for r in res if r.returncode != 0):
            self.assertGreater(loss.returncode, 0)
            self.assertEqual(loss.stdout, b"")

        self.op("resume", "n1", "missing", fail=True)
        self.op("resume", "n2", "race", fail=True)
        self.op("checkpoint", "race")
        self.op("resume", "0_a-b.c", "race", fail=True)
        self.op("resume", "race", "race", fail=True)
        self.op("start", "bad-base", "j/1", "0" * 64, fail=True)
        self.op("start", "bad-st", "j/1", self.base, store=self.work / "absent", fail=True)
        self.op("finish", "0_a-b.c", "bogus", fail=True)
        self.op("finish", "0_a-b.c", "report", "--output", "main", fail=True)

        # Identical finish replays the first recorded result without re-reading work or rerunning checks.
        (self.runs / "0_a-b.c" / "work" / "main").write_bytes(b"first\n")
        done = self.op("finish", "0_a-b.c", "ready", "--output", "main")
        snaps = self.cli(YARD, "list", self.store).decode().splitlines()
        (self.runs / "0_a-b.c" / "work" / "main").write_bytes(b"post-finish\n")
        self.assertEqual(self.op("finish", "0_a-b.c", "ready", "--output", "main"), done)
        self.assertEqual((hits.read_bytes(), self.cli(YARD, "list", self.store).decode().splitlines()), (b"x", snaps))

        for bad_fin in (("ready", "--delete", "drop"), ("ready",), ("report", "--note", "x")):
            self.op("finish", "0_a-b.c", *bad_fin, fail=True)
        self.op("checkpoint", "0_a-b.c", fail=True)
        self.op("clean", "0_a-b.c")
        self.assertEqual(self.op("finish", "0_a-b.c", "ready", "--output", "main"), done)
        self.assertEqual(hits.read_bytes(), b"x")
        self.verify(done["candidate"], {**TREE, b"main": ("f", b"first\n")})
        self.op("start", "0_a-b.c", "team/proj/1", self.base, fail=True)

        self.op("start", "rep", "j/rep", self.base, "--allow", "main")
        rep = self.op("finish", "rep", "report", "--note", "n1")
        self.assertEqual(self.op("finish", "rep", "report", "--note", "n1"), rep)
        for bad_fin in (
            ("report", "--note", "n2"), ("report",), ("partial", "--note", "n1"), ("ready", "--output", "main")
        ):
            self.op("finish", "rep", *bad_fin, fail=True)
        self.assertEqual(self.op("status", "rep"), rep)

    def test_stale_scratch_and_failing_check_on_clean_candidate(self):
        work = self.runs / "clean" / "work"
        clean_chk = self.checker(
            "clean_chk",
            f'[ "$#" -eq 0 ] && [ "$(pwd -P)" != {shlex.quote(str(work))} ]\n'
            f'IFS= read -r m < main && [ "$m" = "v2" ] && IFS= read -r n < new && [ "$n" = "add" ]\n'
            f'IFS= read -r k < keep && [ "$k" = "keep" ] && [ ! -e drop ] && [ ! -e scratch.tmp ] && [ ! -e build ]',
        )
        self.op(
            "start", "clean", "v/clean", self.base,
            "--allow", "main", "--allow", "new", "--allow", "drop", "--check", clean_chk,
        )
        (work / "main").write_bytes(b"v2\n")
        (work / "new").write_bytes(b"add\n")
        (work / "drop").unlink()
        (work / "keep").unlink()
        (work / "scratch.tmp").write_bytes(b"stale\n")
        (work / "build").mkdir()
        (work / "build" / "junk.o").write_bytes(b"\x00\x01")

        self.op("finish", "clean", "ready", "--output", "scratch.tmp", fail=True)
        self.op("finish", "clean", "ready", "--delete", "keep", fail=True)
        self.assertEqual(self.op("status", "clean")["kind"], "working")

        want = {b"keep": ("f", b"keep\n"), b"main": ("f", b"v2\n"), b"new": ("f", b"add\n")}
        ok = self.op("finish", "clean", "ready", "--output", "main", "--output", "new", "--delete", "drop")
        self.assert_rec(ok, "v/clean", "clean", "ready", "passed", sha(manifest(want)))
        self.verify(ok["candidate"], want)

        # Unselected helper present in work is absent in the clean candidate, so check fails.
        needs_helper = self.checker("needs_helper", '[ "$#" -eq 0 ] && [ -f helper.tmp ]')
        self.op("start", "sfail", "v/scratch", self.base, "--allow", "main", "--check", needs_helper)
        (self.runs / "sfail" / "work" / "main").write_bytes(b"bad\n")
        (self.runs / "sfail" / "work" / "helper.tmp").write_bytes(b"local-only\n")
        want_fail = {**TREE, b"main": ("f", b"bad\n")}
        failed = self.op("finish", "sfail", "ready", "--output", "main")
        self.assert_rec(failed, "v/scratch", "sfail", "ready", "failed", sha(manifest(want_fail)))
        self.assertEqual(self.op("status", "sfail"), failed)
        self.verify(failed["candidate"], want_fail)

        p, f = self.checker("p", "exit 0"), self.checker("f", "exit 1")
        self.op("start", "multi", "v/m", self.base, "--allow", "main", "--check", p, "--check", f)
        (self.runs / "multi" / "work" / "main").write_bytes(b"m\n")
        m_want = {**TREE, b"main": ("f", b"m\n")}
        multi = self.op("finish", "multi", "ready", "--output", "main")
        self.assert_rec(multi, "v/m", "multi", "ready", "failed", sha(manifest(m_want)))
        self.verify(multi["candidate"], m_want)


if __name__ == "__main__":
    unittest.main()

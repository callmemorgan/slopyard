"""Runner policy, selection and recovery at durable state boundaries."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from roundtrip import manifest, populate, sha

ROOT = Path(__file__).resolve().parents[1]
YARD = ROOT / "yard"
TREE = {b"file": ("f", b"base"), b"dir": ("d", None), b"dir/x": ("f", b"old")}


def executable(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o700)
    return path


class Runner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store, self.runs = self.root / "store", self.root / "runs with spaces"
        self.source = self.root / "input"
        populate(self.source, TREE)
        self.base = self.cli("save", self.store, self.source).strip().decode()
        self.work = self.runs / "a" / "work"

    def cli(self, *args, data=b"", fail=False, yard=YARD, **kwargs):
        result = subprocess.run(
            [yard, *args],
            input=data,
            cwd=self.root,
            capture_output=True,
            timeout=20,
            check=False,
            **kwargs,
        )
        if fail:
            self.assertGreater(result.returncode, 0, (args, result.stdout))
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr)
        else:
            self.assertEqual(result.returncode, 0, (args, result.stderr))
            self.assertEqual(result.stderr, b"")
        return result.stdout

    def action(self, op, *args, key="a", **kw):
        raw = self.cli(op, self.store, self.runs, key, *args, **kw)
        return json.loads(raw) if raw else None

    def start(self, *flags, **kw):
        return self.action("start", "job/1", self.base, *flags, **kw)

    def test_exact_projection_from_mixed_tree(self):
        allowed = ["file", "dir/x", "dir", "added", "added/run", "empty", "link", b"raw\xff"]
        self.start(*(arg for path in allowed for arg in ("--allow", path)))
        (self.work / "file").write_bytes(b"temporary")
        (self.work / ".env").write_bytes(b"not a deliverable")
        (self.work / "added").mkdir()
        (self.work / "added/other").write_bytes(b"scratch")
        (self.work / "added/run").write_bytes(b"\x00new")
        (self.work / "added/run").chmod(0o755)
        (self.work / "empty").mkdir()
        (self.work / "link").symlink_to("added/run")
        (self.work / os.fsdecode(b"raw\xff")).write_bytes(b"raw")
        result = self.action(
            "finish",
            "ready",
            "--output",
            "added/run",
            "--delete",
            "dir",
            "--output",
            "link",
            "--output",
            b"raw\xff",
            "--output",
            "added",
            "--delete",
            "dir/x",
            "--output",
            "empty",
        )
        self.assertEqual(result["status"], "unverified")
        self.assertIn({"path_hex": "726177ff"}, result["outputs"])
        expected = {
            b"file": TREE[b"file"],
            b"added": ("d", None),
            b"added/run": ("x", b"\x00new"),
            b"link": ("l", b"added/run"),
            b"empty": ("d", None),
            b"raw\xff": ("f", b"raw"),
        }
        self.assertEqual(self.cli("manifest", self.store, result["candidate"]), manifest(expected))
        for scratch in (b"scratch", b"temporary", b"not a deliverable"):
            self.assertFalse((self.store / "blobs" / sha(scratch)).exists())

    def test_unsafe_and_incomplete_selections(self):
        for bad in ("", ".", "../x", "/tmp", "d//x", "d/.", "d/.env.dev", ".git/x", "d/.yard"):
            self.start("--allow", bad, fail=True)
        self.start("--allow", "dir", "--allow", "dir/x", "--allow", "missing", "--allow", "file")
        for options in (
            (),
            ("--output", "other"),
            ("--delete", "dir"),
            ("--delete", "missing"),
            ("--output", "missing"),
            ("--output", "file", "--delete", "file"),
            ("--output", "dir/x", "--output", "dir/x"),
        ):
            self.action("finish", "ready", *options, fail=True)
        shutil.rmtree(self.work / "dir")
        (self.work / "dir").symlink_to(self.source / "dir")
        self.action("finish", "ready", "--output", "dir/x", fail=True)
        self.action("finish", "ready", "--output", "dir", fail=True)
        self.assertEqual(self.action("status")["status"], "working")
        self.assertEqual(self.cli("list", self.store), (self.base + "\n").encode())

    def test_worker_json(self):
        self.start("--allow", "file", "--allow", "dir/x")
        for invalid in (
            b"",
            b"{}",
            b"[]",
            b'{"kind":"report"} {}',
            b'{"kind":"partial","outputs":[]}',
            b'{"kind":"ready","outputs":["file",]}',
            b'{"kind":"ready","outputs":["dir"]}',
            rb'{"kind":"report","k\u0069nd":"ready"}',
            b'{"kind":"ready","checks":[]}',
            b'{"kind":"ready","outputs":["file","file"]}',
            rb'{"kind":"report","note":"\u0000"}',
            b'{"kind":"ready","outputs":["file"],"deletions":["file"]}',
            rb'{"kind":"report","note":"\ud83e"}',
            b'{"kind":"report","note":"\xff"}',
            b'{"kind":"report"}'.ljust(32769),
        ):
            with self.subTest(data=invalid[:64]):
                self.action("finish", data=invalid, fail=True)
        answer = {"outputs": ["file"], "kind": "ready", "deletions": ["dir/x"], "note": '🦦\n"ok"'}
        raw = json.dumps(answer).encode()
        result = self.action("finish", data=raw.ljust(32768))
        self.assertEqual(result["note"], answer["note"])
        self.assertEqual(
            result, self.action("finish", data=json.dumps(answer, ensure_ascii=False).encode())
        )
        self.assertEqual(
            result["candidate"], sha(manifest({k: v for k, v in TREE.items() if k != b"dir/x"}))
        )

    def test_clean_checks_and_changed_checker(self):
        first = executable(
            self.root / "check ; one", 'test "$PWD" = "$(pwd -P)"\nprintf scratch > file'
        )
        second = executable(self.root / "check two", 'test "$(cat file)" = original')
        changed = executable(self.root / "check three", "exit 0")
        self.start("--fixed", "file", "--check", first, "--check", second, "--check", changed)
        (self.work / "file").write_text("original")
        pinned = sha(changed.read_bytes())
        executable(changed, "exit 1")
        result = self.action("finish", data=b'{"kind":"ready"}')
        self.assertEqual(result["checks"][2]["sha256"], pinned)
        self.assertEqual([c["result"] for c in result["checks"]], ["passed", "passed", "unavailable"])
        self.assertEqual(result["status"], "unverified")
        self.assertFalse((self.work.parent / "check").exists())
        self.assertEqual((self.work / "file").read_text(), "original")

    def test_recovery_note_and_checkpoint_privacy(self):
        self.start("--fixed", "file")
        (self.work / "draft").write_bytes(b"unfinished")
        checkpoint = self.action("checkpoint", "--note", "finish test")["checkpoint"]
        self.assertFalse((self.store / "snapshots" / checkpoint).exists())
        (self.work / "draft").unlink()
        (self.work / ".env").write_bytes(b"never copy")
        self.action("checkpoint", fail=True)
        self.action("finish", "interrupted", "--note", "timeout")
        self.action("clean")
        result = self.action("resume", "a", key="b")
        self.assertEqual(result["resumed_from"], checkpoint)
        self.assertEqual(result["checkpoint_note"], "finish test")
        self.assertEqual((self.runs / "b/work/draft").read_bytes(), b"unfinished")
        submitted = self.action("finish", "ready", key="b")
        self.assertEqual(submitted["candidate"], self.base)

    def test_concurrent_redelivery_and_lost_stdout(self):
        checker = executable(self.root / "count", 'echo yes >> "$COUNT"')
        self.start("--check", checker, "--allow", "file", "--allow", "dir")
        count = self.root / "count.txt"
        env = {**os.environ, "COUNT": str(count)}
        args = ("ready", "--output", "file", "--output", "dir")
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(lambda _: self.action("finish", *args, env=env), range(8)))
        self.assertTrue(all(r == replies[0] for r in replies))
        self.assertEqual(replies[0]["status"], "passed")
        self.action("clean")
        replay = self.action("finish", "ready", "--output", "dir", "--output", "file")
        self.assertEqual(replay, replies[0])
        self.assertEqual(count.read_text(), "yes\n")
        with open("/dev/full", "wb") as output:
            lost = subprocess.run(
                [YARD, "finish", self.store, self.runs, "a", *args],
                stdout=output,
                stderr=subprocess.PIPE,
                timeout=20,
                check=False,
            )
        self.assertNotEqual(lost.returncode, 0)
        self.assertEqual(self.action("status"), replay)

    def test_interrupted_checker_reuses_frozen_candidate(self):
        first = executable(self.root / "count", 'echo yes >> "$COUNT"')
        second = executable(self.root / "value", 'test "$(cat file)" = first')
        self.start("--fixed", "file", "--check", first, "--check", second)
        (self.work / "file").write_text("first")
        # Place a test-only wrapper at the bridge boundary. Stop just before
        # the second check, after the first check has been recorded.
        for tool in ("yard", "yard-io", "yard-recover"):
            shutil.copy2(ROOT / tool, self.root / tool)
        shutil.copy2(ROOT / "yard-run", self.root / "bridge")
        executable(
            self.root / "yard-run",
            'if [ "$1" = check ] && [ "$3" = "$STOP" ]; then kill -KILL $$; fi\nexec "$BRIDGE" "$@"',
        )
        count = self.root / "count.txt"
        env = {
            **os.environ,
            "COUNT": str(count),
            "BRIDGE": str(self.root / "bridge"),
            "STOP": str(second),
        }
        self.action("finish", "ready", fail=True, yard=self.root / "yard", env=env)
        frozen = self.action("status")
        self.assertEqual(frozen["status"], "checking")
        self.assertFalse(frozen["terminal"])
        self.assertEqual([c["result"] for c in frozen["checks"]], ["passed", None])
        (self.work / "file").write_text("later")
        self.action("finish", "report", fail=True)
        self.action("clean", fail=True)
        result = self.action("retry", env=env)
        self.assertTrue(result["terminal"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["candidate"], frozen["candidate"])
        self.assertEqual(count.read_text(), "yes\n")

        # Another try that stops at the same boundary can be abandoned,
        # preserving the candidate and completed evidence.
        self.start("--fixed", "file", "--check", first, "--check", second, key="b")
        self.action("finish", "ready", fail=True, key="b", yard=self.root / "yard", env=env)
        stopped = self.action("abandon", key="b")
        self.assertTrue(stopped["terminal"])
        self.assertEqual(stopped["status"], "unverified")
        self.assertEqual([c["result"] for c in stopped["checks"]], ["passed", "interrupted"])
        self.assertEqual(self.action("retry", key="b"), stopped)

    def test_interrupted_without_checkpoint_requires_discard(self):
        self.start()
        interrupted = self.action("finish", "interrupted")
        self.action("clean", fail=True)
        self.action("resume", "a", key="b", fail=True)
        self.assertTrue(self.work.is_dir())
        self.assertEqual(self.action("clean", "--discard"), interrupted)
        self.assertFalse(self.work.exists())

    def test_recheck_is_a_new_observation_on_the_original_bytes(self):
        program = executable(self.root / "verifier", "exit 1")
        self.start("--check", program, "--fixed", "file")
        program.unlink()
        first = self.action("finish", "ready")
        self.assertEqual(first["status"], "unverified")
        self.action("clean")
        executable(program, "exit 0")
        pinned = self.action("recheck", "a", key="b")
        self.assertEqual(pinned["checks"], first["checks"])
        self.assertEqual(pinned["status"], "unverified")
        fresh = self.action("recheck", "a", "--check", program, key="c")
        self.assertEqual(fresh["from"], "a")
        self.assertIsNone(fresh["workspace"])
        self.assertEqual(fresh["status"], "passed")
        self.assertEqual(fresh["candidate"], first["candidate"])
        self.assertNotEqual(fresh["checks"][0]["sha256"], first["checks"][0]["sha256"])
        self.assertEqual(self.action("status"), first)
        self.assertEqual(self.action("clean", key="c"), fresh)
        self.action("recheck", "a", key="c", fail=True)

    def test_runner_directories_and_cleanup(self):
        occupied = self.root / "occupied"
        occupied.mkdir()
        marker = occupied / "file"
        marker.write_bytes(b"keep")
        alias = self.root / "alias"
        alias.symlink_to(occupied)
        for runs in (occupied, alias, alias / "runs", self.store, self.store / "nested", self.root):
            self.cli("start", self.store, runs, "bad", "job", self.base, fail=True)
        self.assertFalse((self.store / "nested").exists())
        self.assertEqual(list(occupied.iterdir()), [marker])
        self.start()
        self.cli("save", self.store, self.runs, fail=True)
        self.cli("save", self.store, self.work.parent, fail=True)
        self.action("clean", fail=True)
        self.action("finish", "report", "--note", "done")
        saved = self.work.with_name("aside")
        self.work.rename(saved)
        self.work.symlink_to(occupied)
        self.action("clean", fail=True)
        self.work.unlink()
        saved.rename(self.work)
        (self.work / "link").symlink_to(occupied)
        self.action("clean")
        self.assertFalse(self.work.exists())
        self.assertEqual(marker.read_bytes(), b"keep")
        self.action("clean")

    def test_atomic_state_failure_and_corruption(self):
        original = self.start("--fixed", "file")
        stage = self.work.parent / ".state.tmp"
        stage.mkdir()
        self.action("checkpoint", fail=True)
        self.assertEqual(self.action("status"), original)
        stage.rmdir()
        stage.write_bytes(b"stale partial write")
        result = self.action("checkpoint")
        self.assertEqual(result["checkpoint"], self.base)
        self.assertFalse(stage.exists())
        state = self.work.parent / "state"
        good = state.read_bytes()
        for broken in (b"", good[:-1], good.replace(b"working", b"changed")):
            state.write_bytes(broken)
            self.action("status", fail=True)
            self.action("finish", "ready", fail=True)
            self.action("clean", fail=True)
            self.assertTrue(self.work.is_dir())
        state.write_bytes(good)
        self.assertEqual(self.action("status"), result)

    def test_interrupted_start_replays_only_original_plan(self):
        # Emulate a crash between restoring the work directory and recording
        # that it has been released to its worker.
        for tool in ("yard", "yard-io", "yard-run"):
            shutil.copy2(ROOT / tool, self.root / tool)
        executable(
            self.root / "yard-recover",
            '"$RECOVER" "$@"\nif [ "$1" = restore ]; then kill -KILL $$; fi',
        )
        self.start(
            "--fixed",
            "file",
            fail=True,
            yard=self.root / "yard",
            env={"RECOVER": str(ROOT / "yard-recover")},
        )
        self.assertEqual(self.action("status")["status"], "preparing")
        self.assertTrue(self.work.is_dir())
        self.start("--allow", "dir", fail=True)
        self.assertEqual(self.start("--fixed", "file")["status"], "working")
        (self.work / "file").write_bytes(b"important")
        self.start("--fixed", "file", fail=True)
        self.assertEqual((self.work / "file").read_bytes(), b"important")

    def test_unavailable_verifier_never_passes(self):
        path = self.root / "checker"
        self.start("--check", path, fail=True)
        os.mkfifo(path)
        self.start("--check", path, fail=True)
        path.unlink()
        executable(path, "exit 0")
        self.start("--check", path, "--fixed", "file")
        path.unlink()
        result = self.action("finish", "ready")
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["result"], "unavailable")
        executable(path, "kill -TERM $$")
        self.start("--check", path, "--fixed", "dir/x", key="b")
        killed = self.action("finish", "ready", key="b")
        self.assertEqual(killed["status"], "unverified")
        self.assertEqual(killed["checks"][0]["result"], "interrupted")


if __name__ == "__main__":
    unittest.main()

"""Runner policy, selection and recovery at durable state boundaries."""

import json
import os
import shlex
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


def results(record):
    return [check["result"] for check in record["checks"]]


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

    def bridge(self):
        # Place a test-only wrapper at the bridge boundary. It stops the
        # runner just before the check named by STOP, after every earlier
        # result of that invocation has been recorded.
        for tool in ("yard", "yard-io", "yard-recover"):
            shutil.copy2(ROOT / tool, self.root / tool)
        shutil.copy2(ROOT / "yard-run", self.root / "bridge")
        executable(
            self.root / "yard-run",
            'if [ "$1" = check ] && [ "$3" = "$STOP" ]; then kill -KILL $$; fi\nexec "$BRIDGE" "$@"',
        )
        return {**os.environ, "BRIDGE": str(self.root / "bridge")}

    def stop(self, before, op, *args, env, key="a"):
        env = {**env, "STOP": str(before)}
        self.action(op, *args, fail=True, key=key, yard=self.root / "yard", env=env)
        return self.action("status", key=key)

    def test_interrupted_checker_reuses_frozen_candidate(self):
        first = executable(self.root / "count", 'echo yes >> "$COUNT"')
        second = executable(self.root / "value", 'test "$(cat file)" = first')
        self.start("--fixed", "file", "--check", first, "--check", second)
        (self.work / "file").write_text("first")
        count = self.root / "count.txt"
        env = {**self.bridge(), "COUNT": str(count)}
        frozen = self.stop(second, "finish", "ready", env=env)
        self.assertEqual(frozen["status"], "checking")
        self.assertFalse(frozen["terminal"])
        self.assertEqual(results(frozen), ["passed", None])
        (self.work / "file").write_text("later")
        self.action("finish", "report", fail=True)
        self.action("clean", fail=True)
        self.assertEqual(self.action("status"), frozen)
        result = self.action("retry", env=env)
        self.assertTrue(result["terminal"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["candidate"], frozen["candidate"])
        # Every check started over on the frozen bytes. The terminal record
        # is then returned without executing anything.
        self.assertEqual(count.read_text(), "yes\nyes\n")
        self.assertEqual(self.action("retry", env=env), result)
        self.assertEqual(self.action("finish", "ready", env=env), result)
        self.assertEqual(count.read_text(), "yes\nyes\n")

        # Another try that stops at the same boundary can be abandoned,
        # preserving the candidate and completed evidence.
        self.start("--fixed", "file", "--check", first, "--check", second, key="b")
        self.stop(second, "finish", "ready", key="b", env=env)
        stopped = self.action("abandon", key="b")
        self.assertTrue(stopped["terminal"])
        self.assertEqual(stopped["status"], "unverified")
        self.assertEqual(results(stopped), ["passed", "interrupted"])
        self.assertEqual(self.action("retry", key="b"), stopped)

    def opposites(self):
        # No single environment satisfies both of these checkers.
        first = executable(self.root / "in-a", 'test "$HOST" = A')
        second = executable(self.root / "in-b", 'test "$HOST" = B')
        env = self.bridge()
        flags = ("--fixed", "file", "--check", first, "--check", second)
        return first, second, flags, {**env, "HOST": "A"}, {**env, "HOST": "B"}

    def test_interrupted_checks_restart_in_one_environment(self):
        first, second, flags, a, b = self.opposites()
        pins = [(str(p), sha(p.read_bytes())) for p in (first, second)]
        seed = json.loads(self.cli("seed", self.store, self.runs, self.base))
        continuations = {
            "retry": ("retry", (), b""),
            "ready": ("finish", ("ready",), b""),
            "json": ("finish", (), b'{"kind":"ready"}'),
        }
        for key, (op, args, data) in continuations.items():
            with self.subTest(continuation=key):
                self.start(*flags, key=key)
                (self.runs / key / "work/file").write_text(key)
                partial = self.stop(second, "finish", "ready", key=key, env=a)
                self.assertEqual(results(partial), ["passed", None])
                # A pass recorded in A never combines with a pass seen in B.
                mixed = self.action(op, *args, key=key, data=data, env=b)
                self.assertEqual(results(mixed), ["failed", "passed"])
                self.assertEqual(mixed["status"], "failed")
                self.assertEqual(mixed["candidate"], partial["candidate"])
                for state in (partial, mixed):
                    self.assertEqual([(c["program"], c["sha256"]) for c in state["checks"]], pins)
                self.assertEqual(self.action(op, *args, key=key, data=data, env=a), mixed)
                self.action("adopt", seed["id"], key=key, fail=True)
        self.assertEqual(json.loads(self.cli("current", self.store, self.runs)), seed)

    def test_interrupted_recheck_on_a_relocated_runner(self):
        first, second, _, a, b = self.opposites()
        seed = json.loads(self.cli("seed", self.store, self.runs, self.base))
        self.start("--fixed", "file")
        (self.work / "file").write_bytes(b"submitted")
        source = self.action("finish", "ready")
        pending = self.stop(second, "recheck", "a", "--check", first, "--check", second,
                            key="again", env=a)
        self.assertEqual(results(pending), ["passed", None])
        before = json.loads(self.cli("inspect", self.store, self.runs))
        self.assertTrue(before["complete"])

        # Only the durable roots move. The trusted checkers stay provisioned.
        original = self.store, self.runs
        vault, dest = self.root / "vault", self.root / "another runner"
        self.cli("backup", *original, vault, "--expect", before["generation"])
        receipt = json.loads(self.cli("restore-runner", vault, before["generation"], dest))
        self.assertEqual([(p["attempt"], p["status"], p["action"]) for p in receipt["pending"]],
                         [("again", "checking", "retry")])
        self.store, self.runs = dest / "store", dest / "runs"
        copy = self.cli("inspect", self.store, self.runs, "--expect", before["generation"])
        self.assertEqual(json.loads(copy), before)
        self.assertEqual(results(self.action("status", key="again")), ["passed", None])
        final = self.action("retry", key="again", env=b)
        self.assertEqual(final["candidate"], source["candidate"])
        self.assertEqual((final["status"], results(final)), ("failed", ["failed", "passed"]))
        self.action("adopt", seed["id"], key="again", fail=True)
        after = json.loads(self.cli("inspect", self.store, self.runs))
        self.assertNotEqual(after["generation"], before["generation"])
        self.assertEqual(after["decision"], seed["id"])
        self.assertEqual(after["source"], before["source"])
        self.assertEqual(json.loads(self.cli("inspect", *original)), before)

        # Remove the recorded program paths. A retry cannot use the old
        # first result. Abandoning on a second restore allows a fresh binding.
        for name in ("retry", "abandon"):
            dest = self.root / name
            self.cli("restore-runner", vault, before["generation"], dest)
        moved = [path.rename(self.root / ("other-" + path.name)) for path in (first, second)]
        self.store, self.runs = self.root / "retry/store", self.root / "retry/runs"
        unavailable = self.action("retry", key="again")
        self.assertEqual(results(unavailable), ["unavailable", "unavailable"])
        self.store, self.runs = self.root / "abandon/store", self.root / "abandon/runs"
        abandoned = self.action("abandon", key="again")
        self.assertEqual(results(abandoned), ["passed", "interrupted"])
        checked = self.action("recheck", "again", "--rebind", moved[0], "--rebind", moved[1],
                              key="here", env=b)
        self.assertEqual(results(checked), ["failed", "passed"])
        self.assertEqual(self.action("status", key="again"), abandoned)

    def test_repeated_interruption_discards_earlier_results(self):
        first, second, flags, a, b = self.opposites()
        for key in ("a", "b"):
            self.start(*flags, key=key)
            partial = self.stop(second, "finish", "ready", key=key, env=a)
            self.assertEqual(results(partial), ["passed", None])
            # Stopped before its first check, a retry holds no observation.
            again = self.stop(first, "retry", key=key, env=b)
            self.assertEqual((again["status"], results(again)), ("checking", [None, None]))
        # Stopped later, it holds only its own.
        later = self.stop(second, "finish", "ready", env=b)
        self.assertEqual((later["status"], results(later)), ("checking", ["failed", None]))
        final = self.action("retry", env=a)
        self.assertEqual((final["status"], results(final)), ("failed", ["passed", "failed"]))
        stopped = self.action("abandon", key="b")
        self.assertEqual((stopped["status"], results(stopped)), ("unverified", ["interrupted"] * 2))
        self.assertEqual(self.action("retry", key="b", env=a), stopped)

    def test_restarted_checks_keep_their_pins(self):
        first = executable(self.root / "one", "exit 0")
        second = executable(self.root / "two", "exit 0")
        self.start("--fixed", "file", "--check", first, "--check", second)
        frozen = self.stop(second, "finish", "ready", env=self.bridge())
        self.assertEqual(results(frozen), ["passed", None])
        # A checker replaced after its recorded pass cannot pass again.
        executable(first, "true")
        result = self.action("retry")
        self.assertEqual(results(result), ["unavailable", "passed"])
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["sha256"], frozen["checks"][0]["sha256"])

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

    def test_refused_request_keeps_name_and_backup_available(self):
        missing = "0" * 64
        self.cli("seed", self.store, self.runs, missing, fail=True)
        self.assertFalse(self.runs.exists())
        self.action("start", "job", missing, "--fixed", "file", fail=True)
        self.assertFalse(self.runs.exists())
        self.cli("seed", self.store, self.runs, self.base)
        before = self.cli("inspect", self.store, self.runs)
        self.action("start", "job", missing, "--fixed", "file", fail=True)
        self.start("--fixed", "a" * 65536, fail=True)
        self.assertFalse(self.work.parent.exists())
        self.assertEqual(self.cli("inspect", self.store, self.runs), before)
        # Requests can exceed the pipe buffer. Raw bytes and ordering must
        # still survive the internal handoff to the process holding the lock.
        names = [str(i) + "x" * 180 for i in range(320)] + [os.fsdecode(b"trailing\xff")]
        state = self.start(*(v for name in names for v in ("--allow", name)))
        self.assertEqual(state, self.action("status"))
        self.assertEqual(state["allowed"][:-1], names[:-1])
        self.assertTrue(json.loads(self.cli("inspect", self.store, self.runs))["complete"])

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

    def test_deadline_starts_before_the_checker_launch_completes(self):
        # Delay the launch in a test-only supervisor. If the parent waits
        # on the launch pipe before starting the clock it will report a
        # late launch failure instead of interrupting the child.
        source = r"""
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#include <unistd.h>
#include <errno.h>
static int delayed(int fd, char *const argv[], char *const env[])
{
    (void)fd; (void)argv; (void)env;
    sleep(3);
    errno = ENOEXEC;
    return -1;
}
#define fexecve delayed
#include "check.c"
int main(int argc, char **argv)
{
    if (argc != 4)
        return 1;
    yard_check_run(argv[1], argv[2], argv[3], 0, NULL);
    return 0;
}
"""
        helper = self.root / "launch"
        compiler = shlex.split(os.environ.get("CC", "cc"))
        flags = shlex.split(os.environ.get("YARD_TEST_CFLAGS", ""))
        libs = shlex.split(os.environ.get("YARD_TEST_LDFLAGS", "-lcrypto"))
        subprocess.run([*compiler, "-std=c11", "-Wall", "-Wextra", *flags, "-Inative",
                        "-x", "c", "-", *libs, "-o", helper], cwd=ROOT,
                       input=source.encode(), check=True, timeout=60)
        checker = executable(self.root / "check", "exit 0")
        args = [self.source, checker, sha(checker.read_bytes())]
        env = {"PATH": "", "YARD_CHECK_TIMEOUT_SECONDS": "1"}
        self.assertEqual(self.cli(*args, yard=helper, env=env), b"interrupted\n")
        bridge = ROOT / "yard-run"
        self.assertEqual(self.cli("check", *args, yard=bridge, env=env), b"passed\n")
        checker.write_text("#!/absent/interpreter\n")
        args[-1] = sha(checker.read_bytes())
        self.assertEqual(self.cli("check", *args, yard=bridge, env=env), b"unavailable\n")


if __name__ == "__main__":
    unittest.main()

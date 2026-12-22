"""Exercise GitHub's pull ref convention and a separate origin, entirely offline."""

import json
import os
import subprocess
import unittest

from dev import ProjectCase
from private import AGE, KEYGEN, SECRET, MARK, fixture_key, sha


class GitHub(ProjectCase):
    git_ops = ProjectCase.git_ops | {"adopt"}

    def setUp(self):
        super().setUp()
        self.remote = self.repo.parent / "origin.git"
        self.writer = self.repo.parent / "contributor"
        self.git("init", "--bare", "-q", "-b", "main", self.remote)
        self.git("remote", "add", "origin", self.remote)
        self.git("push", "-q", "origin", "main")
        self.git("clone", "-q", self.remote, self.writer)
        self.writer_git("config", "user.name", "Contributor")
        self.writer_git("config", "user.email", "author@example.invalid")
        self.writer_git("config", "commit.gpgsign", "false")
        self.anchor = self.git("rev-parse", "HEAD").decode().strip()

    def writer_git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.writer)

    def send(self, ref="refs/pull/12/head", title="incoming"):
        self.writer_git("add", "--all")
        self.writer_git("commit", "-qm", title)
        self.writer_git("push", "-q", "origin", "HEAD:" + ref)
        return self.writer_git("rev-parse", "HEAD").strip().decode()

    def incoming(self, name="pr"):
        return self.dev("github", "import", name, "--pr", "12")

    def check(self, proposal, name="checked", **kwargs):
        return self.dev("github", "check", name, proposal["attempt"],
                        "--trust", proposal["candidate"], **kwargs)

    def local_edit(self, name="local", filename="mine"):
        self.dev("start", name, filename)
        (self.runs / name / "work" / filename).write_text(name + "\n")
        self.dev("finish", name)
        return self.dev("adopt", name)

    def origin(self, *args):
        return subprocess.check_output(["git", "--git-dir", self.remote, *args])

    def publish(self, *args, **kwargs):
        return self.dev("github", "publish", *args, **kwargs)

    @unittest.skipUnless(AGE and KEYGEN, "install age to test private history")
    def test_private_version_is_absent_from_publication_and_runner_backups(self):
        tmp = self.repo.parent
        key = tmp / "identity"
        recipients = tmp / "recipients"
        recipients.write_bytes(fixture_key(key))
        vault = tmp / "separate"
        store = self.repo / ".yard"
        yard = self.repo / "yard"
        private_name = ".env.local-developer-only"
        self.dev("start", "editing", "source")
        work = self.runs / "editing/work"
        (work / "source").write_text("public change\n")
        (work / private_name).write_bytes(SECRET)
        self.dev("checkpoint", "editing", fail=True)
        before = self.dev("status", "editing")
        receipt = subprocess.check_output([
            yard, "private", "save", vault, work, "--recipients", recipients,
            "--age", AGE, "--file", private_name,
        ])
        version = json.loads(receipt)["version"]
        self.assertEqual(self.dev("status", "editing"), before)
        self.dev("finish", "editing")
        self.dev("clean", "editing")
        selected = self.dev("adopt", "editing")
        sent = self.publish("--push")
        self.assertEqual(self.origin("ls-tree", "-r", "--name-only", "main"),
                         b"drop\nsource\n")
        self.assertEqual(self.origin("show", "main:source"), b"public change\n")
        backup = tmp / "public-backup"
        subprocess.check_output([yard, "backup", store, self.runs, backup, "--incremental"])
        # Include all Git objects, even unreferenced ones, and every payload
        # area of the ordinary backup, including private runner records.
        objects = self.origin("cat-file", "--batch-all-objects", "--batch")
        payload = b"".join(p.read_bytes() for root in (store, self.runs, backup)
                           for p in root.rglob("*") if p.is_file())
        encrypted = (vault / MARK / "blobs" / version).read_bytes()
        for needle in (SECRET, key.read_bytes(), sha(SECRET).encode(), encrypted, version.encode(),
                       private_name.encode(), str(vault).encode(), recipients.read_bytes().strip()):
            self.assertNotIn(needle, objects + payload + json.dumps(sent).encode())
        combined = tmp / "trusted copy"
        subprocess.check_output([yard, "private", "restore", vault, version, combined,
                                 "--identity", key, "--age", AGE, "--with", store, selected["snapshot"]])
        self.assertEqual((combined / private_name).read_bytes(), SECRET)
        self.assertEqual((combined / "source").read_text(), "public change\n")

    def test_inert_pr_with_local_delta_and_binary_changes(self):
        self.dev("start", "local", "mine")
        (self.runs / "local/work/mine").write_text("local\n")
        self.dev("finish", "local")
        adopted = self.dev("adopt", "local")
        (self.writer / "source").write_text("remote\n")
        (self.writer / "drop").unlink()
        (self.writer / "bin").mkdir()
        binary = self.writer / "bin" / os.fsdecode(b"odd \n\xff")
        binary.write_bytes(b"\x00\xff")
        binary.chmod(0o755)
        (self.writer / "link").symlink_to("source")
        tip = self.send()
        original = self.git("status", "--porcelain", "--untracked-files=no")
        result = self.incoming()
        self.dev("review", "pr", fail=True)
        self.dev("check", "bypass", "pr", "--trust", result["candidate"], fail=True)
        self.assertFalse((self.runs / "bypass").exists())
        self.assertEqual(result, self.incoming())
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["base"], adopted["snapshot"])
        self.assertEqual(result["github"]["merge_base"], self.anchor)
        self.assertEqual(result["github"]["head"], tip)
        self.assertEqual(result["github"]["ref"], "refs/pull/12/head")
        self.assertEqual(result["deletions"], ["drop"])
        self.assertEqual(result["checks"], [])
        self.assertIsNone(result["workspace"])
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no"), original)
        self.assertEqual((self.repo / "source").read_text(), "old\n")
        self.assertIn(b"+remote", self.dev("github", "diff", "pr"))
        self.dev("adopt", "pr", fail=True)
        for action in ("resume", "recheck"):
            self.dev(action, "bypass", "pr", fail=True)
            self.assertFalse((self.runs / "bypass").exists())
        self.dev("recheck", "bypass", "pr", "--refresh-inputs", fail=True)
        self.dev("github", "check", "wrong", "pr", "--trust", result["github"]["after"], fail=True)
        self.assertFalse((self.runs / "wrong").exists())
        checked = self.check(result)
        self.dev("recheck", "untrusted", "checked", fail=True)
        self.dev("start", "extra", "more")
        (self.runs / "extra/work/more").touch()
        self.dev("finish", "extra")
        self.dev("combine", "bypass", "extra", "checked", fail=True)
        self.assertFalse((self.runs / "bypass").exists())
        self.assertFalse((self.runs / "untrusted").exists())
        self.assertEqual(checked["status"], "passed")
        self.assertTrue(self.dev("evidence", "checked")["match"])
        self.assertEqual([item["name"] for item in checked["inputs"]], ["CC", "SLOP", "SLOPC"])
        self.assertEqual(checked["candidate"], result["candidate"])
        self.assertEqual(checked["github"], result["github"])
        self.assertEqual(self.dev("current"), adopted)
        self.dev("adopt", "checked")
        self.dev("start", "next", "source")
        work = self.runs / "next/work"
        self.assertEqual((work / "source").read_text(), "remote\n")
        self.assertEqual((work / "mine").read_text(), "local\n")
        self.assertFalse((work / "drop").exists())
        self.assertEqual((work / "link").readlink().as_posix(), "source")
        got = work / "bin" / binary.name
        self.assertEqual(got.read_bytes(), binary.read_bytes())
        self.assertTrue(got.stat().st_mode & 0o111)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)
        plan = self.publish("--message", "Combine local and reviewed work")
        self.assertEqual(plan["status"], "preview")
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), self.anchor)
        self.assertFalse((self.repo / "mine").exists())
        publication = self.publish("--push", "--decision", plan["decision"],
                                   "--message", plan["message"])
        self.assertEqual(publication["status"], "published")
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), publication["commit"])
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), publication["commit"])
        self.assertEqual(self.origin("show", "-s", "--format=%P", "main").decode().strip(), self.anchor)
        self.assertIn(f"Yard-Snapshot: {result['candidate']}".encode(),
                      self.origin("log", "-1", "--format=%B", "main"))
        self.assertEqual(self.dev("verify-mirror")["snapshot"], result["candidate"])
        self.assertEqual(self.publish("--push")["status"], "in-sync")

    def test_relocated_undo_of_an_adopted_import(self):
        (self.writer / "source").write_text("remote\n")
        self.send("refs/pull/12/head")
        self.check(self.incoming())
        adopted = self.dev("adopt", "checked")
        self.repo = self.repo.rename(self.repo.parent / "relocated")
        self.dev("replay", "unreviewed", "checked", fail=True)
        inverse = self.dev("undo", "inverse", "checked")
        self.assertEqual(inverse["candidate"], self.seed["snapshot"])
        self.assertEqual(self.dev("adopt", "inverse")["previous"], adopted["id"])

    def test_branch_import_preserves_accepted_upstream_parent(self):
        self.local_edit()
        (self.writer / "source").write_text("upstream\n")
        tip = self.send("refs/heads/main")
        self.dev("github", "sync", "--commit", tip, fail=True)
        self.publish("--push", fail=True)
        received = self.dev("github", "import", "branch", "--branch", "main")
        self.check(received)
        self.publish("--push", fail=True)
        self.dev("adopt", "checked")
        sent = self.publish("--push")
        self.assertEqual(sent["parent"], tip)
        self.assertEqual(self.origin("rev-parse", "main^").decode().strip(), tip)
        self.assertEqual(self.origin("show", "main:mine"), b"local\n")
        self.assertEqual(self.origin("show", "main:source"), b"upstream\n")

    def test_independent_merge_can_sync_only_the_exact_adopted_tree(self):
        decision = self.local_edit()
        sent = self.publish("--branch", "yard/proposal", "--push")
        self.writer_git("fetch", "-q", "origin")
        self.writer_git("merge", "-q", "--no-ff", "-m", "integrate", "origin/yard/proposal")
        self.writer_git("push", "-q", "origin", "main")
        merged = self.writer_git("rev-parse", "HEAD").decode().strip()
        plan = self.dev("github", "sync")
        self.assertEqual(plan["commit"], merged)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)
        self.dev("github", "sync", "--commit", sent["commit"], fail=True)
        self.dev("github", "sync", "--commit", merged)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), merged)
        self.assertEqual(self.dev("current"), decision)
        self.assertEqual(self.dev("verify-mirror"), decision)

    def test_branch_only_fast_forward_reuses_original_commit(self):
        (self.writer / "source").write_text("remote")
        tip = self.send("refs/heads/main")
        self.check(self.dev("github", "import", "branch", "--branch", "main"))
        self.dev("adopt", "checked")
        result = self.publish("--push")
        self.assertFalse(result["creates_commit"])
        self.assertEqual(result["commit"], tip)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), tip)
        self.assertEqual(self.dev("verify-mirror")["attempt"], "checked")

    def test_publish_to_new_branch_without_touching_main(self):
        choice = self.local_edit()
        first = self.publish("--branch", "yard/one", "--push")
        self.assertEqual(first["snapshot"], choice["snapshot"])
        self.assertEqual(self.origin("show", "yard/one:mine"), b"local\n")
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), self.anchor)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)
        self.assertFalse((self.repo / "mine").exists())
        self.assertEqual(self.publish("--branch", "yard/one", "--push")["commit"], first["commit"])
        self.local_edit("next")
        self.publish("--push", "--decision", choice["id"], fail=True)
        self.publish("--branch", "yard/one", "--push")
        self.assertEqual(self.origin("show", "yard/one:mine"), b"next\n")

    def test_publish_refuses_dirty_mirror_and_empty_directories(self):
        self.local_edit()
        (self.repo / "source").write_text("tracked edit")
        self.publish("--push", fail=True)
        (self.repo / "source").write_text("old\n")
        self.dev("start", "empty", "empty")
        (self.runs / "empty/work/empty").mkdir()
        self.dev("finish", "empty")
        self.dev("adopt", "empty")
        self.publish("--push", fail=True)
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), self.anchor)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)

    def test_remote_moves_during_push(self):
        self.local_edit()
        (self.writer / "source").write_text("rival")
        rival = self.send("refs/heads/rival")
        hooks = self.repo / ".git/hooks"
        self.git("config", "core.hooksPath", hooks)
        hook = hooks / "pre-push"
        hook.write_text("#!/bin/sh\n"
                        f"git --git-dir=../origin.git update-ref refs/heads/main {rival} {self.anchor}\n")
        hook.chmod(0o755)
        self.publish("--push", fail=True)
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), rival)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)
        self.assertEqual(self.origin("show", "main:source"), b"rival")
        self.publish("--push", fail=True)

    def test_retry_after_server_rejection_and_lost_confirmation(self):
        self.local_edit()
        hooks = self.remote / "hooks"
        self.origin("config", "core.hooksPath", hooks)
        hook = hooks / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.publish("--push", fail=True)
        self.assertEqual(self.origin("rev-parse", "main").decode().strip(), self.anchor)
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), self.anchor)
        prepared = self.git("for-each-ref", "--format=%(objectname)", "refs/yard/publications")
        self.assertEqual(len(prepared.splitlines()), 1)
        hook.unlink()
        # Model an acknowledged remote write whose response never reached
        # the local process. Its private index and working tree are untouched.
        self.git("push", "-q", "origin", prepared.strip().decode() + ":refs/heads/main")
        result = self.publish("--push")
        self.assertEqual(result["status"], "in-sync")
        self.assertEqual(result["commit"], prepared.strip().decode())
        self.assertEqual(self.git("rev-parse", "HEAD"), prepared)
        self.assertEqual(self.origin("rev-list", "--count", "main"), b"2\n")

    def test_moved_head_before_check_and_before_adoption(self):
        (self.writer / "source").write_text("one")
        self.send()
        first = self.incoming()
        (self.writer / "source").write_text("two")
        self.send()
        self.check(first, fail=True)
        self.dev("github", "import", "pr", "--pr", "12", fail=True)
        second = self.incoming("updated")
        self.check(second)
        (self.writer / "source").write_text("three")
        self.send()
        self.dev("adopt", "checked", fail=True)
        self.assertEqual(self.dev("current"), self.seed)
        self.assertEqual(self.dev("status", "pr")["candidate"], first["candidate"])

    def test_overlap_and_stale_yard_decision(self):
        (self.writer / "source").write_text("remote")
        self.send()
        proposal = self.incoming()
        self.dev("start", "local", "source")
        (self.runs / "local/work/source").write_text("local")
        self.dev("finish", "local")
        self.dev("adopt", "local")
        self.check(proposal, fail=True)
        conflict = self.dev("github", "import", "later", "--pr", "12", fail=True)
        self.assertIn(b"overlapping change", conflict.stderr)
        self.assertFalse((self.runs / "later").exists())
        self.assertTrue(json.loads(subprocess.check_output(
            [self.repo / "yard", "inspect", self.repo / ".yard", self.runs]))["complete"])
        self.assertEqual(self.dev("current")["attempt"], "local")

    def test_failing_submission_cannot_advance(self):
        (self.writer / "fail").touch()
        self.send()
        failure = self.check(self.incoming(), fail=True)
        self.assertEqual(json.loads(failure.stdout)["status"], "failed")
        self.dev("adopt", "checked", fail=True)
        self.assertEqual(self.dev("current"), self.seed)

    def test_unsupported_entries_do_not_create_attempts(self):
        self.dev("github", "import", "missing", "--pr", "1", fail=True)
        (self.writer / ".env").write_text("test fixture")
        self.send()
        self.dev("github", "import", "reserved", "--pr", "12", fail=True)
        (self.writer / ".env").unlink()
        (self.writer / "link").symlink_to("../elsewhere")
        self.send()
        self.dev("github", "import", "link", "--pr", "12", fail=True)
        (self.writer / "link").unlink()
        self.writer_git("add", "-A")
        self.writer_git("update-index", "--add", "--cacheinfo", f"160000,{self.anchor},nested")
        self.writer_git("commit", "-qm", "submodule")
        self.writer_git("push", "-q", "origin", "HEAD:refs/pull/12/head")
        self.dev("github", "import", "gitlink", "--pr", "12", fail=True)
        for name in ("missing", "reserved", "link", "gitlink"):
            self.assertFalse((self.runs / name).exists())
        self.assertEqual(self.dev("current"), self.seed)


if __name__ == "__main__":
    unittest.main()

"""Drive an external Git project through `./dev --project CONFIG`, entirely offline."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from private import AGE, KEYGEN, MARK, SECRET, fixture_key

PROJECT = Path(__file__).resolve().parents[1]
GIT_OPS = frozenset(("seed", "github", "patch", "verify-mirror", "adopt"))
README, MODULE, EXAMPLE, NESTED = b"hello\n", b"module\n", b"KEY=\n", b"NESTED=\n"
FILES = {"README": README, "pkg/mod.txt": MODULE, ".env.example": EXAMPLE,
         "nested/.env.example": NESTED, "tool.sh": b"#!/bin/sh\necho tool\n"}
DROP = object()
# Hermetic Git: no operator configuration, hooks or signing; a fixed identity.
ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
          for key, value in (("NAME", "Yard Test"), ("EMAIL", "yard@example.invalid"))}}


def sha(data):
    return hashlib.sha256(data).hexdigest()


class ExternalProject(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.origin, self.mirror = self.tmp / "origin.git", self.tmp / "mirror"
        self.runner, self.elsewhere = self.tmp / "runner", self.tmp / "elsewhere"
        self.check = self.tmp / "checks" / "check.sh"
        for directory in (self.runner, self.elsewhere, self.check.parent, self.tmp / "conf"):
            directory.mkdir()
        # Runs in each restored candidate; never sees scratch or earlier output.
        self.check.write_text("#!/bin/sh\nset -e\ntest -f README\ntest ! -e scratch\n: > scratch\n")
        self.check.chmod(0o755)
        self.git(self.tmp, "init", "--bare", "-q", "-b", "main", self.origin)
        self.git(self.tmp, "clone", "-q", self.origin, self.mirror)
        self.git(self.mirror, "symbolic-ref", "HEAD", "refs/heads/main")
        for name, data in FILES.items():
            (self.mirror / name).parent.mkdir(exist_ok=True)
            (self.mirror / name).write_bytes(data)
        (self.mirror / "tool.sh").chmod(0o755)
        (self.mirror / "d").mkdir()
        (self.mirror / "d/s").symlink_to("../pkg")  # parent-relative, stays inside
        self.anchor = self.send(self.mirror, "refs/heads/main")
        self.config = self.write_config(self.tmp / "conf/project.json")

    def git(self, cwd, *args):
        return subprocess.check_output(["git", *args], cwd=cwd)

    def head(self, repo, rev="HEAD"):
        return self.git(repo, "rev-parse", rev).decode().strip()

    def settings(self, **changes):
        values = {"type": "yard.project.v1", "mirror": "../mirror", "runner": "../runner",
                  "checks": ["../checks/check.sh"],
                  "templates": {".env.example": sha(EXAMPLE), "nested/.env.example": sha(NESTED)}}
        values.update(changes)
        return {key: value for key, value in values.items() if value is not DROP}

    def write_config(self, path, text=None, **changes):
        path.write_text(json.dumps(self.settings(**changes)) if text is None else text)
        return path

    def dev(self, *args, config=None, fail=False):
        """Run from an unrelated directory, as tests/dev.py does, Git only where needed."""
        env = {**os.environ, **({} if args[0] in GIT_OPS else {"PATH": ""})}
        command = [sys.executable, PROJECT / "dev", "--project", config or self.config, *args]
        result = subprocess.run(command, check=False, env=env, cwd=self.elsewhere,
                                capture_output=True, timeout=60)
        if fail:
            return self.assertGreater(result.returncode, 0, result)
        self.assertEqual(result.returncode, 0, result)
        return json.loads(result.stdout)

    def origin_tree(self, rev="main"):
        git = ["--git-dir", self.origin]
        rows = self.git(self.tmp, *git, "ls-tree", "-rz", rev).split(b"\0")[:-1]
        return {name.decode(): (head[:6].decode(), self.git(self.tmp, *git, "cat-file", "blob",
                                                             head.split()[2]))
                for head, name in (row.split(b"\t", 1) for row in rows)}

    def expected(self, **changes):
        tree = {name: ("100755" if name == "tool.sh" else "100644", data)
                for name, data in {**FILES, **changes}.items()}
        return {**tree, "d/s": ("120000", b"../pkg")}

    def send(self, writer, ref):
        self.git(writer, "add", "--all")
        self.git(writer, "commit", "-qm", "incoming")
        self.git(writer, "push", "-q", "origin", "HEAD:" + ref)
        return self.head(writer)

    def test_offer_with_templates_and_offline_checks(self):
        base = self.dev("seed")
        self.dev("start", "sender", "README")
        (self.runner / "runs/sender/work/README").write_text("edited\n")
        edit = self.dev("finish", "sender")
        self.check.rename(self.tmp / "offline")
        self.mirror.rename(self.tmp / "no mirror")
        self.dev("offer", "sender", self.runner / "message", fail=True)
        out = self.dev("offer", "sender", "message")
        self.assertNotIn(b".env", (self.elsewhere / "message").read_bytes())
        self.dev("receive", "news", "message", "--expect", out["id"])
        self.dev("review", "news", "--restore", self.runner / "review", fail=True)
        review = self.dev("review", "news", "--restore", "review")
        self.assertEqual((review["candidate"], review["base"]), (edit["candidate"], base["snapshot"]))
        self.assertEqual((self.elsewhere / "review/nested/.env.example").read_bytes(), NESTED)
        self.dev("check", "verify", "news", "--trust", review["candidate"], fail=True)
        self.assertFalse((self.runner / "runs/verify").exists())
        (self.tmp / "offline").rename(self.check)
        checked = self.dev("check", "verify", "news", "--trust", review["candidate"])
        self.assertEqual(self.dev("adopt", "verify")["snapshot"], checked["candidate"])
        self.assertTrue(self.dev("inspect")["complete"])

    def test_local_loop_review_publish_backup_and_restore(self):
        seed, runs = self.dev("seed"), self.runner / "runs"
        self.assertTrue((self.runner / "store").is_dir())
        self.assertEqual((self.dev("current"), self.dev("verify-mirror")), (seed, seed))
        self.dev("compiler", "save", self.mirror, fail=True)
        self.dev("compiler", "restore", self.tmp / "slop", fail=True)
        self.dev("start", "template", "nested/.env.example", fail=True)
        self.assertFalse((runs / "template").exists())
        self.assertTrue(self.dev("inspect")["complete"])
        self.dev("start", "edit", "README")
        work = runs / "edit/work"
        self.assertEqual((work / "README").read_bytes(), README)
        self.assertEqual(os.readlink(work / "d/s"), "../pkg")
        self.assertEqual((work / ".env.example").read_bytes(), EXAMPLE)
        (work / "README").write_text("edited\n")
        (work / "scratch").touch()
        self.dev("checkpoint", "edit")
        self.assertEqual(self.dev("finish", "edit")["status"], "passed")
        adopted = self.dev("adopt", "edit")
        self.assertEqual((self.mirror / "README").read_bytes(), README)

        plan = self.dev("github", "publish", "--message", "Edit README")
        self.assertEqual(plan["status"], "preview")
        self.assertEqual(self.head(self.origin, "main"), self.anchor)
        sent = self.dev("github", "publish", "--push", "--decision", plan["decision"],
                        "--message", plan["message"])
        self.assertEqual((sent["status"], sent["snapshot"]), ("published", adopted["snapshot"]))
        self.assertEqual(json.loads(subprocess.check_output(
            [sys.executable, PROJECT / "tests/t3code.py", self.mirror, "HEAD",
             self.runner / "store", sent["snapshot"]]
        ))["tree"], sent["tree"])
        self.assertEqual(self.origin_tree(), self.expected(README=b"edited\n"))
        self.assertEqual([self.head(self.origin, "main^"), self.head(self.origin, "main"),
                          self.head(self.mirror)], [self.anchor, sent["commit"], sent["commit"]])
        self.assertEqual(self.dev("verify-mirror")["snapshot"], adopted["snapshot"])
        writer = self.tmp / "contributor"
        self.git(self.tmp, "clone", "-q", self.origin, writer)
        (writer / "pkg/mod.txt").write_text("reviewed\n")
        tip = self.send(writer, "refs/pull/7/head")
        proposal = self.dev("github", "import", "pr", "--pr", "7")
        self.assertEqual((proposal["status"], proposal["checks"]), ("unverified", []))
        self.assertEqual((proposal["github"]["head"], proposal["github"]["merge_base"]),
                         (tip, sent["commit"]))
        self.dev("adopt", "pr", fail=True)
        self.dev("github", "check", "checked", "pr", "--trust", proposal["base"], fail=True)
        self.assertFalse((runs / "checked").exists())
        checked = self.dev("github", "check", "checked", "pr", "--trust", proposal["candidate"])
        self.assertEqual((checked["status"], checked["candidate"]),
                         ("passed", proposal["candidate"]))
        self.dev("adopt", "checked")
        second = self.dev("github", "publish", "--push")
        self.assertEqual([self.head(self.origin, "main^"), self.head(self.mirror)],
                         [sent["commit"], second["commit"]])
        self.assertEqual(self.origin_tree(),
                         self.expected(README=b"edited\n", **{"pkg/mod.txt": b"reviewed\n"}))
        self.assertEqual(self.dev("github", "publish", "--push")["status"], "in-sync")
        self.dev("start", "later", "README")
        (runs / "later/work/README").write_text("unfinished\n")
        checkpoint = self.dev("checkpoint", "later")["checkpoint"]
        before = self.dev("inspect")  # native report; no compiler pin is required
        self.assertEqual((before["complete"], before["snapshot"]), (True, second["snapshot"]))
        vault = self.tmp / "vault"
        self.dev("backup", vault, "--expect", "0" * 64, fail=True)
        self.assertFalse(vault.exists())  # stale generation: nothing copied
        saved = self.dev("backup", vault, "--expect", before["generation"])
        self.assertEqual(saved["generation"], before["generation"])
        dest = self.tmp / "second runner"
        subprocess.check_output([PROJECT / "yard", "restore-runner", vault,
                                 saved["generation"], dest], env={"PATH": ""})
        other = self.write_config(self.tmp / "conf/restored.json", runner=str(dest),
                                  mirror=str(self.mirror), checks=[str(self.check)])
        self.assertEqual(self.dev("inspect", config=other), before)
        resumed = self.dev("resume", "again", "later", config=other)
        self.assertEqual(resumed["resumed_from"], checkpoint)
        again = dest / "runs/again/work"
        self.assertEqual((again / "README").read_text(), "unfinished\n")
        (again / "README").write_text("continued\n")
        self.assertEqual(self.dev("finish", "again", config=other)["status"], "passed")
        self.assertEqual(self.dev("adopt", "again", config=other)["previous"], before["decision"])
        later = self.dev("backup", vault, config=other)
        self.assertNotEqual(later["generation"], saved["generation"])
        # The original runner and its unfinished task are untouched.
        self.assertEqual(self.dev("inspect"), before)
        self.assertEqual((runs / "later/work/README").read_text(), "unfinished\n")

    def test_unsafe_trees_are_refused_at_seed_and_import(self):
        cases = {
            "dotenv": lambda w: (w / ".env").write_text("SECRET=1\n"),
            "dotenv-variant": lambda w: (w / "nested/.env.local").write_text("SECRET=1\n"),
            "template-modified": lambda w: (w / ".env.example").write_text("KEY=secret\n"),
            "template-unapproved": lambda w: (w / "pkg/.env.example").write_bytes(EXAMPLE),
            "template-executable": lambda w: (w / ".env.example").chmod(0o755),
            "link-absolute": lambda w: (w / "pkg/abs").symlink_to("/etc/hosts"),
            "link-escape": lambda w: (w / "d/up").symlink_to("../../outside"),
            "link-climb": lambda w: (w / "d/mid").symlink_to("../d/../../x"),
        }
        current = self.dev("seed")
        writer = self.tmp / "contributor"
        self.git(self.tmp, "clone", "-q", self.origin, writer)
        for number, (name, mutate) in enumerate(cases.items(), start=20):
            with self.subTest(name):
                self.git(writer, "reset", "-q", "--hard", self.anchor)
                mutate(writer)
                self.send(writer, ref := f"refs/pull/{number}/head")
                self.dev("github", "import", name, "--pr", str(number), fail=True)
                # As the mirror's own HEAD the same commit cannot seed a runner either.
                self.assertFalse((self.runner / "runs" / name).exists())
                self.assertEqual(self.dev("current"), current)
                (self.tmp / f"runner-{name}").mkdir()
                config = self.write_config(self.tmp / f"conf/{name}.json",
                                           runner=f"../runner-{name}")
                self.git(self.mirror, "fetch", "-q", "origin", ref)
                self.git(self.mirror, "reset", "-q", "--hard", "FETCH_HEAD")
                try:
                    self.dev("seed", config=config, fail=True)
                finally:
                    self.git(self.mirror, "reset", "-q", "--hard", self.anchor)
                self.dev("current", config=config, fail=True)

    def test_malformed_config_and_missing_checks(self):
        inner = self.mirror / "inside.sh"
        inner.write_bytes(self.check.read_bytes())
        inner.chmod(0o755)
        (self.tmp / "checks/plain.sh").write_text("#!/bin/sh\n")
        duplicate = json.dumps(self.settings())[:-1] + ', "type": "yard.project.v1"}'
        cases = {
            "not-json": {"text": "{"}, "not-object": {"text": "[]"},
            "duplicate-key": {"text": duplicate}, "wrong-type": {"type": "yard.project.v2"},
            "extra-key": {"extra": True}, "no-mirror": {"mirror": DROP},
            "no-checks": {"checks": DROP}, "empty-checks": {"checks": []},
            "check-string": {"checks": "check.sh"}, "missing-runner": {"runner": "../absent"},
            "missing-check": {"checks": ["../checks/absent.sh"]},
            "plain-check": {"checks": ["../checks/plain.sh"]},
            "input-list": {"inputs": ["tool"]},
            "bad-input-name": {"inputs": {"invalid name": "tool"}},
            "input-under-mirror": {"inputs": {"tool": "../mirror/README"}},
            "input-under-runner": {"inputs": {"tool": "../runner/anything"}},
            "check-in-mirror": {"checks": ["../mirror/inside.sh"]},
            "runner-in-mirror": {"runner": "../mirror/runner"},
            "config-in-mirror": {"at": self.mirror / "project.json", "mirror": ".",
                                 "runner": "../runner", "checks": ["../checks/check.sh"]},
            "template-list": {"templates": [".env.example"]},
            "upper-digest": {"templates": {".env.example": sha(EXAMPLE).upper()}},
            "template-name": {"templates": {".env": sha(EXAMPLE)}},
            "empty-timeout": {"check_timeout_seconds": 0},
            "boolean-timeout": {"check_timeout_seconds": True},
            "excessive-timeout": {"check_timeout_seconds": 3601},
        }
        (self.mirror / "runner").mkdir()
        for name, change in cases.items():
            with self.subTest(name):
                path = change.pop("at", self.tmp / f"conf/{name}.json")
                self.dev("seed", config=self.write_config(path, **change), fail=True)
                self.assertEqual(list(self.runner.iterdir()), [])
                self.assertEqual(list((self.mirror / "runner").iterdir()), [])
        (self.mirror / "runner").rmdir()
        for leftover in ("inside.sh", "project.json"):
            (self.mirror / leftover).unlink()
        (stray := self.runner / "stray").write_text("not a runner\n")
        self.dev("seed", fail=True)  # neither empty nor a restored runner
        self.assertEqual(list(self.runner.iterdir()), [stray])
        stray.unlink()
        decision = self.dev("seed")
        self.dev("start", "task", "README")
        self.check.rename(self.check.with_name("moved.sh"))
        self.assertEqual(self.dev("current"), decision)
        self.assertTrue(self.dev("inspect")["complete"])
        self.dev("finish", "task", fail=True)
        self.check.with_name("moved.sh").rename(self.check)
        self.assertEqual(self.dev("finish", "task")["status"], "passed")
        self.check.write_text("#!/bin/sh\nexit 0\n")
        self.dev("adopt", "task", fail=True)
        self.assertEqual(self.dev("current"), decision)

    def test_project_inputs_and_local_evidence(self):
        rules = self.check.parent / "rules"
        rules.write_text("allowed\n")
        self.check.write_text('#!/bin/sh\nset -eu\nread -r mode < "$YARD_INPUT_POLICY"\ntest "$mode" = allowed\n')
        self.write_config(self.config, inputs={"POLICY": "../checks/rules"})
        self.dev("seed")
        self.dev("start", "edit", "README")
        moved = self.check.parent / "moved"
        moved.write_bytes(rules.read_bytes())
        self.write_config(self.config, inputs={"POLICY": "../checks/moved"})
        self.dev("finish", "edit", fail=True)
        self.assertEqual(self.dev("status", "edit")["status"], "working")
        self.write_config(self.config, inputs={"POLICY": "../checks/rules"})
        task = self.dev("finish", "edit")
        self.assertEqual(task["inputs"][0]["sha256"], sha(rules.read_bytes()))
        self.assertTrue(self.dev("evidence", "edit")["match"])
        self.write_config(self.config, inputs={"POLICY": "../checks/moved"})
        self.dev("adopt", "edit", fail=True)
        rules.unlink()
        fresh = self.dev("recheck", "relocated", "edit")
        self.assertEqual(fresh["status"], "passed")
        self.assertEqual(fresh["inputs"][0]["path"], str(moved))
        self.dev("adopt", "relocated")
        moved.unlink()
        self.dev("evidence", "relocated", fail=True)
        self.assertTrue(self.dev("inspect")["complete"])
        self.dev("start", "missing", "README", fail=True)
        self.assertFalse((self.runner / "runs/missing").exists())

    @unittest.skipUnless(AGE and KEYGEN, "install age to exercise personal profiles")
    def test_private_profile_offline_compose_and_source_rollback(self):
        private = self.tmp / "conf/personal.json"
        key = self.tmp / "device"
        (self.tmp / "recipients").write_bytes(fixture_key(key))
        disposable = self.mirror / ".env.local"
        disposable.write_bytes(SECRET)
        settings = {"type": "yard.private.v1", "vault": "../personal", "root": "../mirror",
                    "recipients": "../recipients", "identity": "../device", "files": [disposable.name],
                    "age": AGE}
        private.write_text(json.dumps(settings))

        def personal(*args, **kwargs):
            return self.dev("private", private, *args, **kwargs)

        seed = self.dev("seed")
        first = personal("save", "--expect", "empty")["version"]
        self.dev("start", "docs", "README")
        work = self.runner / "runs/docs/work"
        self.assertFalse((work / disposable.name).exists())
        (work / "README").write_text("a public change\n")
        self.dev("finish", "docs")
        adopted = self.dev("adopt", "docs")
        disposable.write_text("SYNTHETIC=changed\n")
        second = personal("save", "--expect", first)["version"]
        personal("save", "--expect", first, fail=True)
        self.assertEqual(personal("history")["versions"], [second, first])
        self.assertTrue(personal("verify", second, "--decrypt")["decrypted"])
        assembled = personal("restore", first, "view", "--with-current")
        self.assertEqual(assembled["snapshot"], adopted["snapshot"])
        self.assertEqual((self.elsewhere / "view" / disposable.name).read_bytes(), SECRET)
        self.assertEqual((self.elsewhere / "view/README").read_text(), "a public change\n")
        self.dev("undo", "back", "docs")
        self.assertEqual(self.dev("adopt", "back")["snapshot"], seed["snapshot"])
        self.assertEqual(personal("current")["version"], second)
        self.assertEqual(disposable.read_text(), "SYNTHETIC=changed\n")
        personal("restore", first, self.runner / "copy", fail=True)
        personal("transfer", second, self.mirror / "leak", fail=True)
        self.assertFalse((self.mirror / "leak").exists())
        personal("transfer", second, "replica")
        self.assertTrue((self.elsewhere / "replica" / MARK).is_dir())
        self.mirror.rename(self.tmp / "offline")
        self.check.unlink()
        before = self.dev("inspect")
        new = self.tmp / "new-device"
        (self.tmp / "recipients").write_bytes(fixture_key(new))
        private.write_text(json.dumps({**settings, "check_identity": "../new-device"}))
        personal("export", first, self.runner / "leak", fail=True)
        export = personal("export", first, "independent")
        current = personal("rekey", second)
        self.assertTrue(export["access_checked"] and current["access_checked"])
        self.assertEqual(export["count"], 1)
        self.assertEqual(current["count"], 3)
        self.assertEqual(before, self.dev("inspect"))
        key.unlink()
        private.write_text(json.dumps({**settings, "identity": "../new-device"}))
        personal("restore", current["version"], "new-view", "--with-current")
        self.assertEqual((self.elsewhere / "new-view" / disposable.name).read_text(), "SYNTHETIC=changed\n")
        private.write_text(json.dumps({**settings, "identity": "../new-device", "vault": "../elsewhere/independent"}))
        personal("restore", export["version"], "old-view")
        self.assertEqual((self.elsewhere / "old-view" / disposable.name).read_bytes(), SECRET)
        private.write_text(json.dumps({"type": "yard.private.v1", "vault": "../elsewhere/replica"}))
        self.assertFalse(personal("verify", second)["decrypted"])
        self.assertEqual(personal("current")["version"], second)
        personal("restore", first, "missing", fail=True)

    def test_private_profile_validation_without_any_local_keys(self):
        path = self.tmp / "conf/personal.json"
        good = {"type": "yard.private.v1", "vault": "../personal", "root": "../mirror",
                "recipients": "../recipients", "age": "/bin/true", "files": [".env"]}
        for changes in ({"files": []}, {"files": ".env"}, {"files": [".env"] * 2}, {"unknown": 1},
                        {"vault": "../mirror/vault"}, {"vault": "../runner/vault"},
                        {"age": "../mirror/tool"}, {"identity": "../runner/secret"},
                        {"check_identity": "../runner/secret"}, {"check_identity": "../mirror/secret"},
                        {"recipients": "../mirror/keys"}, {"identity": "../personal/keys"}):
            path.write_text(json.dumps({**good, **changes}))
            self.dev("private", path, "save", fail=True)
            self.assertFalse((self.tmp / "personal").exists())
        path.write_text('{"type":"yard.private.v1","vault":"../personal","vault":"../other"}')
        self.dev("private", path, "save", fail=True)
        self.assertFalse((self.tmp / "other").exists())

    def test_checker_deadline_and_offline_recovery(self):
        self.write_config(self.config, check_timeout_seconds=1)
        self.check.write_text("#!/bin/sh\nexec /bin/sleep 12\n")
        seed = self.dev("seed")
        self.dev("start", "slow", "README")
        self.dev("finish", "slow", fail=True)
        task = self.dev("status", "slow")
        self.assertEqual(task["status"], "unverified")
        self.assertEqual(task["checks"][0]["result"], "interrupted")
        self.dev("adopt", "slow", fail=True)
        self.check.unlink()
        self.mirror.rename(self.tmp / "unavailable")
        self.assertEqual(self.dev("current"), seed)
        report = self.dev("inspect")
        self.assertTrue(report["complete"])
        archive = self.tmp / "vault"
        saved = self.dev("backup", archive)
        self.assertEqual(saved["generation"], report["generation"])
        dest = self.tmp / "shared"
        plan = self.dev("backup", dest, "--dry-run", "--incremental")
        self.assertFalse(dest.exists())
        copied = self.dev("backup", dest, "--incremental")
        self.assertEqual((copied["generation"], copied["copied_bytes"]),
                         (report["generation"], plan["missing_bytes"]))
        self.assertEqual(self.dev("backup", dest, "--incremental")["copied_bytes"], 0)
        self.write_config(self.config, runner=str(archive / saved["generation"]))
        self.dev("current", fail=True)  # never run directly from an archive


if __name__ == "__main__":
    unittest.main()

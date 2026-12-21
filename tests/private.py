"""Exercise encrypted private history with fresh identities and synthetic data."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
YARD = ROOT / "yard"
AGE, KEYGEN = (shutil.which(command) for command in ("age", "age-keygen"))
SECRET = b"TEST_ONLY=yard-synthetic-configuration-73bf81\n"
NESTED = "nested/.env.only-on-personal-devices"
MARK = ".yard-private-v1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def fixture_key(where):
    subprocess.run([KEYGEN, "-o", where], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return subprocess.check_output([KEYGEN, "-y", where])


@unittest.skipUnless(AGE and KEYGEN, "run make check-private with age and age-keygen installed")
class Private(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name)
        self.tree = self.site / "project"
        (self.tree / "nested").mkdir(parents=True)
        self.key, self.other = self.site / "first.key", self.site / "second.key"
        self.recipients = self.site / "recipients"
        self.public = fixture_key(self.key)
        self.friend = fixture_key(self.other)
        self.recipients.write_bytes(self.public)
        self.vault = self.site / "private vault"
        self.store, self.runs = self.site / "store", self.site / "runner"
        (self.tree / "nested/code").write_text("application\n")
        self.base = self.cli("save", self.store, self.tree).decode().strip()
        self.cli("seed", self.store, self.runs, self.base)
        (self.tree / ".env").write_bytes(SECRET)
        (self.tree / NESTED).write_bytes(b"abc\0\xff\n")
        self.files = ("--file", NESTED, "--file", ".env")
        self.encrypt = ("--age", AGE, "--recipients", self.recipients)
        self.decrypt = ("--identity", self.key, "--age", AGE)

    def cli(self, *args, fail=False, **kwargs):
        result = subprocess.run([YARD, *args], cwd=self.site, env={"PATH": ""}, timeout=15,
                                capture_output=True, **kwargs)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        if fail:
            self.assertEqual(result.returncode, 1, result)
            self.assertTrue(result.stderr)
            self.assertEqual(result.stdout, b"")
        else:
            self.assertEqual((result.returncode, result.stderr), (0, b""), result)
        return result.stdout

    def private(self, op, *args, vault=None, **kw):
        data = self.cli("private", op, vault or self.vault, *args, **kw)
        if data:
            self.assertNotIn(NESTED.encode(), data)
            obj = json.loads(data)
            self.assertEqual(obj["type"], "private.v1")
            return obj

    def save(self, previous="empty", **kwargs):
        return self.private("save", self.tree, *self.files, *self.encrypt,
                            "--expect", previous, **kwargs)

    def blob(self, version, vault=None):
        return (vault or self.vault) / MARK / "blobs" / version

    def test_two_devices_rotation_and_independent_source(self):
        before = self.cli("inspect", self.store, self.runs)
        original = fingerprint(self.store)
        self.recipients.write_bytes(self.public + self.friend)
        a = self.save()["version"]
        target = self.site / "other vault"
        self.assertEqual(self.private("transfer", a, target)["added"], 1)
        # Remove one recipient for future revisions. Every version is a full
        # configuration, independent of access to older envelope contents.
        self.recipients.write_bytes(self.friend)
        (self.tree / ".env").write_bytes(b"revised\n")
        b = self.save(a)["version"]
        self.assertNotEqual(a, b)
        self.save(a, fail=True)
        self.assertEqual(self.private("history")["versions"], [b, a])
        self.assertEqual(self.private("current")["version"], b)
        self.assertFalse(self.private("verify", b)["decrypted"])
        self.private("verify", b, *self.decrypt, fail=True)
        second = ["--identity", self.other, "--age", AGE]
        self.assertTrue(self.private("verify", b, *second)["decrypted"])
        self.assertEqual(self.private("transfer", b, target)["added"], 1)
        self.assertEqual(self.private("transfer", b, target)["added"], 0)
        self.private("transfer", a, target, fail=True)
        self.assertEqual(self.private("current", vault=target)["version"], b)
        self.assertEqual(fingerprint(self.store), original)
        self.assertEqual(self.cli("inspect", self.store, self.runs), before)
        self.cli("save", self.store, self.tree, fail=True)
        result = self.site / "plain public"
        self.cli("restore", self.store, self.base, result)
        self.assertEqual(set(fingerprint(result)), {Path("nested/code")})
        for path, data in fingerprint(target).items():
            for forbidden in (NESTED.encode(), b".env", SECRET, sha(SECRET).encode(),
                              self.base.encode(), self.key.read_bytes()):
                self.assertNotIn(forbidden, data)
            if path.name in (a, b):
                self.assertEqual(sha(data), path.name)
                self.assertIn(b"age-encryption.org/v1\n", data)
                self.assertNotEqual(self.blob(path.name).stat().st_ino, (target/path).stat().st_ino)
        expected = fingerprint(self.tree)
        shutil.rmtree(self.tree)
        shutil.rmtree(self.vault)
        self.recipients.unlink()
        restored = self.site / "combined"
        self.private("restore", b, restored, *second, "--with", self.store, self.base, vault=target)
        self.assertEqual(fingerprint(restored), expected)
        self.assertEqual(stat.S_IMODE(restored.stat().st_mode), 0o700)
        for name in (NESTED, ".env"):
            self.assertEqual(stat.S_IMODE((restored/name).stat().st_mode), 0o600)
        old = self.site / "historical"
        self.private("restore", a, old, *self.decrypt, vault=target)
        self.assertEqual(fingerprint(old), {Path(".env"): SECRET, Path(NESTED): b"abc\0\xff\n"})

    def test_wrong_key_corrupt_ancestor_and_no_overwrite(self):
        a = self.save()["version"]
        b = self.save(a)["version"]
        self.assertNotEqual(a, b)
        dest = self.site / "out"
        self.private("restore", b, dest, "--identity", self.other, "--age", AGE, fail=True)
        self.assertFalse(dest.exists())
        self.key.chmod(0o644)
        self.private("restore", b, dest, *self.decrypt, fail=True)
        self.key.chmod(0o600)
        self.assertFalse(dest.exists())
        for path in [self.tree, self.recipients, self.site / "dangling", self.vault / "bad"]:
            if path.name == "dangling":
                path.symlink_to("absent")
            self.private("restore", b, path, *self.decrypt, fail=True)
        self.assertEqual((self.tree / ".env").read_bytes(), SECRET)
        self.assertEqual(self.recipients.read_bytes(), self.public)
        self.assertTrue((self.site / "dangling").is_symlink())
        self.assertFalse((self.vault / "bad").exists())
        # A valid newer envelope cannot hide corrupt or missing history.
        old = self.blob(a)
        old.chmod(0o600)
        old.write_bytes(old.read_bytes()[:-1])
        self.private("restore", a, dest, *self.decrypt, fail=True)
        self.private("verify", b, fail=True)
        self.private("current", fail=True)
        self.private("transfer", b, self.site / "copy", fail=True)
        self.save(b, fail=True)
        self.assertEqual((self.vault / MARK / "state").read_text(), b + "\n")
        self.assertFalse(dest.exists())
        self.assertFalse((self.site / "copy").exists())
        # Independent recovery uses the trusted ID, even with both the
        # pointer and the earlier ciphertext damaged.
        (self.vault / MARK / "state").write_bytes(b"lost")
        self.private("current", fail=True)
        (self.vault / MARK / "state").unlink()
        self.save(fail=True)
        self.assertFalse((self.vault / MARK / "state").exists())
        self.assertEqual(self.private("restore", b, dest, *self.decrypt)["count"], 1)
        self.assertEqual((dest / ".env").read_bytes(), SECRET)

    def test_paths_and_bad_recipients(self):
        (self.tree / "ordinary").write_bytes(b"plain")
        (self.tree / ".env.example").write_bytes(b"template")
        (self.tree / "alias").symlink_to("nested")
        (self.tree / ".env.link").symlink_to(".env")
        os.mkfifo(self.tree / ".env.pipe")
        (self.tree / ".env.executable").write_bytes(b"#!/bin/sh\n")
        (self.tree / ".env.executable").chmod(0o755)
        (self.tree / ".env.big").write_bytes(b"X" * (512*1024))
        os.link(self.tree / "ordinary", self.tree / ".env.hard")
        for path in ["ordinary", ".env.example", ".env.hard", ".env.link", ".env.pipe",
                     "alias/.env.only-on-personal-devices", ".env.big", ".env.executable",
                     "/.env", "../.env", "./.env", "nested/../.env", ".env.missing"]:
            with self.subTest(path=path):
                self.private("save", self.tree, "--file", path, *self.encrypt, fail=True)
        self.private("save", self.tree, *self.files, *self.files, *self.encrypt, fail=True)
        self.private("save", self.tree, "--file", ".env", "--age", "/bin/true",
                     "--recipients", self.recipients, fail=True)
        self.recipients.write_bytes(b"bad recipient\n")
        self.save(fail=True)
        self.assertIsNone(self.private("current")["version"])
        self.assertEqual(list((self.vault / MARK / "blobs").iterdir()), [])
        self.recipients.write_bytes(self.public)
        self.save(vault=self.tree / "nested/vault", fail=True)
        self.assertFalse((self.tree / "nested/vault").exists())
        self.save(vault=self.store, fail=True)
        self.save(vault=self.runs, fail=True)
        self.save(vault=self.vault / "nested-vault", fail=True)
        self.cli("save", self.store, self.vault, fail=True)
        (self.site / "other").mkdir()
        self.cli("save", self.vault, self.site / "other", fail=True)
        self.cli("save", self.vault / MARK, self.site / "other", fail=True)
        self.cli("restore", self.store, self.base, self.vault / "source", fail=True)
        self.cli("backup", self.store, self.runs, self.vault, fail=True)
        self.cli("backup", self.store, self.runs, self.vault, "--incremental", fail=True)
        self.assertEqual(self.save()["count"], 1)

    def test_concurrent_save_and_diverging_histories(self):
        a = self.save()["version"]
        dest = self.site / "peer"
        self.private("transfer", a, dest)
        command = [YARD, "private", "save", self.vault, self.tree, *self.files, *self.encrypt, "--expect", a]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: subprocess.run(command, capture_output=True, timeout=15),
                                    range(4)))
        self.assertEqual(sorted(p.returncode for p in results), [0, 1, 1, 1])
        b = next(json.loads(p.stdout)["version"] for p in results if p.returncode == 0)
        self.assertEqual(self.private("history")["versions"], [b, a])
        self.assertTrue(all(not p.stdout for p in results if p.returncode))
        c = self.save(a, vault=dest)["version"]
        self.assertNotEqual(b, c)
        first, second = fingerprint(self.vault), fingerprint(dest)
        self.private("transfer", b, dest, fail=True)
        self.private("transfer", c, self.vault, vault=dest, fail=True)
        self.assertEqual((fingerprint(self.vault), fingerprint(dest)), (first, second))

    def test_partial_decryption_or_invalid_archive_exposes_nothing(self):
        a = self.save()["version"]
        original = self.blob(a).read_bytes()
        prefix = b"yard-private-v1\n-\n"
        self.assertTrue(original.startswith(prefix))
        where = self.site / "restored"

        def invalid(data):
            name = sha(data)
            self.blob(name).write_bytes(data)
            self.private("restore", name, where, *self.decrypt, fail=True)
            self.assertFalse(where.exists())
            self.assertFalse(list(self.site.glob(".yard-restore-*")))

        # Even a matching outer digest is insufficient if decryption
        # produced just an initial prefix of a longer age stream.
        (self.tree / ".env").write_bytes(SECRET * 3500)
        big = self.save(a)["version"]
        invalid(self.blob(big).read_bytes()[:-8])
        invalid(b"yard-private-v1\n" + a.encode() + b"\n" + original[len(prefix):])
        header = b"yard-config-v1\n-\n"
        good = b".env\0" + b"1\0x"
        for row in [b"", b".env", b".env\0-1\0", b".env\0" + b"02\0xx", b".env\0" + b"3\0xy",
                    good * 2, b"../" + good, b"/" + good, b"../.git/" + good, b".git/" + good,
                    b"src/../" + good, b"ordinary\0" + b"0\0", b".env.example\0" + b"0\0"]:
            encrypted = subprocess.check_output([AGE, "-e", "-R", self.recipients], input=header+row)
            invalid(prefix+encrypted)

    def test_restore_refuses_link_parent_and_source_damage(self):
        a = self.save()["version"]
        source = self.site / "symlinked"
        source.mkdir()
        (source / "target").mkdir()
        (source / "nested").symlink_to("target")
        linked = self.cli("save", self.store, source).decode().strip()
        dest = self.site / "cannot publish"
        self.private("restore", a, dest, *self.decrypt, "--with", self.store, linked, fail=True)
        self.private("restore", a, dest, *self.decrypt, "--with", self.store, "0"*64, fail=True)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.site.glob(".yard-restore-*")))
        self.assertEqual(list((source / "target").iterdir()), [])

    def test_distinct_keys_arbitrary_paths_and_partial_copy(self):
        odd = self.tree / os.fsdecode(b".env.test\n\xfe")
        odd.write_bytes(b"")
        a = self.private("save", self.tree, "--file", odd.name, *self.encrypt)["version"]
        other = self.site / "elsewhere"
        self.private("transfer", a, other)
        self.private("restore", a, self.site / "out", *self.decrypt)
        self.assertEqual((self.site / "out" / odd.name).read_bytes(), b"")
        b = self.save(a)["version"]
        # A partial transfer can be retried with the root unchanged.
        shutil.copyfile(self.blob(b), self.blob(b, other))
        self.assertEqual(self.private("current", vault=other)["version"], a)
        self.private("transfer", b, other)
        self.assertEqual(self.private("history", vault=other)["versions"], [b, a])
        # A bad reused object cannot be replaced or blessed on retry.
        self.blob(b, other).write_bytes(b"corrupt")
        self.private("transfer", b, other, fail=True)
        self.assertEqual(self.blob(b, other).read_bytes(), b"corrupt")


if __name__ == "__main__":
    unittest.main()

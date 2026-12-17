"""Full-tree Git transport for the optional Yard project driver."""

import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REMOTE = "origin"


def git(*args, cwd=ROOT, data=None, ok=(0,), index=None, output=subprocess.PIPE):
    env = os.environ.copy()
    # Neither a caller's alternate index nor a parent checkout of TMPDIR
    # should redirect the mirror or the disposable patch rehearsal.
    for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(name, None)
    if cwd != ROOT:
        env["GIT_CEILING_DIRECTORIES"] = str(Path(cwd).parent)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    result = subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=cwd, input=data,
        stdout=output, env=env, check=False,
    )
    if result.returncode not in ok:
        raise SystemExit(f"dev: git {args[0]} failed")
    return result.stdout


def oid(raw):
    value = raw.strip().decode("ascii")
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value):
        raise SystemExit("dev: expected one full Git object ID")
    return value


def head():
    if not (ROOT / ".git").exists():
        raise SystemExit("dev: run the Git adapter in the mirror checkout")
    return oid(git("rev-parse", "--verify", "HEAD"))


def branch_ref(name):
    ref = "refs/heads/" + name
    git("check-ref-format", ref)
    return ref


def endpoint(*, writing=False):
    # Keep remote URLs (which may include user info) out of private receipts.
    urls = git("remote", "get-url", "--all", REMOTE).splitlines()
    if len(urls) != 1 or (writing and
            git("remote", "get-url", "--push", "--all", REMOTE).splitlines() != urls):
        raise SystemExit("dev: expected one origin with the same fetch and push destination")
    return hashlib.sha256(urls[0]).hexdigest()


def remote_tip(ref):
    rows = git("ls-remote", "--refs", REMOTE, ref).splitlines()
    for row in rows:
        value, name = row.split(b"\t", 1)
        if name == os.fsencode(ref):
            return oid(value)
    return None


def fetch(commit):
    # No checkout, ref updates, tags, submodules or FETCH_HEAD. GitHub PR
    # heads are resolved at origin, including submissions from forks.
    git("-c", "fetch.fsckObjects=true", "fetch", "--quiet", "--no-tags",
        "--no-write-fetch-head", "--no-recurse-submodules", "--no-prune",
        "--refmap=", REMOTE, commit)
    if git("cat-file", "-t", commit) != b"commit\n":
        raise SystemExit("dev: expected a commit at the source ref")


def common_base(anchor, tip):
    bases = git("merge-base", "--all", anchor, tip, ok=(0, 1)).splitlines()
    if len(bases) != 1:
        raise SystemExit("dev: need one common Git base, check checkout depth and ancestry")
    return oid(bases[0])


def read_tree(tree, revision):
    """Materialize exact committed bytes without checkout filters or hooks."""
    tree.mkdir()
    entries = git("ls-tree", "-rtz", "--full-tree", revision)
    directories = {b""}
    reserved = {b".git", b".yard", b".yard-runs", b".env", b".yard-runs-v1", b".yard-attempt-v1"}
    for entry in entries.split(b"\0")[:-1]:
        header, name = entry.split(b"\t", 1)
        mode, kind, blob = header.split()
        parent, _, leaf = name.rpartition(b"/")
        if (name.startswith(b"/") or parent not in directories or leaf in (b"", b".", b"..")
                or leaf in reserved or leaf.startswith(b".env.")):
            raise SystemExit(f"dev: reserved or invalid Git path {name!r}")
        target = tree / os.fsdecode(name)
        if (mode, kind) == (b"040000", b"tree"):
            target.mkdir()
            directories.add(name)
        elif kind == b"blob" and mode in (b"100644", b"100755"):
            with target.open("xb") as stream:
                git("cat-file", "blob", blob, output=stream)
            target.chmod(0o755 if mode == b"100755" else 0o644)
        elif (mode, kind) == (b"120000", b"blob"):
            content = git("cat-file", "blob", blob)
            if not content or content.startswith(b"/") or b".." in content.split(b"/") or b"\0" in content:
                raise SystemExit(f"dev: unsupported symlink at {name!r}")
            target.symlink_to(os.fsdecode(content))
        else:
            raise SystemExit(f"dev: unsupported Git entry {name!r}")


def diff(tmp, *, binary):
    return git("diff", "--no-index", *(["--binary"] if binary else []),
               "--no-prefix", "--no-renames", "--no-ext-diff", "--no-textconv",
               "--no-color", "--", "a", "b", cwd=tmp, ok=(0, 1))


def clean():
    git("diff", "--quiet", "HEAD", "--")
    git("diff", "--cached", "--quiet", "HEAD", "--")


def projection_tree(anchor, patch):
    """Apply to a private index, leaving tracked files and the real index alone."""
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        git("read-tree", anchor, index=index)
        if patch:
            git("apply", "--cached", "--binary", "--whitespace=nowarn", "-", index=index, data=patch)
        return oid(git("write-tree", index=index))


def tree_of(commit):
    return oid(git("rev-parse", "--verify", commit + "^{tree}"))


def local_branch():
    value = git("symbolic-ref", "--quiet", "HEAD", ok=(0, 1)).strip()
    if not value.startswith(b"refs/heads/"):
        raise SystemExit("dev: publish from an attached mirror branch")
    return os.fsdecode(value)


class Publication:
    """A single verified child of a pinned, authorized Git tip."""

    def __init__(self, branch):
        self.anchor = head()
        clean()
        self.endpoint = endpoint(writing=True)
        self.local = local_branch()
        self.ref = branch_ref(branch) if branch is not None else self.local
        self.tip = remote_tip(self.ref)
        key = hashlib.sha256(os.fsencode(self.ref)).hexdigest()
        self.receipts = f"refs/yard/publications/{self.endpoint}/{key}"
        if self.tip is None:
            if self.ref == self.local or remote_tip(self.local) != self.anchor:
                raise SystemExit("dev: creating a branch requires a published local base")
        elif self.tip != self.anchor:
            fetch(self.tip)
            if common_base(self.anchor, self.tip) != self.anchor:
                raise SystemExit("dev: origin and the local mirror diverged")
        self.parent = self.tip or self.anchor

    def known(self):
        if self.parent == self.anchor:
            return True
        # A previous push may have succeeded without a reply. Only recognize
        # an exact object we prepared for this destination.
        entries = git("for-each-ref", "--format=%(objectname)", self.receipts + "/")
        return self.parent.encode() in entries.splitlines()

    def unchanged(self):
        clean()
        if (head() != self.anchor or local_branch() != self.local
                or endpoint(writing=True) != self.endpoint or remote_tip(self.ref) != self.tip):
            raise SystemExit("dev: publication target moved, preview again")

    def commit(self, tree, snapshot, subject):
        message = f"{subject}\n\nYard-Snapshot: {snapshot}\n".encode()
        signing = git("config", "--type=bool", "--get", "commit.gpgSign", ok=(0, 1)).strip() == b"true"
        key = hashlib.sha256(f"{self.parent}/{tree}/{signing}/".encode() + message).hexdigest()
        receipt = f"{self.receipts}/{key}"
        stored = git("rev-parse", "--quiet", "--verify", receipt, ok=(0, 1))
        if stored:
            commit = oid(stored)
        else:
            flags = ["-S"] if signing else []
            commit = oid(git("commit-tree", tree, "-p", self.parent, *flags, data=message))
        parents = git("show", "-s", "--format=%P", commit).split()
        body = git("cat-file", "commit", commit).split(b"\n\n", 1)[1]
        if parents != [self.parent.encode()] or tree_of(commit) != tree or body != message:
            raise SystemExit("dev: prepared Git commit does not match the publication")
        if signing:
            git("verify-commit", commit)
        if not stored:
            git("update-ref", receipt, commit, "")
        return commit

    def send(self, tree, snapshot, subject):
        commit = self.parent if tree == tree_of(self.parent) else self.commit(tree, snapshot, subject)
        self.unchanged()
        if self.tip != commit:
            # An exact lease handles deletion, recreation and races. Every
            # update above is one direct child of the observed tip.
            git("-c", "remote.origin.mirror=false", "push", "--porcelain",
                "--no-follow-tags", "--recurse-submodules=no",
                f"--force-with-lease={self.ref}:{self.tip or ''}",
                REMOTE, f"{commit}:{self.ref}")
        if remote_tip(self.ref) != commit:
            raise SystemExit("dev: origin did not confirm the prepared commit, inspect and retry")
        if self.ref == self.local:
            self.fast_forward(commit)
        return commit

    def fast_forward(self, commit):
        clean()
        if head() != self.anchor or local_branch() != self.local:
            raise SystemExit("dev: local mirror moved, inspect origin and retry")
        if commit != self.anchor:
            git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", commit)
        if head() != commit:
            raise SystemExit("dev: local mirror did not reach the published commit")

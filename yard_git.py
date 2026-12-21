"""Full-tree Git transport for the optional Yard project driver."""

import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REMOTE = "origin"


# Inherited variables that could redirect which repository, index, objects,
# refs or history a command sees. Configuration variables are kept: they are
# the operator's choice (credentials, signing) for the mirror.
SCRUBBED = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_NAMESPACE", "GIT_QUARANTINE_PATH", "GIT_SHALLOW_FILE",
            "GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE", "GIT_PREFIX",
            "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM")


def configure(root):
    """Point every later Git command at the mirror checkout in root."""
    global ROOT
    if not isinstance(root, Path) or not root.is_absolute() or "\0" in str(root):
        raise SystemExit("dev: the Git mirror must be an absolute path")
    ROOT = root


def environment(cwd, index=None):
    env = os.environ.copy()
    # Neither a caller's alternate index nor a parent checkout of the mirror
    # or of TMPDIR should redirect the mirror or the disposable patch rehearsal.
    for name in SCRUBBED:
        env.pop(name, None)
    env["GIT_CEILING_DIRECTORIES"] = os.fspath(Path(cwd).parent)
    if index is not None:
        env["GIT_INDEX_FILE"] = os.fspath(index)
    return env


def git(*args, cwd=None, data=None, ok=(0,), index=None, output=subprocess.PIPE):
    cwd = ROOT if cwd is None else cwd
    result = subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=cwd, input=data,
        stdout=output, env=environment(cwd, index), check=False,
    )
    if result.returncode not in ok:
        raise SystemExit(f"dev: git {args[0]} failed")
    return result.stdout


def spawn(*args, stdin=subprocess.DEVNULL):
    return subprocess.Popen(
        ["git", "--no-replace-objects", *args], cwd=ROOT, stdin=stdin,
        stdout=subprocess.PIPE, env=environment(ROOT),
    )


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


RESERVED = {b".git", b".yard", b".yard-runs", b".env", b".yard-runs-v1", b".yard-attempt-v1",
            b".yard-private-v1"}
TEMPLATE = b".env.example"
CHUNK = 1 << 20
LONGEST_ENTRY = 1 << 16
LONGEST_LINK = 4096
OBJECT_ID = rb"[0-9a-f]{40}(?:[0-9a-f]{24})?"


def reserved(leaf):
    return leaf in RESERVED or leaf.startswith(b".env.")


def approved(templates):
    """Check {raw relative path: sha256 hex} for exact .env.example paths."""
    result = {}
    for name, digest in (templates or {}).items():
        parts = name.split(b"/") if isinstance(name, bytes) else []
        if (not parts or parts[-1] != TEMPLATE or b"\0" in name
                or any(part in (b"", b".", b"..") or reserved(part) for part in parts[:-1])
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise SystemExit(f"dev: invalid environment template {name!r}")
        result[name] = digest
    return result


def safe_link(name, content):
    """Relative targets that cannot leave the tree, even through other links."""
    if not content or content.startswith(b"/") or b"\0" in content:
        return False
    parts = content.split(b"/")
    ups = 0
    while ups < len(parts) and parts[ups] == b"..":
        ups += 1
    return ups <= name.count(b"/") and b".." not in parts[ups:]


def entries(process):
    """Yield NUL-terminated ls-tree records without holding the whole listing."""
    pending = b""
    while chunk := process.stdout.read1(CHUNK):
        pending += chunk
        *records, pending = pending.split(b"\0")
        yield from records
        if len(pending) > LONGEST_ENTRY:
            raise SystemExit("dev: Git tree entry is too long")
    if pending:
        raise SystemExit("dev: truncated Git tree listing")


class Objects:
    """One `git cat-file --batch` for every blob of a tree: raw bytes, no filters."""

    def __init__(self):
        self.process = spawn("cat-file", "--batch", stdin=subprocess.PIPE)

    def open(self, blob):
        self.process.stdin.write(blob + b"\n")
        self.process.stdin.flush()
        header = self.process.stdout.readline(256)
        found = re.fullmatch(rb"(" + OBJECT_ID + rb") blob (0|[1-9][0-9]{0,18})\n", header)
        if not found or found[1] != blob:
            raise SystemExit(f"dev: Git did not return blob {blob.decode()}")
        return int(found[2])

    def chunks(self, size):
        while size:
            chunk = self.process.stdout.read(min(size, CHUNK))
            if not chunk:
                raise SystemExit("dev: truncated Git object stream")
            size -= len(chunk)
            yield chunk
        if self.process.stdout.read(1) != b"\n":
            raise SystemExit("dev: malformed Git object stream")

    def close(self):
        self.process.stdin.close()
        if self.process.stdout.read(1) or self.process.wait() != 0:
            raise SystemExit("dev: git cat-file failed")


def finish(process):
    if process.poll() is None:
        process.kill()
    process.wait()
    for stream in (process.stdin, process.stdout):
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except OSError:
                pass


def read_tree(tree, revision, templates=None):
    """Materialize exact committed bytes without checkout filters or hooks.

    templates maps exact raw relative paths of .env.example files to the
    lowercase SHA-256 of their approved contents; every other .env name is
    refused. Nothing is followed: links are created, never resolved.
    """
    templates = approved(templates)
    if not isinstance(revision, str) or not revision or revision.startswith("-"):
        raise SystemExit("dev: invalid Git revision")
    tree.mkdir()
    listing = spawn("ls-tree", "-rtz", "--full-tree", revision)
    objects = None
    try:
        objects = Objects()
        directories = {b""}
        for entry in entries(listing):
            materialize(tree, entry, directories, templates, objects)
        if listing.wait() != 0:
            raise SystemExit("dev: git ls-tree failed")
        objects.close()
    finally:
        finish(listing)
        if objects is not None:
            finish(objects.process)


def materialize(tree, entry, directories, templates, objects):
    header, tab, name = entry.partition(b"\t")
    fields = header.split(b" ")
    if not tab or len(fields) != 3 or not re.fullmatch(OBJECT_ID, fields[2]):
        raise SystemExit("dev: malformed Git tree listing")
    mode, kind, blob = fields
    parent, _, leaf = name.rpartition(b"/")
    template = name in templates
    if (name.startswith(b"/") or parent not in directories or leaf in (b"", b".", b"..")
            or (reserved(leaf) and not template)):
        raise SystemExit(f"dev: reserved or invalid Git path {name!r}")
    if template and (mode, kind) != (b"100644", b"blob"):
        raise SystemExit(f"dev: environment template {name!r} must be a regular file")
    target = os.fsdecode(tree / os.fsdecode(name))
    if (mode, kind) == (b"040000", b"tree"):
        os.mkdir(target)
        directories.add(name)
    elif kind == b"blob" and mode in (b"100644", b"100755"):
        size = objects.open(blob)
        digest = hashlib.sha256() if template else None
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(target, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            for chunk in objects.chunks(size):
                if digest is not None:
                    digest.update(chunk)
                stream.write(chunk)
            os.fchmod(stream.fileno(), 0o755 if mode == b"100755" else 0o644)
        if template and digest.hexdigest() != templates[name]:
            raise SystemExit(f"dev: environment template {name!r} is not the approved version")
    elif (mode, kind) == (b"120000", b"blob"):
        size = objects.open(blob)
        if size > LONGEST_LINK:
            raise SystemExit(f"dev: unsupported symlink at {name!r}")
        content = b"".join(objects.chunks(size))
        if not safe_link(name, content):
            raise SystemExit(f"dev: unsupported symlink at {name!r}")
        os.symlink(content, os.fsencode(target))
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

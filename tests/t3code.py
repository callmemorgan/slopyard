"""Compare a standalone restore of a large Yard snapshot with an exact Git tree."""

import argparse
import hashlib
import json
import os
import stat
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

READER = Path(__file__).resolve().parents[1] / "yard-recover"


def git(repo, *args):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
    return subprocess.check_output(["git", "--no-replace-objects", "-C", repo, *args], env=env)


def files(repo, revision):
    for row in git(repo, "ls-tree", "--full-tree", "-rtz", revision).split(b"\0")[:-1]:
        header, name = row.split(b"\t", 1)
        mode, kind, oid = header.split()
        if kind == b"tree":
            yield name, (b"040000", None)
        elif kind == b"blob":
            yield name, (mode, oid)
        else:
            raise SystemExit(f"unsupported tree entry at {name!r}")


def identity(path, algorithm):
    mode = os.lstat(path).st_mode
    if stat.S_ISDIR(mode):
        return b"040000", None
    if stat.S_ISLNK(mode):
        kind = b"120000"
        raw = os.readlink(path)
    elif stat.S_ISREG(mode):
        kind = b"100755" if mode & 0o111 else b"100644"
        with open(path, "rb") as stream:
            raw = stream.read()
    else:
        raise SystemExit("unexpected object in restore")
    # Git and Yard use different object encodings. Compare against the
    # original Git blob ID, including the exact raw link target bytes.
    h = hashlib.new(algorithm, b"blob %d\0" % len(raw))
    h.update(raw)
    return kind, h.hexdigest().encode()


def compare(repo, revision, store, snapshot):
    commit = git(repo, "rev-parse", "--verify", "--end-of-options",
                 revision + "^{commit}").strip().decode()
    algorithm = git(repo, "rev-parse", "--show-object-format").strip().decode()
    wanted = dict(files(repo, commit))
    counts = Counter()
    with tempfile.TemporaryDirectory() as directory:
        root = os.fsencode(Path(directory) / "recovered")
        subprocess.check_output([READER, "restore", store, snapshot, root], env={"PATH": ""})
        for parent, dirs, names in os.walk(root, followlinks=False):
            for leaf in dirs + names:
                item = os.path.join(parent, leaf)
                path = os.path.relpath(item, root)
                actual = identity(item, algorithm)
                if wanted.pop(path, None) != actual:
                    raise SystemExit(f"unexpected bytes, type or mode at {path!r}")
                counts[actual[0].decode()] += 1
                if leaf == b".env.example":
                    counts["templates"] += 1
    if wanted:
        raise SystemExit(f"missing {next(iter(wanted))!r} and {len(wanted) - 1} other entries")
    return {"commit": commit, "tree": git(repo, "rev-parse", commit + "^{tree}").strip().decode(),
            "snapshot": snapshot, "counts": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mirror", type=Path)
    parser.add_argument("revision")
    parser.add_argument("store", type=Path)
    parser.add_argument("snapshot")
    args = parser.parse_args()
    print(json.dumps(compare(args.mirror, args.revision, args.store, args.snapshot), sort_keys=True))

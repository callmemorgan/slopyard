# Yard

Yard is an experimental local version store for software agents, built with [Slop](https://github.com/callmemorgan/sloplang). Its first milestone is to store the source of its own compiler, restore it without a working Slop installation, and use that compiler to rebuild Yard.

A save takes a directory and returns one immutable snapshot ID. Identical trees produce the same ID even in different working directories. Changes to file bytes, executable bits, names, links or empty directories produce different IDs. Restore writes to a new directory. There is no repository initialization, staging area or current branch.

**Early development.** Work with disposable, quiet source trees and keep independent backups. The store is local and unencrypted. Yard refuses inputs named `.git`, `.yard`, `.env` or `.env.*`. It does not detect sensitive data elsewhere or apply ignore files. Private history and remote publication are future work.

## Design proposals

- [Milestone 1.5](docs/milestone-1.5.md) defines how one agent could hand a verified snapshot to another while keeping recovery independent.
- [Git endpoints and migration](docs/git-endpoints.md) explains what a Git client could see, what migration could preserve and how overlapping projects could accept changes.

## Build

Use Linux with GNU Make, a C11 compiler, pkg-config, OpenSSL development files (libcrypto), standard command-line tools and Git for the initial download. The writer needs `openat2`, procfs and a filesystem supporting `O_TMPFILE` and hard links. Tests use Python 3.10 or later.

```sh
make toolchain
make
make check
```

`make toolchain` fetches the [pinned Slop revision](slop.version), builds it in `.toolchain/sloplang` and runs its native checks. For an existing built checkout, skip the download and pass `SLOP_DIR=/path/to/sloplang` to Make. The tests prefer the system Python where available. Set `PYTHON=/path/to/python3` to choose a different interpreter. The compiled commands run without a Slop installation. Keep `yard`, `yard-io` and `yard-recover` together.

## Try a round trip

```sh
demo=$(mktemp -d)
mkdir "$demo/input"
printf 'one\n' > "$demo/input/value"
first=$(./yard save "$demo/store" "$demo/input")
printf 'two\n' > "$demo/input/value"
second=$(./yard save "$demo/store" "$demo/input")
./yard list "$demo/store"
./yard diff "$demo/store" "$first" "$second"
./yard verify "$demo/store" "$first"
./yard restore "$demo/store" "$first" "$demo/restored"
cat "$demo/restored/value"   # one
```

Keep the store outside the source. The store's parent and the destination's parent must exist. Use real directories rather than symlinks in those paths.

| Command | Successful stdout |
| --- | --- |
| `yard save STORE ROOT` | Snapshot ID |
| `yard list STORE` | Snapshot IDs in byte order, one per line. Listing does not verify contents. |
| `yard manifest STORE ID` | Verified [v1 manifest](docs/format.md) |
| `yard diff STORE OLD NEW` | One JSON record per changed path, sorted by raw path bytes |
| `yard verify STORE ID` | Verified snapshot ID |
| `yard restore STORE ID DEST` | Restored snapshot ID |

Diff records use `path_hex` for arbitrary POSIX filename bytes. For example, `76616c7565` means `value`. Each side is either `null` for an absent entry or an object with `kind` and `id`. A directory's ID is `null`. A rename appears as a removal and an addition. Errors return a nonzero exit status with diagnostics on stderr.

## Recover without Slop

```sh
make yard-recover
./yard-recover verify "$demo/store" "$first"
./yard-recover restore "$demo/store" "$first" "$demo/rescue"
```

The standalone reader needs only [native/recover.c](native/recover.c), a C toolchain and libcrypto. Keep a trusted copy of the reader and snapshot IDs separately. An ID verifies contents but does not authenticate the author.

## Rebuild the pair

```sh
make bootstrap
```

This exercises the complete loop. It exports tracked sources from the two checkouts, takes Git and Python off the build path, saves both trees and restores them with the independent reader. It compares the recovered files and executable bits, builds and tests Slop, then builds Yard with that restored compiler. The new Yard must reproduce both original IDs from clean sources.

The [compiler source snapshot ID](slop.snapshot) identifies the 419 files and their directories in the pinned Slop checkout. CI checks it independently of the download location. The ID alone contains no source bytes. Keep the store as well if you need offline recovery.

## Implementation boundaries

- [Slop](src/yard.slop) handles the command protocol, traversal, inclusion rules and snapshot creation. [History](src/history.slop) encodes manifests and compares their sorted entries.
- [The C writer](native/io.c) handles streaming hashes, non-following file access and immutable object installation. Slop schedules up to eight helpers at a time and records their results in path order.
- [The C reader](native/recover.c) validates and reconstructs a tree without depending on the compiler that the tree might contain.

A completed manifest is the unit of visibility. An interrupted save may leave unreferenced blobs. Filesystem traversal does not freeze other writers, and reads assume an immutable store. This milestone does not implement automatic capture, distributed synchronization, encryption, sandboxing or semantic merge.

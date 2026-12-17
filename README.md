# Yard

Yard is an experimental local version store for software agents, built with [Slop](https://github.com/callmemorgan/sloplang). One worker can capture a source tree and hand a receipt to its replacement. The replacement can verify the exact snapshot and restore it without the original checkout. Yard can even store the source of its own compiler and recover it using a standalone C reader.

A save takes a directory and returns one immutable snapshot ID. Identical trees produce the same ID even in different working directories. Changes to file bytes, executable bits, names, links or empty directories produce different IDs. Restore writes to a new directory. There is no repository initialization, staging area or current branch.

**Early development.** Work with disposable, quiet source trees and keep independent backups. The store is local and unencrypted. Yard refuses inputs named `.git`, `.yard`, `.env` or `.env.*`. It does not detect sensitive data elsewhere or apply ignore files. Private history and remote publication are future work.

## Project status

- [Milestone 1.5](docs/milestone-1.5.md) implements local handoffs and explicit policy checks. The v1 snapshot format and the original six commands keep their existing output.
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
| `yard capture STORE ROOT ALIAS OPERATION [KEY=VALUE ...]` | One JSON capture receipt |
| `yard resolve STORE ALIAS OPERATION [PRIOR_ID]` | Snapshot ID after checking the receipt on stdin and verifying the stored bytes |

Diff records use `path_hex` for arbitrary POSIX filename bytes. For example, `76616c7565` means `value`. Each side is either `null` for an absent entry or an object with `kind` and `id`. A directory's ID is `null`. A rename appears as a removal and an addition. Errors return a nonzero exit status with diagnostics on stderr.

## Hand a result to another worker

Using the same demo directory, let the runner name the store `builds` and the operation `build-17/attempt-1`. Keep the receipt outside the input directory.

```sh
set -eu
./yard capture "$demo/store" "$demo/input" builds build-17/attempt-1 \
    storage=local sync=none > "$demo/receipt.json"
id=$(./yard resolve "$demo/store" builds build-17/attempt-1 < "$demo/receipt.json")
./yard-recover restore "$demo/store" "$id" "$demo/next-worker"
cat "$demo/next-worker/value"   # two
```

The runner chooses the local path for `builds`. It can use a relocated copy. A receipt contains no path, source bytes or credentials. On redelivery, pass the first accepted ID as the last argument to `resolve` to reject a conflicting result. Yard keeps no job journal. See the [handoff contract](docs/milestone-1.5.md) for retry rules, input limits and the seven policy settings.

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

This exercises the complete loop. It exports tracked sources from the two checkouts, takes Git and Python off the build path, captures both trees and resolves their receipts. The independent reader restores each tree. The test compares the recovered files and executable bits, builds and tests Slop, then builds Yard with that restored compiler. The new Yard must reproduce both original IDs from clean sources and verify both original receipts.

The [compiler source snapshot ID](slop.snapshot) identifies the 419 files and their directories in the pinned Slop checkout. CI checks it independently of the download location. The ID alone contains no source bytes. Keep the store as well if you need offline recovery.

Run `make check-v1` from a checkout containing the original Yard commit to exercise its reader against new saves. Run `make check-git` separately to [compare two commits with the same files](docs/git-endpoints.md#two-commits-with-one-snapshot). Neither check adds a Git dependency to recovery.

## Implementation boundaries

- The [Slop CLI](src/yard.slop) delegates runner policy and receipts to [handoff](src/handoff.slop). [Workspace](src/workspace.slop) traverses inputs. [History](src/history.slop) encodes manifests and compares their sorted entries.
- The [store](src/store.slop) handles immutable objects. The [file bridge](src/files.slop) schedules up to eight [native writers](native/io.c) at a time. Slop records their results in path order.
- The [C reader](native/recover.c) validates and reconstructs a tree without a Slop installation. The writer also uses its v1 decoder to check the manifest and referenced blobs before installation.

A completed manifest is the unit of visibility. An interrupted save may leave unreferenced blobs. Filesystem traversal does not freeze other writers, and reads assume an immutable store. This milestone does not implement automatic capture, distributed synchronization, encryption, sandboxing or semantic merge.

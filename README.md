# Yard

Yard is an experimental local version store for software agents, built with [Slop](https://github.com/callmemorgan/sloplang). Give eight agents the same starting snapshot and each gets an independent directory. Each agent edits ordinary files. A runner builds a candidate from the selected outputs, checks it in a fresh directory, and remembers the result after the workspace is gone.

A save takes a directory and returns one immutable snapshot ID. Identical trees produce the same ID even in different working directories. Changes to file bytes, executable bits, names, links or empty directories produce different IDs. Restore writes to a new directory. There is no repository initialization, staging area or current branch.

**Early development.** Use trusted workers, quiet source trees and independent backups. Separate directories prevent accidental interference. They provide no security sandbox. Ordinary snapshots, checkpoints and runner backups are plaintext. By default Yard refuses `.git`, `.yard`, `.env`, `.env.*` and its storage markers. You can approve [exact template bytes](docs/projects.md#templates-are-explicit-inputs) for `save`. It does not detect sensitive data elsewhere or apply ignore files.

## Project status

- [Preview a result](docs/preview.md) from an open workspace. Bind submission to the reviewed snapshot ID with `finish --expect` before any check runs.
- [Live work queue](docs/queue.md) shows open work and passing candidates on the current decision. Add `--overlaps` to spot workers that changed the same paths.
- [Combine results](docs/combination.md) from several workers, inspect their joint effect and check the whole tree before making a single adoption decision. The runner retains each contributor's evidence.
- [Start with a folder](docs/yard-first.md) using `./dev create PROJECT --source FOLDER --check PROGRAM`. Review a frozen result and restore any adopted version without a Git mirror.
- [Direct handoffs](docs/offers.md) send one result between independent runners without Git or a shared store. Optional [OpenSSH signatures](docs/signatures.md) let the recipient verify the signer and project scope before deciding whether to trust the local candidate.
- [Private configuration](docs/private.md) versions selected `.env` files in a separate encrypted vault. Save a [personal profile](docs/private.md#remember-the-selection-outside-the-project) once, then run `./dev private PROFILE save`. Transfer the encrypted history or [export just one version](docs/rotation.md) for another device.
- [Verification inputs](docs/evidence.md) record the compiler or rules a checker depends on. `./dev evidence NAME` compares an attempt with the tools on this machine without running them.
- [Incremental backups](docs/incremental.md) copy missing objects into a private vault. [Packs](docs/pack.md) move a small change between offline vaults with a shared base. Each installed generation restores independently.
- [Hosting another project](docs/projects.md) separates its source, local Yard runner and trusted verification programs. Run `./dev --project FILE` with a trusted profile. The [T3 Code example](examples/t3code) uses a Git mirror, digest-pinned environment templates, [parent-relative links](docs/format.md#parent-relative-links) and the project’s own changed-file checks.
- [Offline recovery](docs/recovery.md) exports a stopped runner and its store as a verified generation. Restore both together on a fresh machine and give a new attempt trusted checker paths with `--rebind`. The project helper also saves and restores the compiler source pinned by the adopted project.
- [Recovery inspection](docs/inspection.md) checks the full history of a stopped runner and its source store. `yard inspect` identifies the generation and verifies the referenced bytes. `./dev inspect` also checks whether the store contains the compiler source pinned by the adopted Yard tree.
- [GitHub integration](docs/github.md) imports PRs and branches as unverified proposals, checks an explicitly trusted snapshot, and publishes adopted source to a GitHub branch. Run `./dev github --help` from the mirror checkout.
- [Developing Yard with Yard](docs/development.md) uses a local runner for changes to this project. The optional `./dev` helper starts a task from the last adopted source, runs the project checks and can export a verified patch for the public Git mirror.
- [Replay and undo](docs/composition.md) apply a passed attempt's file changes or their inverse to another snapshot. The resulting candidate must pass its own checks before adoption.
- [Local adoption](docs/adoption.md) lets a runner select a passing result as the next starting point. A second worker cannot silently replace that choice.
- [Milestone 2](docs/milestone-2.md) implements isolated workspaces, recoverable attempts, scoped results and independent checks. A passing candidate still needs a separate decision before anyone adopts it.
- [Milestone 1.5](docs/milestone-1.5.md) implements local handoffs and explicit policy checks. The v1 snapshot format and the original six commands keep their existing output.
- [Git endpoints and migration](docs/git-endpoints.md) covers the full-tree adapter and design options for filtered endpoints and archival imports.

## Build

If you already have a trusted Yard release, see the
[runtime and offline installation guide](docs/installation.md).
An adopted project can [package both archives](docs/release.md)
from a restored runner without Git.

Use Linux with GNU Make, a C11 compiler, pkg-config, OpenSSL development files (libcrypto), standard command-line tools and Git for the initial download. The writer needs `openat2`, procfs and a filesystem supporting `O_TMPFILE` and hard links. Tests use Python 3.10 or later.

```sh
make toolchain
make
./dev doctor "${TMPDIR:-/tmp}"
make check
```

`make toolchain` fetches the [pinned Slop revision](slop.version) ([Milestone 33](https://github.com/callmemorgan/sloplang/commit/35763aea33e45696ccee6204517b15a90b331624)), builds it in `.toolchain/sloplang` and runs its native checks. Yard loads the standard library from that installation with `--std-root`. The [compiler source snapshot](slop.snapshot) lets a [recovered runner](docs/recovery.md#recover-the-compiler-used-by-yard) rebuild offline.

Use [`./dev doctor PARENT`](docs/installation.md#check-a-new-host) on the intended filesystem to try a complete assignment and recovery with disposable data.

If an earlier checkout already occupies that directory, keep it and export `SLOP_DIR="$PWD/.toolchain/slop-$(cat slop.version)"` before the commands above. For an existing build of the pinned revision, set `SLOP_DIR` to its absolute path and skip the download. The tests prefer the system Python where available. Set `PYTHON=/path/to/python3` to choose a different interpreter.

The compiled commands run without a Slop installation. Each build keeps `yard`, `yard-io`, `yard-recover` and `yard-run` together in `build/runners/` and switches the `./yard` link after verifying the set. To install elsewhere, copy all four executables from the directory containing the resolved `yard` executable. The runner uses Linux directory locks and executable, sealable memory files for its verifier programs.

For private configuration, install [age](https://github.com/FiloSottile/age) and run `make check-private`. The [two-device walkthrough](docs/private.md#try-a-private-version) uses temporary keys and sample data.

## Try an agent workspace

Run this from a built Yard checkout. The runner chooses one permitted output and an external check. The worker can leave scratch files behind.

```sh
set -eu
d=$(mktemp -d)
mkdir "$d/input"
printf 'before\n' > "$d/input/value"
base=$(./yard save "$d/store" "$d/input")
printf '%s\n' '#!/bin/sh' 'test "$(cat value)" = after && test ! -e scratch' > "$d/check"
chmod +x "$d/check"
./yard start "$d/store" "$d/runs" try-1 example "$base" --allow value --check "$d/check"

# These two file writes stand in for the worker.
printf 'after\n' > "$d/runs/try-1/work/value"
printf 'experiment\n' > "$d/runs/try-1/work/scratch"

printf '%s\n' '{"kind":"ready","outputs":["value"]}' |
    ./yard finish "$d/store" "$d/runs" try-1
./yard clean "$d/store" "$d/runs" try-1
./yard status "$d/store" "$d/runs" try-1
```

Look for `"terminal":true` and `"status":"passed"`. The candidate ID still restores the changed file after cleanup. The check saw no `scratch`. For a predetermined output, use `--fixed value` and let the runner submit `ready` on normal task completion. See [checkpoint, recovery and retry examples](docs/milestone-2.md).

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
| `yard save STORE ROOT [--template PATH SHA256]...` | Snapshot ID |
| `yard list STORE` | Snapshot IDs in byte order, one per line. Listing does not verify contents. |
| `yard manifest STORE ID` | Verified [snapshot manifest](docs/format.md) |
| `yard diff STORE OLD NEW` | One JSON record per changed path, sorted by raw path bytes |
| `yard verify STORE ID` | Verified snapshot ID |
| `yard restore STORE ID DEST` | Restored snapshot ID |
| `yard capture STORE ROOT ALIAS OPERATION [KEY=VALUE ...]` | One JSON capture receipt |
| `yard resolve STORE ALIAS OPERATION [PRIOR_ID]` | Snapshot ID after checking the receipt on stdin and verifying the stored bytes |
| `yard seed STORE RUNS SNAPSHOT` | Initial local decision |
| `yard current STORE RUNS` | Current decision with its verified snapshot ID |
| `yard adopt STORE RUNS ATTEMPT EXPECTED_DECISION` | Decision selecting the passed candidate, conditional on the previous decision ID |
| `yard history STORE RUNS [DECISION]` | Up to 32 decisions, newest first, one JSON object per line |
| `yard inspect STORE RUNS [--require SNAPSHOT]... [--expect GENERATION]` | A verified [recovery inventory](docs/inspection.md) for a stopped runner. Exit 2 includes a report explaining incomplete coverage. |
| `yard backup STORE RUNS VAULT [--incremental [--dry-run]] [--require SNAPSHOT]... [--expect GENERATION]` | A verified generation receipt or a read-only incremental plan |
| `yard transfer SOURCE_VAULT GENERATION VAULT [--dry-run] [--require SNAPSHOT]...` | Payload copied and reused, or a plan to copy a full or incremental generation |
| `yard pack VAULT BASE TARGET FILE [--dry-run] [--require SNAPSHOT]...` | A [compact transfer](docs/pack.md) receipt with the exact delivery size |
| `yard unpack FILE TARGET VAULT [--require SNAPSHOT]...` | A receipt after verifying the base, reconstructing the target and publishing its full index |
| `yard retention VAULT [--keep GENERATION]...` | Read-only reachability and byte counts for an incremental vault |
| `yard verify-backup VAULT GENERATION [--require SNAPSHOT]...` | A receipt after checking the exact archive layout, history and bytes |
| `yard restore-runner VAULT GENERATION DEST [--require SNAPSHOT]...` | A new local runner and its recovery receipt |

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

For just a few files, [extract selected paths](docs/extraction.md) into a new directory with `./yard-recover extract STORE ID DEST --entry PATH`. This checks the manifest and selected payloads. Use `verify` to check the whole snapshot.

```sh
make yard-recover
./yard-recover verify "$demo/store" "$first"
./yard-recover restore "$demo/store" "$first" "$demo/rescue"
```

The standalone reader needs only [native/recover.c](native/recover.c), a C toolchain and libcrypto. Keep a trusted copy of the reader and snapshot IDs separately. An ID verifies contents but does not authenticate the author.

To check a whole runner, use the compiled Yard command. With the two saves from the round trip, select the first as the starting point and require the second to remain available for recovery.

```sh
./yard seed "$demo/store" "$demo/runs" "$first"
./yard inspect "$demo/store" "$demo/runs" --require "$second"
```

Stop writers before inspection. A missing dependency or damaged record can be diagnosed without running project code. Inspection leaves both directories unchanged.

## Recover the whole runner

Use trusted private media and a stopped runner. The vault includes
**all published source snapshots** and referenced checkpoints in plaintext.
This example uses the same two demo snapshots. Python reads the receipt
for the shell. Yard itself needs no Python or Git.

```sh
./yard backup "$demo/store" "$demo/runs" "$demo/vault" --require "$second" > "$demo/saved.json"
generation=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["generation"])' < "$demo/saved.json")
./yard verify-backup "$demo/vault" "$generation"
./yard restore-runner "$demo/vault" "$generation" "$demo/new-runner"
./yard inspect "$demo/new-runner/store" "$demo/new-runner/runs" --expect "$generation"
```

Keep the generation ID separately. Restore always requires a new
destination. See [recovery rules and examples](docs/recovery.md) for
interruption handling, checker relocation and recovery of this project.

For frequent backups, transfer the generation into a separate
[incremental vault](docs/incremental.md) and repeat the backup. With
unchanged inputs the second command reports `"copied_bytes":0`.

```sh
./yard transfer "$demo/vault" "$generation" "$demo/incremental"
./yard backup "$demo/store" "$demo/runs" "$demo/incremental" --incremental
./yard retention "$demo/incremental" --keep "$generation"
```

## Rebuild the pair

```sh
make bootstrap
```

This exercises the complete loop. It exports tracked sources from the two checkouts, takes Git and Python off the build path, captures both trees and resolves their receipts. It transfers a full backup into an incremental vault, packs the checkpoint update for a second vault and removes the sender. The receiver installs the pack, removes the base index and confirms zero payload bytes on retry. With the original runner and store gone, the independent reader restores both projects directly from the pool. The test compares the recovered files and executable bits, builds and tests Slop, then builds Yard with that restored compiler. The new Yard must reproduce both original IDs, verify both original receipts, and finish a checkpointed task using a moved verifier and rules file.

The [compiler source snapshot ID](slop.snapshot) identifies the files and directories in the pinned Slop checkout. CI checks it independently of the download location. Bootstrap compares the original and rebuilt inspectors using a temporary store. For offline recovery, [save the pinned compiler in your own store](docs/inspection.md#the-yard-project).

Run `make check-v1` from a checkout containing the original Yard commit to exercise its reader against new v1 saves. Run `make check-git` separately to [compare two commits with the same files](docs/git-endpoints.md#two-commits-with-one-snapshot). Neither check adds a Git dependency to recovery.

## Implementation boundaries

- The [Slop CLI](src/yard.slop) delegates runner policy and receipts to [handoff](src/handoff.slop). [Workspace](src/workspace.slop) traverses inputs. [History](src/history.slop) encodes manifests and compares their sorted entries.
- The [store](src/store.slop) handles immutable objects. The [file bridge](src/files.slop) schedules up to eight [native writers](native/io.c) at a time. Slop records their results in path order.
- The [generation planner](src/generation.slop) selects durable files from the verified graph. [Backup and restore](src/backup.slop) check each copy before the [native bridge](native/backup.c) publishes it.
- The [transfer index](src/catalog.slop) names each scoped object. The [receiver](native/pool.c) installs missing bytes. [Retention](src/retention.slop) accounts for the union of verified generations.
- The [C reader](native/recover.c) validates and reconstructs a tree without a Slop installation. The writer also uses the same decoder to check the manifest and referenced blobs before installation.
- The [Slop runner](src/runner.slop) controls attempts and [selects outputs](src/projection.slop). The native helpers provide [durable file operations](native/session.c) and [verifier execution](native/check.c).

A completed manifest is the unit of visibility. An interrupted save may leave unreferenced blobs. Filesystem traversal does not freeze other writers, and reads assume an immutable store. This milestone does not implement automatic capture, distributed synchronization, general store encryption, sandboxing or semantic merge.

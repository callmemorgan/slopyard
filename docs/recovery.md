# Backing up and moving a runner

If a machine is gone, build Yard [from the source kit](installation.md#build-from-the-source-kit)
and start at [Restore in a new location](#restore-in-a-new-location).

[Private configuration vaults](private.md) move separately with
`yard private transfer`. Keep their keys and trusted version IDs
independent of the plaintext runner backup. Recover their files with
[`yard private restore`](private.md#choose-source-and-configuration-independently).

Milestone 3a.2 lets a new worker use a checkpoint or candidate on another
Linux installation. Keep the [store and runner](inspection.md) together.
The project can carry the full Slop source in its own store. The machine
supplies trusted Yard binaries, a compatible host toolchain and the check
programs it is willing to run.

For repeated backups, see [incremental transfer and retention](incremental.md).
Both layouts use the same generation IDs, verification and restore commands.
Before relying on a second installation, [rehearse a handoff](machine-recovery.md)
with disposable keys, a paused worker and a small update to verify on return.

## Save one generation

Stop the scheduler, all workers and every writer to either root. This
includes other runners using the same store. Leave them stopped until
backup returns. A recorded attempt can still say `working`.

```sh
./yard inspect "$store" "$runs"
./yard backup "$store" "$runs" "$vault" --expect "$generation"
./yard verify-backup "$vault" "$generation"
```

Set `generation` to the full ID from inspection. Without `--expect`, backup
uses the generation it finds and returns its ID. Keep a trusted copy of
this ID independently of the vault. A backup cannot prove that it is the
latest one or identify who supplied it.

All three generation commands accept repeated `--require SNAPSHOT` pairs
for source snapshots a worker must have, such as compiler source. A missing
requirement, an ambiguous attempt or a damaged reference is a hard failure
with exit 1, a diagnostic and no receipt on stdout. Use
[`inspect`](inspection.md) to diagnose incomplete source coverage.

**Use trusted private storage.** Copies are plaintext. A single generation
includes every published source snapshot in this store, including failed
and standalone work, all durable attempts and their notes, every selected
decision back to seed, and all checkpoints referenced by `checkpoint` or
`resumed_from`. Checkpoints may include private scratch. Uncheckpointed
edits, loose blobs, obsolete checkpoints, orphan decisions, temporary
files, live directories, installed tools and external receipts stay out.
Use a dedicated store and separately encrypted media where appropriate.

Keep a recovery kit with what the vault leaves out. Include the Yard
source kit, the project profile, its check programs and inputs, and any
private vault. Add a card with the expected generation, the private
version ID and a pointer to this page. List every file in one checksum
file. Store the age identity separately.

The vault can be an existing directory or a new directory under an
existing parent. Keep it outside both roots. The format needs a Linux
filesystem with regular directory sync and atomic no-replace rename.
Use real directories without symlinks and make writable temporary space
available for Slop's local subprocess input. A default backup creates
a separate full copy at `VAULT/GENERATION`. The backup cost therefore
includes all reachable bytes, even when only one attempt changed.
Add `--incremental` with a separate vault to reuse verified objects.
Use `yard transfer FULL_VAULT GENERATION NEW_VAULT` to start from a
full backup without accessing a running worker.

## Restore in a new location

```sh
./yard restore-runner "$vault" "$generation" "$destination"
store="$destination/store"
runs="$destination/runs"
./yard inspect "$store" "$runs" --expect "$generation"
```

Use a new destination outside the vault, existing stores and runner
directories. Its parent must exist. Restore validates the archive, copies
the pair into a private directory and verifies it again before installing
both roots together. It never starts workers, reconstructs a live
directory, executes checkers or changes stored records. The new files
belong to the restoring account. If the original account is unavailable,
first give the new account read and directory traversal access to a trusted
copy through a controlled transfer or filesystem permissions. Keep
generation contents private.

The generation ID should match immediately after restore. The rest of the
inspection report may differ because unused objects were excluded.
Each restore starts an independent runner. A later decision on one copy
has no effect on another. Keep the old scheduler stopped when replacing
it. Yard does not coordinate a returning writer or merge diverged histories.

The native commands print one JSON line on success. Every receipt includes
`generation`, the current `decision`, its selected `snapshot` and
`external_checkers`. This last array lists pins with no program bytes in
a published source snapshot. A `loose` copy was present at export but
excluded. An `absent` program was unavailable in the scanned store.
A checker referenced by any source snapshot can be recovered from it.
Provision all check programs explicitly before executing them.

| Operation | Type | Status |
| --- | --- | --- |
| `backup` | `backup.v1` | `created` or `existing` after revalidation |
| `backup --incremental` or `transfer` | `backup.v1` | `created`, `existing` or `planned` with [object counts](incremental.md#read-a-transfer-receipt) |
| `verify-backup` | `backup.v1` | `verified` |
| `restore-runner` | `restore.v1` | `restored` |

Restore also writes its receipt to `DEST/restore.json`. Its random
`instance` distinguishes this restore from other copies. It remains a
record of installation as new work changes the generation. The `pending`
array describes unfinished attempts at the time of backup.

| Saved state | What a worker can do |
| --- | --- |
| `working`, with checkpoint | `resume` under a new attempt name. Only the recorded checkpoint survives. |
| `working`, no checkpoint | `start` fresh from the recorded base. No live files were saved. |
| `preparing` | `retry` the recorded preparation, or `abandon` it before starting another attempt. |
| `checking` | `retry` the whole suite on the frozen candidate, or `abandon` and recheck at new paths. |

Before resuming, read the old worker's `checkpoint_note` with `status`.
Once the replacement has started, close the old attempt. Its checkpoint
stays, and later restores no longer list it as pending.

```sh
./yard status "$store" "$runs" original
./yard finish "$store" "$runs" original interrupted --note 'resumed as replacement'
```

## Interrupted copies

Backup verifies the generation on the source, in staging and again on
the source. It refuses a busy record or an observed change. These checks
cannot make a live scan consistent. A new generation becomes visible
by one no-replace rename after the files and directories have been
synced. The parent is synced before success is reported. Power-loss
durability also depends on the filesystem and device honoring sync.

- If backup stops, verify the expected generation or repeat the backup
  against the same source. A retry never replaces or repairs an existing
  generation. A damaged one needs a different vault.
- If restore stops before installation, the destination is absent.
  After installation, a lost reply can be resolved by reading
  `DEST/restore.json` and inspecting the pair. Retrying never replaces an
  occupied destination.
- An interrupted or refused copy can leave a private hidden stage named
  `.yard-backup-*` in the vault or `.yard-restore-*` beside the destination.
  These are never selected as published generations. Keep them private.
  There is no automated pruning of older generations or abandoned stages.

The current standalone [snapshot reader](format.md) can still recover a known snapshot
from `VAULT/GENERATION/store` or a checkpoint from
`VAULT/GENERATION/runs/.checkpoints` without a compiler or a healthy
runner history. Use trusted snapshot IDs. The reader validates that
individual tree, leaving whole-generation verification to Yard.
For incremental vaults use `VAULT/.yard-pool-v1/store` and
`VAULT/.yard-pool-v1/checkpoints` respectively.

## Bind trusted programs on the new machine

The identity of a check is its position in the plan and the SHA-256 of its
executable bytes. Its recorded absolute path tells the old runner where to
find it. For example, if a worker used a unit test followed by a build, a
replacement runner can supply the same programs at different paths.

```sh
./yard status "$store" "$runs" original
./yard resume "$store" "$runs" replacement original \
    --rebind /opt/trusted/unit --rebind /opt/trusted/build
```

Supply the complete list in order. Each path must be absolute, executable
and used once. The runner checks the digests at assignment and again when
executing each check. It never fetches or runs a program simply because
its bytes exist in a store. The caller is responsible for trusting the
programs, the source under test and their environment.

| Operation | Input to the new attempt |
| --- | --- |
| `resume` | Original job, base and grant, starting at the saved checkpoint |
| `recheck` | Same completed candidate and answer |
| `replay` | A passed change applied to a specified target |
| `undo` | The inverse of a passed change applied to a specified target |

All four accept the same trailing `--rebind` pairs. Omitting them preserves
the recorded paths and pins. A missing or changed program at execution is
`unavailable`. Inspect the returned status before adoption. A recheck with
`--check` deliberately sets a new complete suite, even if the digests differ.
It cannot be mixed with `--rebind`. Every fresh result has its own attempt
name. Historical evidence stays unchanged.

For [declared verification files](evidence.md), repeat
`--input NAME=/new/file` for every input to change locations. Inspection
lists their names and digests. Bring those files to the replacement
installation separately. A new suite selected by `recheck --check`
needs its complete input declarations too.

Retrying an interrupted preparation with the original request must match
the stored paths and pins, even for two different paths with identical
bytes. A retry uses the original checkpoint if the parent has since moved.
A retry of an interrupted verification runs all checks again. To use new
paths on a frozen candidate stuck in `checking`, first `abandon` that
attempt and then `recheck` under a new name. See the
[attempt protocol](milestone-2.md#recovery-rules).

## Recover the compiler used by Yard

This section is for Yard's own project. On any other project
`./dev --runner` reports `compiler-pin-missing` and refuses to resume.
Use `./dev --project` with a [profile](projects.md#restore-and-continue) there.

Use a built, trusted project installation. The optional Python helper reads
`slop.snapshot` from the selected Yard source, independent of changes in the
checkout. Both commands work without Git.

```sh
./dev compiler save /path/to/clean/slop-source
./dev inspect
./dev compiler restore /path/to/new/slop
```

Save checks a temporary snapshot before importing its verified contents.
A wrong source tree cannot add a different compiler to the project's
store. Restore requires a new destination. Neither operation runs the
compiler or changes the selected decision. The
[clean export example](inspection.md#the-yard-project) shows how to prepare
source from the pinned Slop checkout.

To back up this project, use `./dev backup VAULT [--incremental [--dry-run]] [--expect GENERATION]`.
It requires the compiler source and binds the export to the inspected
project generation. With a fresh installation and the vault available,
continue on the restored pair using the trusted helper and local programs.
The helper leaves the installation's own runner alone.

```sh
./yard restore-runner "$vault" "$generation" "$destination"
./dev --runner "$destination" inspect --expect "$generation"
./dev --runner "$destination" compiler restore /path/to/new/slop
```

On a trusted host, rebuild the restored compiler and point the project
checks at that installation.

```sh
export SLOP_DIR=/path/to/new/slop
make -C "$SLOP_DIR" verify-seed
make -C "$SLOP_DIR" check
./dev --runner "$destination" resume replacement original
```

Use the same `--runner` prefix with `finish`, `adopt`, `replay`, `undo`
and the next `backup`. The helper refuses Git operations on a detached
runner. A GitHub adoption still requires the original mirror and its
freshness checks.

The helper supplies the current project's two check programs on resume,
recheck, replay and undo. Each must match the saved digest in order.
If the programs have changed, `./dev recheck NEW PREVIOUS --refresh-checks`
[checks a frozen result](evidence.md#relocate-or-upgrade) with today's.
Adoption still requires a passing record from the current paths, the
expected decision and the applicable [project rules](development.md).
For GitHub imports use [explicit candidate trust](github.md).

A matching checker script is evidence about that file alone. Its shell,
imported code, compiler, environment and remote services can all differ.
Provision those inputs independently and keep them stable while checking.

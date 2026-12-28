# Incremental backups and transfers

Milestone 3b lets a replacement worker answer three questions without
starting another task. Which objects are missing at the destination?
Can this copy survive loss of its source? How many bytes would a
particular set of generations keep reachable?

A generation still describes one [stopped runner](recovery.md) and its
source store. Each index lists **everything** needed for that generation.
It never points to the preceding index. A vault holds one copy of each
object within each storage area. This saves both space and writes when
a new task changes a single file or takes another checkpoint.

## Start a new vault

Use private, trusted storage. The entire pool is plaintext and contains
private checkpoints, scratch files and attempt notes. Stop every writer
to the source roots before starting. Leave them stopped through the
command. Keep an independent copy of each generation ID you rely on.

```sh
./yard inspect "$store" "$runs"
./yard backup "$store" "$runs" "$vault" --incremental --dry-run
./yard backup "$store" "$runs" "$vault" --incremental --expect "$generation"
./yard verify-backup "$vault" "$generation"
```

Set `generation` to the full ID from inspection. Use a new vault path
under an existing directory, an empty directory, or an existing
incremental vault. The [filesystem requirements](recovery.md) apply.
The receiver also needs anonymous temporary files (`O_TMPFILE`) and
same-filesystem link installation. Supply `--require SNAPSHOT` once
per required source snapshot. A missing requirement blocks the copy.

For Yard itself, `./dev backup VAULT --incremental` also requires the
compiler source from the adopted `slop.snapshot`. A configured external
project can use `./dev --project CONFIG backup VAULT --incremental`.
Both accept `--expect GENERATION` and `--dry-run`.

After a recovery, leave the old vault unchanged and back up to a new one.
One generation carries every decision and attempt. To keep the older
generations too, create the new vault with
[`copy-vault`](#copy-a-retained-set-to-a-new-vault) first.

## Disk writes on a first copy

The writer can wait on up to 32 independent `fsync` operations at once.
Ordinary tree saves use up to four per worker group across at most eight
groups. All byte checks still run. A new pool object remains unnamed until
its own sync succeeds. The writer finishes the file syncs before syncing
the object directories and sealing the index. Full archives and restores
keep their copies in private staging until complete.

With a low descriptor limit or unavailable asynchronous I/O, the writer
uses ordinary synchronous writes. A reported completion failure stops
publication. Retry to reuse already installed objects. The
[fault tests](../tests/backup_sync.py) cover both paths, including an
interruption while multiple syncs are pending.

In one local Linux trial on Btrfs, the [T3 Code tree](../examples/t3code)
at `43ef78bf4e62bd30402a93f3601c0bafd7a3892a` produced 39,539 objects
with 469,588,795 bytes. Two transfers to empty vaults on the same SSD
took about 6.1 seconds each. Both copies had identical index and object
bytes, independent inodes and zero copied objects on redelivery.
The full and incremental restores each passed generation inspection.
These are local filesystem observations with a warm source, excluding
network time, independent byte comparison and project checks.

## Move an existing generation

For small updates between machines that already share an incremental
generation, [send one compact pack](pack.md) instead of making both
vaults available to the same transfer process.

```sh
./yard transfer "$original" "$generation" "$vault" --dry-run
./yard transfer "$original" "$generation" "$vault"
./yard verify-backup "$vault" "$generation"
./yard restore-runner "$vault" "$generation" "$destination"
./yard inspect "$destination/store" "$destination/runs" --expect "$generation"
```

`original` can be a [full backup](format.md#backup-format-v1) or another
incremental vault. Use a disjoint destination. Repeat the transfer for
each generation to keep. This also works with Git, Slop and the
original runner absent. A full backup stays readable in place. The two
vault layouts cannot share a directory. `transfer` accepts repeated
`--require SNAPSHOT` pairs.

The copy carries no authority to run checks or adopt work. Restore
installs independent files in a fresh directory, verifies the pair and
writes a receipt with the [next actions](recovery.md#restore-in-a-new-location).
A working attempt needs its recorded checkpoint to resume.

## Read a transfer receipt

Both incremental commands return one `backup.v1` line with
`storage: "incremental-v1"` and the usual generation, decision, snapshot
and external checker requirements.

| Field | Meaning |
| --- | --- |
| `status` | `planned` for a dry run, `created` for a new index or `existing` for a verified index already published |
| `missing_objects` and `missing_bytes` | Payload the receiver lacked during this pass |
| `copied_objects` and `copied_bytes` | Payload written by this pass, zero for a plan |
| `reused_objects` and `reused_bytes` | Payload found and verified in the destination |
| `index_bytes` | Length of the complete canonical index, even when already present |

A dry run creates nothing. It reflects the current destination and makes
no reservation. A retry after another writer or a partial copy may find
less work. A repeated backup of an unchanged generation writes **zero
payload bytes**. It still reads and hashes data to check integrity.
The counters exclude the index, verification reads, local process I/O
and filesystem overhead. An empty blob counts as one object.

The unit of reuse is an entire object. A one-line edit can create a new
source blob, a full snapshot manifest, an attempt record and a decision.
On a large tree the manifest alone may account for most of the new bytes.
[Packs](pack.md#what-moves) reuse unchanged ranges of the manifest and index
in transit while preserving the ordinary on-disk format.

## Retry and recover

Each complete object is hashed while copying, synced and installed
without replacement under its ID. The writer syncs the object directories
before publishing an index. It verifies the staged graph independently
and checks a stopped runner again before publishing by atomic rename.
A missing or corrupt source, invalid index or mismatched reused object
fails without a success receipt.

- After interruption, repeat the same command and ID. Complete objects
  survive even if no index became visible. The interrupted file must be
  sent again. Hidden `.yard-backup-*` directories can remain.
- After losing a reply, verify the expected generation or repeat the
  transfer. A previously published generation must verify before Yard
  can return `existing`.
- If stored bytes are corrupt, preserve the damaged vault. Use a verified
  source and a separate destination. Shared object damage can affect
  several generations. Keep independent backups on other trusted media.
- To salvage a known snapshot without Slop, use the [standalone reader](format.md)
  against `VAULT/.yard-pool-v1/store` or `VAULT/.yard-pool-v1/checkpoints`.
  It validates that individual snapshot. The pool can also contain
  incomplete transfers. Only `verify-backup` checks the selected generation.

## Estimate retention

This report covers a vault. For the project's own store and checkpoints,
use a [storage report](storage.md).

Stop transfers to the vault before taking the report.

```sh
./yard retention "$vault"
./yard retention "$vault" --keep "$first" --keep "$second"
```

The first command models keeping every published generation. The second
models keeping the named set. Supply distinct published IDs. Both verify
**all** published indexes and graphs, including generations outside the
keep set. A damaged generation causes an error. No command deletes,
repairs or expires anything.

`retention.v1` lists each generation in ID order with its keep flag,
payload counts and index length. `stages` counts unpublished directories.
Each of these groups reports `objects` and `bytes`, counting each
distinct scoped object once.

| Group | Included objects |
| --- | --- |
| `pool` | All files in the six payload areas |
| `reachable` | Named by at least one published generation |
| `shared` | Named by two or more published generations |
| `unreferenced` | Present in the pool, outside every published generation |
| `retained` | Named by at least one generation in the keep set |
| `newly_unreferenced` | Reachable now, outside the modeled keep set |

File lengths exclude indexes, staging files, directories and filesystem
allocation. Unreferenced files are counted by length. They receive no
integrity verdict until a transfer tries to reuse them. A reader or an
interrupted writer may still need these bytes. Reclamation would require
coordination with both. Retention reports grant no permission to delete.

## Copy a retained set to a new vault

Use `copy-vault` to keep selected generations together in one independent
incremental vault. Stop writers. Identify the generations with trusted
IDs and choose a new location outside the original. The command leaves
the source untouched. It does not expire generations or delete data.

```sh
./yard copy-vault "$vault" "$fresh" --keep "$first" --keep "$second" --dry-run
./yard copy-vault "$vault" "$fresh" --keep "$first" --keep "$second"
./yard verify-backup "$fresh" "$first"
./yard verify-backup "$fresh" "$second"
```

Supply one or more distinct `--keep` IDs. A plan creates nothing.
Both forms verify each selected index and all of its referenced bytes.
An unreadable **unselected** generation does not block the rescue of
other generations. Use `retention` to check the entire source vault.
A corrupt shared object still blocks every selection that needs it.

The `vault-copy.v1` reply has status `planned` or `created`. It lists
the selected `generations` in ID order, with per-generation counts and
`index_bytes`. The `payload` total counts each required object once in
its storage area. It excludes index sizes and filesystem overhead.
Each selected generation carries its complete history, including the
source snapshots and checkpoint contents it names. This operation
provides no redaction.

The writer copies into a private sibling of the requested destination.
It verifies the selected generations in that directory, checks the
object totals and publishes the whole set with one no-replace rename.
The original media can then be taken offline for a restore drill.
Keep independent backups on separate media.

If interrupted, a private `.yard-restore-*` directory may remain. Leave
it private. If the destination is absent, retry the original command.
A retry builds a fresh stage. If a destination appeared, compare
`yard retention` there with the planned IDs and verify each generation
before relying on it. Never treat an occupied destination as evidence
that the intended copy won a race.

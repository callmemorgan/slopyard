# Watch storage grow and survive a full disk

A running project keeps every adopted source, every checkpoint and every
rejected answer. Use `usage` to see which of those occupy the disk. It
works while workers are busy. No command here removes anything.

```text
./dev usage
./dev usage --log FILE
./dev --project PROJECT usage [--log FILE]
yard usage STORE RUNS
```

This is an accounting report. It checks each snapshot manifest and reads
each record, but it only takes the length of every file it lists. Damaged
contents of the right name still count. Use [inspection](inspection.md)
on a stopped runner to find out whether you can recover.

## Read the report

A seeded runner returns one `usage.v1` object with the current `decision`,
its `snapshot` and the `seed` decision at the start of the history. Each
class has a number of `objects` and `bytes`. A manifest is one object.
Every object counts once, in the **first** class that names it, so the
classes add up to `total`.

| `source` | Objects in the project store |
| --- | --- |
| `selected` | The current decision's snapshot |
| `history` | Earlier decisions, back to the seed |
| `candidates` | Bases and results of attempts that were never adopted, and the tree each [reconciliation](reconciliation.md) started from |
| `saved` | Every other snapshot, such as saved compiler source or an import |
| `unreferenced` | Files no visible snapshot names, often from an interrupted save |

| `checkpoints` | Objects in the private recovery store |
| --- | --- |
| `open` | Named by an attempt that is preparing, working or checking |
| `closed` | Named only by finished attempts |
| `unreferenced` | Mostly superseded checkpoints. A record keeps its latest one and the one it resumed from. |

A small class can hide a large dependency. If a rejected answer changes
one file, `candidates` gains that file and one manifest. Everything it
shares with adopted source stays under `selected` or `history`. The
figures therefore do not say how much space would return if a class
went away.

`decisions` separates the current chain from decision files that never
took effect. `attempts` totals the records of `open` and `closed`
attempts. `unknown` counts names without a record. `workspaces` counts
the `work` directories still present. Their contents are never opened
or measured, and they can be much larger than the stored history.

The byte counts are file lengths. They leave out directories, filesystem
allocation, markers, the decision pointer and workspaces. Another report
covers an [incremental vault](incremental.md#estimate-retention).

## While workers are active

Yard takes no locks. It reads the decision and the records first and
lists the objects afterwards, so anything a record names must be in the
listing. A result that arrives in between can appear as `saved` or
`unreferenced` until the next report. If the selected decision changes,
the report stops and asks you to repeat it. Repeat it too if a name is
just being created or withdrawn, or if the first checkpoint store is just
being created. A snapshot or blob that a record needs and the store lacks
is an error.

## Keep a log

`--log FILE` appends the report to a private file as one line of JSON
with a UTC time. The reply gains a `log` object with the number of
`entries` and the `growth` of every count `since_first` and
`since_previous`. Both are null on the first entry.

Keep the file outside the project, its store and its runner. Yard creates
it with mode 0600 and a complete first entry, in one step. It refuses a
link, an empty file or one that other accounts can read. Two commands can
use one log at the same time, even a new one. If an entry cannot be
written in full, the file returns to its previous length, or no file
appears. The folder needs `O_TMPFILE` and hard links, like the store. The
log contains counts, times and local IDs. It has no names, paths or file
contents.

Each command reads the whole log first. Every entry must be a `usage.v1`
report with the usual fields, a valid time and the runner's own seed
decision. Nothing would notice a plausible but wrong number. The seed
catches a mixed-up path. It cannot separate a runner from its restored
copy, or two runners seeded from the same snapshot, because they share
that ID. Give each its own log.

## When the disk is full

Free some space, then repeat the refused command. The exception is a
`recheck`, `replay` or `undo` that already recorded its new attempt. Yard
refuses to start that name twice, so continue it with `retry`. Yard
reports success only after its own writes finish, and publishes a
snapshot, decision or generation as its last step.

| Refused operation | What you find | Next step |
| --- | --- | --- |
| `save` | No new snapshot. Some blobs can remain. | Repeat it |
| `start`, `resume`, `reconcile` | No new attempt, or one that is still `preparing`. A `reconcile` can leave its starting tree as a `saved` snapshot. | Repeat it, or use `retry` |
| `checkpoint` | The previous checkpoint | Repeat it. The workspace is untouched. |
| `finish` | `working`, or `checking` with a frozen candidate | Repeat it, or use `retry` |
| `recheck`, `replay`, `undo` | No new attempt, or one that is `checking` a frozen candidate | Repeat it if the new name does not exist. Otherwise use `retry` with that name. |
| `combine` | No new attempt | Repeat it |
| `adopt` | The previous decision | Repeat it |
| `backup`, `transfer`, `unpack` | The previous generations | Repeat it. An incremental vault reuses the objects that arrived. |
| `copy-vault`, `restore-runner` | No destination | Repeat it. It starts over. |

- A refused copy keeps its [hidden private stage](recovery.md#interrupted-copies)
  and the space it takes. Each refusal can leave another one. Check for
  these before you conclude that there is enough room for a retry.
- A check can run out of space by itself. Yard records the `failed`
  verdict the program returned. Use `recheck` under a new name once there
  is room. The first verdict stays.
- Yard hands requests to its helpers through an unnamed file in `/tmp`,
  whatever `TMPDIR` says. A full `/tmp` refuses the same operations even
  if the store has room. The next step is the same.

## What has been measured

`make check-disk-full` runs every operation in that table, plus `seed`,
on small `tmpfs` disks with an exact number of free pages or free inodes.
`finish` submits a `ready` result, both for an ordinary task and for a
[reconciliation](reconciliation.md). `backup` writes both a full archive
and an incremental vault. Each trial starts at zero and adds a little
until the command succeeds. Operations that need more room take bigger
steps, then try every amount just below the first success. `recheck`,
`replay` and `undo` also try each of the smallest amounts.

After every refusal, with the disk still full, all earlier generations
have to verify with the same IDs. The runner has to pass inspection with
the same decision and the same record for every other attempt. Nothing
new may look finished. With space again, the next step in the table has
to return the same answer and generation as a run that never met a full
disk. Another trial leaves no free page or no free inode in `/tmp` and
requires each of these operations to refuse and recover in the same way.
The test needs an unprivileged user namespace and says so if it has to
skip.

Other operations have not met a full disk in a test. These include
proposals from an [offer](offers.md) or GitHub, `partial` results,
`retry`, `pack`, `restore`, `extract` and [private vaults](private.md).

The first run found one fault. A refused `start` could leave a name with
nothing recorded under it. Existing work was intact, but inspection called
the runner incomplete or failed, and a backup was refused until the start
was repeated. The runner now withdraws a new name if its first record
could not be written. Another command that was waiting for the same name
starts over, as if the name had never existed. A killed process can still
leave [such a marker](inspection.md#interpreting-the-result).

On December 24, 2026, three days after its store was created, Yard's own
runner had 31 attempts, 25 decisions and 28 workspaces. One checkpoint
that included a build directory made up about half of the open class.

| Class | Objects | Bytes |
| --- | ---: | ---: |
| Selected source | 135 | 1,195,749 |
| Earlier decisions | 283 | 3,343,328 |
| Candidates never adopted | 6 | 66,556 |
| Other saved snapshots, mostly compiler source | 820 | 9,586,140 |
| Checkpoints of open attempts | 199 | 4,512,805 |
| Checkpoints of finished attempts | 274 | 3,247,323 |
| Superseded checkpoints | 5 | 84,996 |

**Nobody has measured a month of use yet.** These figures are one moment
in a small project and predict nothing about a larger one. `tmpfs` also
has no delayed allocation, quotas or reserved blocks. Btrfs, ext4 and
network filesystems can report a full disk at other points, and none of
them has been filled in a test. Neither has a machine that loses power
while its disk is full.

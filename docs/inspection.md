# Inspect a runner for recovery

Use the [live work queue](queue.md) to observe tasks while workers are active.

Milestone 3a.1 gives a replacement worker a way to check what survived.
It answers three separate questions.

- Does the copy describe the generation I expected?
- Can Yard read every record and object that generation needs?
- Are the additional inputs my project requires present?

Use a **stopped, seeded runner**. Pause new work and drain writers to the
store and runner directory, including other runners sharing the store.
An attempt may still say `working` after its worker has stopped. A scan
of changing records can combine states that never existed together.
Inspection takes no global lock and cannot prove that writers stopped.

```sh
./yard inspect STORE RUNS
./yard inspect STORE RUNS --require SNAPSHOT --expect GENERATION
```

Replace the capitalized arguments with paths and full lowercase IDs.
Repeat `--require` for each additional source snapshot. Requirements are
deduplicated. Keep the expected generation ID somewhere trusted and
independent of the copy. A fresh scan by itself cannot detect the total
disappearance of an unreferenced snapshot or an entire unlinked attempt.

The command reads local files with the four installed Yard binaries.
It needs no Git, Python, compiler or working checkout. It never executes
a recorded checker, opens its original program path, creates a runner,
changes a decision or repairs data. It skips the contents of worker and
verifier directories. Keep both roots private. Checkpoints can contain
plaintext scratch files, and reports contain local attempt names and IDs.

## Interpreting the result

| Exit | Meaning |
| --- | --- |
| 0 | One JSON line. The graph verified, every required source snapshot was present and no unreferenced attempt marker lacked a record. |
| 2 | One JSON line. Review `ambiguous` and `required` before relying on the copy. The project helper also uses 2 for an absent compiler pin or source. |
| 1 | No inventory on stdout. The arguments, expected generation, layout, record or object verification failed. Read stderr for the failing reference. |

An attempt marker without a record could be a rejected request from an
older runner, an interrupted first write or a lost report. These leave the
same bytes. An unreferenced marker appears in
`ambiguous` and makes the result incomplete. A referenced missing record
is a hard failure. So is a missing record alongside a work, check or
restore staging directory. The runner writes the record before creating
any of those directories. Inspection checks their names and types without
opening them, even when a worker has removed read permission.

Preserve the evidence. For a known rejected start,
correct the original request and start again with the same name. Never
guess the contents of a lost record.

### Fields of `inspection.v1`

- `generation` identifies the logical roots. `decision`, `snapshot` and
  `decisions` give the current decision ID, selected tree and length of
  the full chain through the seed. Inspection verifies each adoption
  against its passed attempt, evidence digest, base and candidate.
- `source.snapshots` includes every published v1 or v2 manifest, including
  standalone saves, rejected candidates and unadopted work. All attempt
  bases and candidates and all selected trees must resolve here.
- `checkpoints.snapshots` includes the union of each record's latest
  `checkpoint` and the original `resumed_from` checkpoint. Parent and
  child can both have advanced since the resume. Yard checks every parent
  edge, rejects cycles and verifies both checkpoint references.
- For a [reconciliation](reconciliation.md) it recomputes the starting tree
  and requires an outcome for every contribution.
- For each [combined proposal](combination.md) the report lists
  `members` with their names and evidence digests. Inspection checks
  every contributor, follows branching dependencies and reconstructs
  the exact grant, selected changes and proposed snapshot. It writes
  nothing to the store and runs no checks.
- Each namespace counts distinct referenced `blobs`. Its `bytes` counts
  each included manifest and referenced blob once, excluding runner
  metadata and filesystem overhead. `loose_blobs` and
  `unreferenced_snapshots` count excluded objects. These counts confer no
  permission to delete anything.
- Every scan validates the identity and structure of each required
  manifest. It verifies link targets at every referring path, including
  when the same bytes are also a regular file. It collects a distinct
  set of referenced payload IDs per store and checks all those bytes
  before returning a report. No cache survives the command. A matching
  source blob never substitutes for a missing or damaged checkpoint.
- `attempts` contains names, record digests, statuses, source and recovery
  references, parent names and ordered checker `pins`. For declared
  [verification inputs](evidence.md) it includes names, SHA-256 values
  and executable bits. Notes, file contents, job labels and absolute
  program and input paths stay out of the report.
- `checkers` reports whether each pinned SHA-256 has matching program bytes
  in the source blob store (`stored`) and whether a source manifest names
  them (`referenced`). A loose copy may be present today without being
  reachable through any source snapshot. A checker supplied separately
  can be absent even when the graph is complete. Provision trusted local
  programs, interpreters, toolchains and environment independently.
- `required` reports each requested snapshot ID and its `present` flag.
  `complete` covers the graph, markers and those explicit requirements.
  A completed historical check is evidence about that run. Inspection
  does not issue a new verdict.

## The Yard project

`./dev inspect [--expect GENERATION]` adds a project requirement.
It reads `slop.snapshot` from the **adopted** tree and looks for that
source snapshot in the verified store. The native `complete` field stays
unchanged. The helper requires both `complete` and `project.ready` to exit
successfully. `project.compiler.available` describes compiler source
availability. A built and trusted compiler is a separate prerequisite.

A fresh `./dev seed` normally has only the project snapshot. `make bootstrap`
uses a temporary store. If `project.reason` is `compiler-snapshot-missing`,
save a clean export of the exact pinned compiler explicitly. The following
example runs from a built checkout with the pinned Slop Git checkout still
available. It checks the input in a temporary store before adding it.

```bash
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
id=$(./dev current | python3 -c 'import json, sys; print(json.load(sys.stdin)["snapshot"])')
./yard-recover restore .yard "$id" "$tmp/project"
revision=$(cat "$tmp/project/slop.version")
mkdir "$tmp/slop"
git -C "${SLOP_DIR:-.toolchain/sloplang}" archive "$revision" | tar -xf - -C "$tmp/slop"
./dev compiler save "$tmp/slop"
./dev inspect
```

A trusted offline copy can supply the same clean source instead of a Git
export. Saving the compiler adds a standalone snapshot and changes the
generation if that ID was absent. The selected project and decision stay fixed.
Use `./dev compiler restore DEST` to recover the verified source into a
new directory. See [moving a runner](recovery.md) for checker relocation.

## Generation identity

The generation is the SHA-256 of the following ASCII lines, each followed
by one LF, including the last. Fields are separated by one space.

```text
yard-generation-v1
decision DECISION_ID
attempt NAME RECORD_DIGEST
ambiguous NAME
snapshot SNAPSHOT_ID
```

The two attempt forms share one sequence, sorted by unsigned name bytes.
Emit exactly one line per name, using `ambiguous` only for a marker without
a record. The record digest is the verified SHA-256 of its serialized
payload. Then emit one line for each source manifest in ascending ID order.
Empty sequences contribute no lines. The decision and records bind their
references transitively. The absolute locations of the two roots,
verification requirements supplied by the caller, and disposable files
do not enter the generation. Changing a path *inside a stored record*
changes that record's digest.

Matching this ID is insufficient on its own. For example, deleting a
referenced blob leaves the root identifiers unchanged. Inspection also
reads and verifies the data and requires the v1 directories, including
the empty `.adoptions/snapshots` directory needed for the next adoption.
A matching digest does not authenticate a writer.

## Loss drill

`make check-inspect` tests the native inventory and `make check-loss` exercises
a stopped copy at new paths, including damage to history beyond one page.
The drill removes its original source, restores a stand-in compiler and the
selected project with the independent reader, resumes the saved work with
a trusted checker at a new path, adopts another result and backs up the
new generation. `make check-backup` covers malformed generations,
concurrent publication, interruption and independent restores.
`make bootstrap` compares reports across an actual rebuild of both projects.
`make check-dev` covers the adopted compiler requirement.

Inspection leaves existing stores unchanged. It does not copy data, run
checkers, coordinate live writers, encrypt checkpoints or delete old
objects. A runner's files and markers must be readable and owned as
required by the local runner. Use the [recovery commands](recovery.md)
to preserve both roots. Retain an independent reader and trusted IDs.

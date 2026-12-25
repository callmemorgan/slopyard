# Developing Yard with Yard

Use the checkout as the runner. Work in the directory it gives you. The
next task can start from an adopted result before anything goes to GitHub.

For another project use [an external runner profile](projects.md).

## First task

[Build Yard and its toolchain](../README.md#build) once. Run these commands
from the checkout root with an existing trusted Slop build. The optional
`dev` script uses Python 3.10+ for project conventions and the Git boundary.
The Yard engine handles storage, attempts, verification and adoption.

```sh
./dev seed
./dev start clarify README.md
```

Seed imports the **committed files at Git HEAD** once, excluding local edits,
untracked files, ignored notes and build products. It reads Git blobs directly.
It refuses submodules. If you already have the source in `.yard`, use
`./dev seed SNAPSHOT` instead. On a runner that is already in use, skip seed.

On a stopped runner, `./dev inspect` verifies the source, attempts, checkpoints
and decisions. A fresh seed includes only the project. Follow the
[compiler recovery instructions](inspection.md#the-yard-project) to include
the source of Slop in this store. `./dev backup VAULT` requires this source
before exporting a generation. Add `--incremental` with a separate vault to
[reuse previously copied objects](incremental.md). See [backing up a runner](recovery.md)
for verifying the copy, restoring it and using `./dev --runner DIR` to
continue with trusted local checkers.

Edit `.yard-runs/clarify/work/README.md`. To build locally in that workspace
without downloading Slop again, run the following from the checkout root.

```sh
make -C .yard-runs/clarify/work SLOP_DIR="$(pwd -P)/.toolchain/sloplang" all
./dev checkpoint clarify --note 'Draft ready for a second look'
./dev finish clarify ready --note 'Clarify how to start a task'
./dev status clarify
```

Use [`./dev preview clarify`](preview.md) before submitting if the exact
tree needs review first. Run `./dev finish clarify --expect SNAPSHOT`
to refuse changed files. Preview alone stores no workspace content.

A checkpoint captures the entire quiet workspace, including scratch and
build products. Keep secrets out. Finish selects just the named file.
For a variable set of outputs or a deletion, grant individual paths and
choose among them at finish time.

```sh
./dev start replace --allow old.txt --allow new.txt
# Prepare new.txt in .yard-runs/replace/work, assuming old.txt exists in the base.
./dev finish replace ready --output new.txt --delete old.txt
```

Use a new name for each attempt. Resume a checkpoint with
`./dev resume NEW PREVIOUS`. See the [runner contract](milestone-2.md)
for interrupted, partial and report-only outcomes. Use `./dev clean NAME`
only after stopping the worker and saving anything needed from its scratch.

## Decide what to use

Each submitted candidate gets two clean restores. The runner pins the
checkout's [snapshot checks](../tests/check-snapshots) and
[agent checks](../tests/check-agents) at assignment. Each group has a separate
180-second verifier deadline. A deadline leaves the result `unverified`,
so [recheck](evidence.md#relocate-or-upgrade) it on a quieter machine.
`make check` also runs the longer
[loss drill](../tests/inspect_loss.py), [backup tests](../tests/backup.py),
[incremental transfer tests](../tests/incremental.py)
and [interruption tests](../tests/backup_crash.py) outside those deadlines.
Use `make check-guides` on reviewed source to run the documented shell
examples, including the private history and signed exchange trials.
It requires `age`, `age-keygen` and `ssh-keygen`. Each example gets a
private temporary home and synthetic data. The guides are executable
code. Run this target only on source you trust.

Use `make check-drill` for a [recovery rehearsal](machine-recovery.md)
with the same three external programs. It restores the pinned compiler
from your Yard store. In a fresh build or worker directory, pass
`SLOP_SOURCE=/absolute/path/to/clean/slop` for the unbuilt source
in addition to `SLOP_DIR` for the built toolchain.
The same `SLOP_SOURCE` enables the handoff example in `make check-guides`.
The release test runs this guide against the installed binaries when
all three external programs are available.

Set `SLOP_DIR` consistently if the toolchain lives elsewhere. The checks
trust the candidate's Makefile and tests, the host and the external compiler.
They are unsuitable for untrusted submissions.

Inspect the result with `./dev review clarify`. Add `--restore DEST`
to open an independent review copy in a new directory. Select the
result explicitly. `./dev restore DEST` always uses adopted source,
optionally at a historical `--decision ID`.

```sh
./dev adopt clarify
./dev current
./dev history
./dev start follow-up src/yard.slop
```

Say what the worker is being asked to do with a goal. It stays with the
attempt, separately from the worker's own notes, so whoever compares
results later can see the intent behind each one.

```sh
./dev start shorter --goal 'Explain setup in under a page' README.md
```

The job records the starting decision ID. The helper checks the verifier
pins at adoption and supplies that exact ID to [Yard](adoption.md). If a
different result won, the old attempt stays available. A failing or
unverified submission exits nonzero and keeps its JSON status and candidate.
For diagnostics, restore that ID into a new directory and run `make check`
there with the same absolute `SLOP_DIR`. Use `./dev recheck NEW PREVIOUS`
to repeat the original checks on the frozen bytes. Resume, recheck,
replay and undo bind the saved checker digests to the current project
programs. If those programs changed while you worked, finish anyway and
recheck with [`--refresh-checks`](evidence.md#relocate-or-upgrade).
Adoption requires results from those exact paths. Check a
[direct handoff](offers.md) with `./dev check NEW NAME --trust CANDIDATE`.
GitHub imports require the separate [GitHub trust step](github.md).

The helper also records the Slop launcher, Slop compiler and C compiler
used by the project. Use `./dev evidence NAME` to compare a result with
the local installation. After an intentional compiler upgrade, read
[how to refresh those inputs](evidence.md#relocate-or-upgrade).

If verification stops partway through, `./dev retry NAME` or a matching
`./dev finish` starts the entire suite again on the frozen candidate.
Partial results remain visible until a retry. A terminal result stays fixed.
If the installed checkers have moved, the helper refuses to run programs
at the saved paths. For a working attempt, checkpoint and resume under
a fresh name. For a stopped verification, abandon the unfinished run and
recheck its frozen candidate under a fresh name.

## Recover a stale result

While work is running, `./dev queue` lists attempts on the current and
earlier decisions. Use [`./dev queue --overlaps`](queue.md) to compare
the changed paths of passing candidates.

Before selecting a winner, `./dev combine NAME A B` can propose the
disjoint changes from several passed tasks on the current decision.
Review the group and check the candidate under a new name. See
[combining results](combination.md). If they changed the same paths, or an
older result conflicts with a later decision, `./dev reconcile NAME A B`
opens a workspace for [settling them](reconciliation.md).

If two tasks started together and one has been adopted, the other still
has its original decision ID. Run `./dev replay NEW PREVIOUS` to try the
second result on the adopted tree. Use `./dev undo NEW PREVIOUS` to try
removing a previously adopted result instead. Inspect the new verdict
before choosing it with `./dev adopt NEW`. Both operations work after
workspace cleanup. Neither changes the selected source by itself.
See [composition rules and limitations](composition.md).

## Publish separately

To prepare runtime and offline source archives from an adopted Yard
decision, see [building a release](release.md). This works from a
recovered runner and does not update Git or upload artifacts.

Use the [GitHub adapter](github.md) for a full-tree round trip through
`origin`. Run `./dev github publish` to preview the current decision.
Add `--push` to send it. For a contribution from GitHub, start with
`./dev github import review-42 --pr 42` and inspect the resulting proposal
before trusting its code. The manual patch workflow below remains available.

The public checkout can lag the local decisions. `./dev patch` writes a
binary-capable patch to stdout. It checks that the committed Git tree matches
an earlier adopted source or the seed, that the working tree and index have
no tracked edits, and that applying the patch to a disposable tree reproduces
the exact selected Yard snapshot. An empty directory that would disappear
blocks the export. A matching Git tree gives no information about its author
or commit ancestry.

```sh
mkdir -p build
./dev patch > build/yard.patch
git apply --stat build/yard.patch
# After review, if the patch is nonempty
git apply --index build/yard.patch
git diff --cached --check
```

Commit through the normal public workflow. Run `./dev verify-mirror` to
compare the committed Git tree with the selected snapshot before pushing.
Both commands take an optional decision ID for publishing a series one
step at a time. An already matching tree produces an empty patch.
`patch` and `verify-mirror` never commit or push. Review the actual content for private
data. Scoped outputs cannot catch a credential copied into a selected file.

Use `./dev usage --log FILE` to [follow storage growth](storage.md).
`make check` also fills small private disks when user namespaces are
available. Run `make check-dev` for the disposable mirror tests. Rebuild the runner
with `make` after updating the checkout. A running Yard process keeps its
original executable and helpers across a rebuild. Identical builds reuse
one directory. Old builds stay in `build/runners/` until `make clean`.
Run clean only after stopping commands using that checkout.

Keep the local store and runner directory
backed up together. GitHub gets the published source only. It cannot restore
local checkpoints, decisions or verifier evidence.

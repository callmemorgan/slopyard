# Running another project in Yard

A project needs a trusted runner, a source tree and at least one local check.
The project can use any language. A worker edits ordinary files in its
assigned directory. The runner chooses which paths count, checks a fresh
copy of the result, and selects what the next worker receives.

For a [plain folder](yard-first.md), `./dev create PROJECT --source FOLDER
--check PROGRAM` prepares a trusted profile and saves the initial input.
Use `./dev --project PROJECT` to work from it. To keep a Git endpoint,
use the mirror setup below. In either case keep the profile, runner and
checks outside the source. Nothing in a submitted tree chooses the
host programs. See also the [T3 Code example](../examples/t3code).

## First assignment

Start from a [built Yard checkout](../README.md#build). Replace the
example clone URL, checker and output path with those for your project.
The temporary directory below is for a trial. For regular use, choose
a private persistent location and a dedicated full clone. Seed reads the files at Git HEAD directly,
including tracked files ignored by the checkout.

```sh
umask 077
site=$(mktemp -d)
git clone https://github.com/OWNER/PROJECT.git "$site/mirror"
mkdir "$site/runner"
# Replace this smoke test with a trusted check for the project's behavior.
cat > "$site/check" <<'SH'
#!/bin/sh
set -eu
test -s README.md
SH
chmod 700 "$site/check"
cat > "$site/project.json" <<'JSON'
{
  "type": "yard.project.v1",
  "mirror": "mirror",
  "runner": "runner",
  "checks": ["check"]
}
JSON

project_dev() { ./dev --project "$site/project.json" "$@"; }
project_dev seed
project_dev start document README.md
printf '\nA checked change.\n' >> "$site/runner/runs/document/work/README.md"
project_dev checkpoint document
project_dev finish document
project_dev status document
```

Inspect the candidate and its results. If the checks passed, select it.

```sh
project_dev adopt document
project_dev current
project_dev github publish --branch yard/document
```

This last command previews a publication. Review it before adding `--push`
and `--decision ID` with the exact reviewed decision. The adapter compares
the full projected tree with the selected Yard source before sending
anything. [Incoming proposals](github.md) remain inert until a separate
`github check NEW IMPORT --trust CANDIDATE`. Imported code runs with the
host user's access. Review the exact candidate first.

For [direct handoffs](offers.md) between projects, `project_dev offer`
exports the selected changes. The receiving project uses its own
`receive`, `review`, `check` and `adopt` operations. No Git remote is
involved. Approved environment templates remain local.

## Profile contract

Use a local JSON object up to 64 KiB. Relative paths start at the profile's
directory. Duplicate or unknown fields fail. Never take a profile or a
checker from a worker or incoming branch. Supply exactly one of
`source` and `mirror`. Pass the path of the file, or its containing
directory for a profile named `project.json`.

| Field | Meaning |
| --- | --- |
| `type` | `yard.project.v1` |
| `source` | An ordinary directory for initial capture. With a manual profile, run `seed` once. No Git operations are available. |
| `mirror` | A dedicated Git checkout for seed and Git operations. Use the desired fetch and push destination as `origin`. |
| `runner` | A separate, existing private directory. Use an empty directory for a new runner, or point at an initialized or restored pair. |
| `checks` | A nonempty, ordered array of distinct executable paths outside the source and runner. |
| `inputs` | Optional map from [verification roles](evidence.md) to non-secret files outside the source and runner. Each check receives `YARD_INPUT_NAME` for each declared name. |
| `templates` | Optional map from exact relative `.env.example` paths to approved lowercase SHA-256 digests. |
| `offers` | Optional [signing and verification policy](signatures.md) for direct handoffs. |
| `check_timeout_seconds` | Optional integer from 1 through 3600. The default is 30 per program. |

Each [check](milestone-2.md#checks-and-results) runs from its own clean
candidate directory with no arguments. Exit zero means pass. Pin checks
and provision their toolchains independently of the mirror. A script's
digest covers the script bytes alone. The helper sets `YARD_BINARY`,
`YARD_STORE` and `YARD_RUNS` to absolute locations for trusted checks.
A check can read its own already-recorded `checking` state with
`yard status`. A supervisor deadline records `interrupted` and blocks
adoption. Programs and their subprocesses run on the host without a sandbox.

If an installation moves mid-task, the helper refuses to run the old
checker paths. With the worker stopped, you can still `checkpoint` or
close an attempt as `partial`, `interrupted`, `report` or `infeasible`
while the checkers are offline. Use `resume NEW PREVIOUS` after restoring
matching programs and inputs at the configured locations. For a stranded
`checking` attempt, use `abandon` and `recheck` on the frozen result.
See [verification inputs](evidence.md) for deliberate compiler changes.

## Templates are explicit inputs

For the actual configuration use a separate [personal profile](private.md#remember-the-selection-outside-the-project).
Use `project_dev private PROFILE save` to version its selected files.
Neither the public profile nor the task assignment needs the private ID.

A name ending in `.example` says nothing about whether the bytes are safe
to share. Review the committed file first. Compute the digest of its
**raw Git bytes**, bypassing filters and line-ending conversion.

```sh
git -C "$site/mirror" cat-file blob HEAD:apps/web/.env.example | sha256sum
```

For each approved file add a `templates` entry such as
`"apps/web/.env.example": "<64 lowercase hex digits>"`. The file must be
regular and non-executable. Every listed path must exist in the imported
tree. A different path, digest, mode or type fails. Changes to these files
are outside the runner's output grants in this version. The Git adapter
also refuses imports that add, remove or change an approved template.
Import verifies both the old and new Git trees. A proposal based on a
different template revision fails even when its tip matches today's pins.
Review a new policy and tree together before seeding a separate runner.

For direct capture use `yard save STORE ROOT --template PATH SHA256`, with
one flag per approved path. Authorization applies to that save only.
A checkpoint can retain unchanged examples from its issued base. A
different value fails before Yard links the mismatched blob. Restore the
issued file and its mode before retrying a refused checkpoint or partial
result. The last completed checkpoint remains available. Checkpoints
also capture unrelated scratch files. All stores and backups are plaintext.
Keep real secrets outside the work directory.

## Restore and continue

`runner/store` holds the published snapshots. `runner/runs` holds the
decisions, attempts and checkpoint store. Stop writers before inspection
or backup. Unlike Slopyard's own helper, an external profile has no
`slop.snapshot` requirement.

```sh
project_dev inspect
project_dev backup /trusted/media/vault
./yard verify-backup /trusted/media/vault GENERATION
./yard restore-runner /trusted/media/vault GENERATION /private/new-runner
```

To reuse this full backup, run `./yard transfer /trusted/media/vault GENERATION /trusted/media/incremental`.
For subsequent backups use `project_dev backup /trusted/media/incremental --incremental`.
Add `--dry-run` to estimate the [missing objects](incremental.md).

Point a trusted copy of the profile at `/private/new-runner`. If the
profile is lost, write a new one, such as `/private/project.json`.

```json
{
  "type": "yard.project.v1",
  "source": "original",
  "runner": "new-runner",
  "checks": ["checks/verify"]
}
```

Only `seed` reads `source`, so that path can be missing after a restore.
List the same checks in the order shown by `yard status` for an old attempt.

Run `inspect --expect GENERATION` before making changes. Inspection and backup
work without the mirror or installed checks. To resume a checkpoint with
`resume NEW OLD`, supply the same checks in order, possibly at new paths.
A restore is a separate runner. Keep only one writer responsible for each
publication target.

Keep the profile, checker programs, toolchain and any Git history separately.
[Recovery](recovery.md) restores the selected source, the other stored
snapshots and runner evidence. It cannot reconstruct Git ancestry, issues,
pull requests, dependencies or uncheckpointed work.

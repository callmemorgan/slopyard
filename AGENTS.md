# Working on Yard

We use Yard to develop Yard. [The contributor guide](docs/development.md)
covers the local loop and the separate Git mirror.

When planning a milestone, ask “Would we still invent this feature if Git
had never existed and humans had never written software?”

- In an assigned Yard workspace, edit the ordinary files there. Report which
  outputs and deletions belong to the result. The enclosing runner handles
  checkpoints, verification and adoption. A workspace may be nested inside
  a checkout, so Git commands there can affect the outer project.
- In a built checkout, `./dev current` shows the adopted input. Start a
  task with `./dev start NAME PATH...` and edit `.yard-runs/NAME/work/`.
  A fresh checkout can run `make toolchain`, `make`, then `./dev seed`.
- Use `./dev checkpoint NAME` for recovery and `./dev finish NAME` for
  fixed outputs. Check the verdict and inspect the result before choosing
  it with `./dev adopt NAME`. Retain the working directory if it contains
  unfinished work. Checkpoints include scratch files and are unencrypted.
- To review bytes before submission, use [`./dev preview NAME`](docs/preview.md)
  and `./dev finish NAME --expect SNAPSHOT`. Use `./dev review NAME` for
  frozen results, including after cleanup.
- `./dev queue --overlaps` lists actual path conflicts on the active
  decision. To take several results together, [combine](docs/combination.md)
  and check them before adopting any of the individual answers. When they
  conflict, assign a [reconciliation](docs/reconciliation.md) and start
  from `./dev brief NAME`. Record the assignment with `--goal` on `start`.
- `./dev usage [--log FILE]` [counts stored bytes by class](docs/storage.md).
  The counts give no permission to remove anything.
- Keep [private configuration](docs/private.md) in a separate encrypted
  vault. Never use real credentials in fixtures. `make check-private`
  exercises age, recovery and a disposable public mirror.
- On a stopped runner, `./dev inspect` verifies history and checks for the
  [pinned Slop source](docs/inspection.md#the-yard-project). Exit 2 reports
  incomplete coverage. Keep the store and runner directories together.
  For repeated backups use a separate [incremental vault](docs/incremental.md)
  with `./dev backup VAULT --incremental`. Keep it private.
- `make check` exercises storage, runner and recovery. `make check-dev`
  tests the project helper against a disposable Git mirror. On reviewed
  source, `make check-guides` runs the documented trials with temporary
  projects and keys. Use an absolute `SLOP_DIR` pointing at the built
  compiler when building inside an attempt.
- For another project, [start with a folder](docs/yard-first.md) or
  use [a Git mirror profile](docs/projects.md). Keep checks and the runner
  outside the source. Review incoming code before executing checks.
- Preserve v1 IDs. Use v2 only for parent-relative links. Keep both
  formats readable by the standalone C recovery tool.
  Changes to the runner should preserve existing attempts and check
  behavior across a rebuild with `make bootstrap`.

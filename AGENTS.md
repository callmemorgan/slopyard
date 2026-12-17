# Working on Yard

We use Yard to develop Yard. [The contributor guide](docs/development.md)
covers the local loop and the separate Git mirror.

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
- `make check` exercises the storage and runner suites. `make check-dev`
  tests the project helper against a disposable Git mirror. Use an absolute
  `SLOP_DIR` pointing at the built compiler when building inside an attempt.
- Keep the v1 snapshot format readable by the standalone C recovery tool.
  Changes to the runner should preserve existing attempts and check
  behavior across a rebuild with `make bootstrap`.

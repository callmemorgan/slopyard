# T3 Code on a local Yard runner

This example hosts a complete T3 Code source tree in Yard. The
[project driver](../../docs/projects.md) uses a dedicated Git mirror at
the boundary. The worker receives an ordinary directory without Git or
installed dependencies. The [checker](check) reconstructs a disposable
Git comparison for T3 Code's own `check:changed` command.

## Prepare one trusted installation

Use Linux, a built Yard checkout, Git, Python 3.10+, Node 26.14.0 and
pnpm 12.26.0 on `PATH`. Use the installed pnpm executable. A placeholder
shell script from an incomplete pnpm installation may run interactively
and still fail direct process launch. The commands below read a local
clone of `pingdotgg/t3code`. They never change that checkout.

```sh
set -eu
umask 077
site=$(mktemp -d)
mkdir "$site/runner" "$site/packages" "$site/logs"
cp examples/t3code/check examples/t3code/project.json "$site/"
pin=43ef78bf4e62bd30402a93f3601c0bafd7a3892a
git clone --no-hardlinks --no-checkout "$HOME/github/t3code" "$site/mirror"
git -C "$site/mirror" switch -c yard-input "$pin"
# Do not use the local source checkout as a publication target.
git -C "$site/mirror" remote remove origin
export T3_PNPM_STORE="$site/packages"
export T3_CHECK_LOGS="$site/logs"
project_dev() { ./dev --project "$site/project.json" "$@"; }
project_dev seed
```

The profile names four reviewed, tracked `.env.example` files by path and
digest. They are plaintext source. The seed at this commit includes 40,926
tracked entries, including 27 parent-relative links. Compare the entire
tree with an independent restore.

```sh
base=$(project_dev current | python3 -c 'import json,sys; print(json.load(sys.stdin)["snapshot"])')
python3 tests/t3code.py "$site/mirror" "$pin" "$site/runner/store" "$base"
```

Populate the **external** package store and registry metadata cache once
with network access. Use a clean restore. Keep generated files out of worker
checkpoints.

```sh
./yard-recover restore "$site/runner/store" "$base" "$site/install"
(
  cd "$site/install"
  CI=true pnpm install --frozen-lockfile --ignore-scripts \
    --store-dir "$T3_PNPM_STORE" --cache-dir "$T3_PNPM_STORE/cache"
)
```

## Verify a change

```sh
project_dev start guide docs/operations/00_development.md
# Edit the guide under "$site/runner/runs/guide/work/".
project_dev checkpoint guide
project_dev finish guide
project_dev status guide
```

The checker gets the immutable base and candidate from the locked
attempt's durable state. It builds a private Git comparison inside the
disposable check directory, then compares Git's changed paths with
`yard diff`. It rejects an empty comparison or a different set of files.
Only then does it install dependencies offline from the prepared cache
and run `vp run check:changed HEAD --compact` in the restored candidate.
The suite chooses its own steps based on the changes. A documentation
edit may run only the formatter. An affected test file can also trigger
type checks, Knip and Vitest. Use the optional private log directory to
see what actually ran. Checks can execute arbitrary code and access the
host. Only run them on trusted source.

The profile allows 1,200 seconds for the verifier, including dependency
setup. Allow several GiB of temporary space per concurrent check. An
offline install can fail when a lockfile change needs new packages or
registry data. Provision the reviewed dependencies first. A new
`project_dev recheck NEW OLD` repeats the checks on the frozen candidate.

After review, `project_dev adopt guide` selects the passing result.
[Back up the runner](../../docs/recovery.md) on trusted media. Keep the
profile, checker, Git history and toolchain separately. After a restore,
change `runner` in a trusted copy of the profile and verify the original
generation with `project_dev inspect --expect GENERATION` before use.

For repeated captures of a large tree use a private [incremental
vault](../../docs/incremental.md). Start from a stopped runner with
`project_dev backup VAULT --incremental --dry-run`. Remove `--dry-run`
to copy the missing objects. Unchanged files are reused. A one-file
edit can still require a full new snapshot manifest. For a second
machine with the previous generation, [pack the update](../../docs/pack.md)
to send only the changed ranges of that manifest and the index.

## Optional GitHub publication

For a fork, point the dedicated mirror's `origin` at your own fork. Start
a review branch **on the fork** at the exact imported commit. The fork's
default branch can remain at its previous revision. Run
`project_dev github publish --branch BRANCH` to preview and review the
tree and parent before explicitly adding `--push --decision ID`.
[GitHub integration](../../docs/github.md) also covers ingesting a branch
as an inert proposal, checking its exact candidate and adopting it.

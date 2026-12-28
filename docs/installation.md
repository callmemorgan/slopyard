# Install Yard locally

Yard is an experimental version store for software agents on Linux.
You can try a project with a folder and one trusted check. No account,
server or Git repository is required. Keep independent copies of
important data. A working directory provides no security sandbox.

With only the source kit, go to [Build from the source kit](#build-from-the-source-kit).
To recover a lost machine, build it first, then follow `yard/docs/recovery.md`.

## Pick an archive

Obtain the expected release ID or checksums from a trusted source.
From the directory containing both archives, verify the checksums
before unpacking into a fresh directory.

```sh
sha256sum -c SHA256SUMS
```

A checksum file beside an archive can detect damage. Authenticate the
expected values separately. If you already have Yard, saving the entire
four-file release directory into a separate temporary store should
produce the package ID from the builder's receipt.

- The **Linux runtime** includes the native tools, an optional Python
  project driver, this guide and standalone recovery source. Match the
  architecture, C library and libcrypto on the build host. See the
  direct shared-library names in `runtime.json` or `release.json`
  when the builder had `readelf`.
- The **source kit** contains the exact adopted `yard/` and pinned
  `slop/` sources for a fresh offline build. Use this on a machine
  with a different ABI. `source.json` identifies both snapshots.
  Neither archive contains a runner, personal vault or Git history.

The writer requires a Linux filesystem with `openat2`, procfs,
`O_TMPFILE`, hard links and no-replace directory renames. Use a
private local filesystem. Extract the runtime archive and enter its
top-level directory, then put that installation first on your path.
Keep the files in `bin/` together. Do not replace individual helpers.

```sh
export PATH="$PWD/bin:$PATH"
yard --help
yard-project --help
yard-project doctor "${TMPDIR:-/tmp}"
```

The native tools work without Python. `yard-project` uses Python 3.10
or later. Optional features use external age, OpenSSH or Git programs.

## Check a new host

Run `yard-project doctor PARENT` on the actual filesystem you plan to
use, or `./dev doctor PARENT` in a built checkout. Choose an existing
writable directory outside any runner, store or vault. The command makes
a private temporary directory there. It runs a small built-in trial
with synthetic data and removes the directory on normal exit.

The trial checks the native executables, saves a parent-relative link,
creates a worker, checkpoints, previews and checks a change, adopts it,
then backs up and restores the entire trial runner. It compares the
recovered history and reads the adopted files with the standalone C
reader. No project profile, source folder, user checker, network service
or optional tool is needed.

Exit 0 with `"ready":true` means these stages passed. Exit 2 identifies
the failing stage, reason and a hint. The `optional` fields only report
programs found on the current search path. This trial cannot test every
filesystem limit, future durability, an existing backup or a project's
toolchain. Use `inspect` and a restore drill on the actual data too.

The packaged command compares the four native executable digests with
`runtime.json` before running them. Add `--expect RUNNER_ID` to require
an independently recorded `runner` value from a trusted release receipt.
This ID covers just the native executables. Authenticate the entire kit,
including this Python driver, before using it.

## Try a project

This example uses a temporary directory. For ongoing work, keep the
project directory and trusted tools on persistent storage.

```sh
set -eu
umask 077
site=$(mktemp -d)
mkdir "$site/input"
echo first > "$site/input/result"
cat > "$site/check" <<'CHECK'
#!/bin/sh
set -eu
read -r answer < result
test "$answer" = second
test ! -e scratch
CHECK
chmod 700 "$site/check"
yard-project create "$site/project" --source "$site/input" --check "$site/check"
project_dev() { yard-project --project "$site/project" "$@"; }
project_dev start improve result
work="$site/project/runner/runs/improve/work"
echo second > "$work/result"
echo private-draft > "$work/scratch"
project_dev preview improve > "$site/proposed"
cat "$site/proposed"
result=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["candidate"])' < "$site/proposed")
project_dev finish improve --expect "$result"
project_dev queue --overlaps
project_dev review improve --restore "$site/review"
test "$(cat "$site/review/result")" = second
test ! -e "$site/review/scratch"
project_dev adopt improve
project_dev restore "$site/selected"
project_dev extract "$site/one" --entry result
cmp "$site/one/result" "$site/selected/result"
project_dev inspect
project_dev backup "$site/vault" --incremental
```

The source folder is read once. The project stores ordinary snapshots
and runner records in plaintext. Checkpoints can include scratch files.
Keep keys, profiles and real secrets separate. A checker can execute code
with your permissions. Only check code you trust. A passed result still
needs an explicit adoption.

## Use a personal profile

With a trusted `yard.private.v1` profile and an existing encrypted
vault, `yard-project private PROFILE current` reads the current version
without a project. The source kit includes the full profile example in
`yard/docs/private.md`. Use `yard-project private PROFILE` wherever
that example uses `./dev private PROFILE`. The optional
`--with-current` restore also needs a project. Use
`yard-project --project PROJECT private PROFILE restore VERSION DEST --with-current`
to select its adopted source explicitly.

## Build from the source kit

Install GNU Make, a C11 compiler, standard build tools, pkg-config and
the OpenSSL development files. Start at the extracted source kit's root
on an executable filesystem. Use trusted source. These steps run code
from both snapshots. Allow several minutes.

```sh
make -C slop check verify-seed
make -C yard SLOP_DIR="$PWD/slop" all
./yard/yard --help
```

With Python installed, run `make -C yard SLOP_DIR="$PWD/slop" check`
for the storage and runner tests. From inside `yard/` use `./dev` in
place of `yard-project`. Read `yard/docs/yard-first.md` for the full
workflow. The source kit includes offline recovery instructions in
`yard/docs/recovery.md`. Keep the original archives intact when building.

## Read a snapshot independently

The runtime's `yard-recover` executable reads snapshots without a
compiler. If necessary, rebuild the single-file reader with libcrypto
from the runtime's `recover.c` or the source kit's
`yard/native/recover.c`.

```sh
cc -std=c11 -O2 recover.c $(pkg-config --cflags --libs libcrypto) -o reader
./reader verify STORE SNAPSHOT_ID
./reader restore STORE SNAPSHOT_ID NEW_DIRECTORY
./reader extract STORE SNAPSHOT_ID OTHER_DIRECTORY --entry PATH
```

Use the full trusted snapshot ID and an absent destination. This reader
recovers files from an ordinary store. Extraction verifies only the
manifest and selected content. Repeat `--entry` to include several files
or use `--tree DIR` for a whole directory. Use `yard restore-runner` to
recover a complete runner and its decision history from a backup.

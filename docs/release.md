# Build a Yard release

A release contains a Linux runtime and an offline source kit. Both
come from the exact Yard source selected by the runner and the Slop
source it pins. No Git checkout, workspaces, checkpoints or network
access are needed. Building runs code from both snapshots. Use trusted
source and a trusted build host.

## Prepare the release

On a [development runner](development.md), check `./dev inspect` for a
complete graph and `project.ready`. If the compiler is absent, follow
the [compiler recovery instructions](recovery.md#recover-the-compiler-used-by-yard).
Review the exact source you want to build. The `--trust` argument
accepts its full **snapshot** ID. The command refuses a stale selection.

```text
./dev current
./dev release DEST --trust SNAPSHOT
```

To use a restored runner instead, prefix the operation with
`./dev --runner RESTORED_DIR`. The destination must be a new directory
outside the store and runner. Keep it outside any source being captured.
The builder writes to a temporary location and installs the finished
directory using Yard's own save and restore operations. No command
uploads anything or selects new source.

The builder restores a clean pair of source trees, writes the source
archive first, checks the compiler and its bootstrap inputs, then builds
one matching set of native executables. It uses standard local build
tools. The runtime depends on the build host's ABI. If available,
`readelf` records direct shared-library names. Test on the destination
host or rebuild there from the supplied sources.

| File | Contents |
| --- | --- |
| `yard-PREFIX-source.tar.gz` | Exact Yard and Slop trees, source IDs and installation guide |
| `yard-PREFIX-linux-ARCH.tar.gz` | Native commands, project helper, independent recovery source, Slop license and guide |
| `release.json` | Full snapshot IDs, compiler revision, runner build ID, platform, archive names, lengths and SHA-256 digests |
| `SHA256SUMS` | Checksums for the two archives and release report |

`PREFIX` is a shortened source ID for filenames. Use the full returned
`package` ID to identify all four files including their names and modes.
The absolute output path and package ID appear only in the command
receipt. Record that receipt separately. An archive or ID does not
authenticate the publisher.

Once the runtime is trusted, [check the destination host](installation.md#check-a-new-host)
with `yard-project doctor PARENT --expect RUNNER_ID`. The `runner` field
identifies the four native tools. The `package` field covers the complete
four-file release directory, including both archives.

## Verify independently

From a trusted built checkout, pass the full package ID obtained from
a trusted source. The test compares the directory ID before extracting
or executing anything in the archives.

```text
python3 tests/bundle.py DEST --expect PACKAGE --rebuild
```

This verifies the checksums, source trees and runtime set, runs a
relocated project with no Git or compiler on its command path, and
builds the standalone reader from the supplied C source. It exercises
the trusted workflow guides from the source archive against the
installed commands, including signature and private history trials
when their external tools are available. `--rebuild`
also rebuilds Slop and Yard from the extracted kit and requires the
four executable digests to match. Use the same compiler, libraries and
build settings for this comparison.

Archive member order, modification times, ownership and modes are
normalized. Repeat builds with the same inputs and tools can be
compared directly. Changes in toolchain, compression library, machine
or native dependencies can produce a different release. The
[installation guide](installation.md) is included in each archive.

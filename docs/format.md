# Yard snapshot format v1

Experimental local format for the first bootstrap round trip. All names and hashes in this document are case sensitive.

A store has two flat directories. `blobs/<id>` holds file bytes or the bytes of a link target without a terminator. `snapshots/<id>` holds a manifest. Each ID is the 64 lowercase hexadecimal characters of SHA-256 of exactly that object's contents. Nothing points outside the store. Existing objects are immutable. Install blobs before installing the manifest. Publishing the manifest makes the snapshot visible. Unreferenced blobs are harmless. There is no mutable head.

A manifest starts with the exact ASCII bytes `yard-snapshot-v1\n`. Each subsequent line is `kind SP id SP pathhex LF` with one ASCII space between fields. No blank lines or trailing spaces. Paths are lowercase hex of the relative POSIX path bytes, sorted strictly in ascending unsigned byte order of the decoded path, including slashes. No encoding normalization. Kinds are:

| Kind | ID | Restore |
|---|---|---|
| `d` | single `-` | directory, 0755 |
| `f` | blob ID | regular file, 0644 |
| `x` | blob ID | regular file, 0755 |
| `l` | blob ID | symbolic link |

The root is implicit. Every non-root parent must occur earlier as a directory. No duplicate paths, empty paths, absolute paths, NULs, empty components, `.` or `..` components. Link targets must be nonempty, relative, contain no NUL, and have no `..` component. Never follow a link while saving, verifying or restoring. Reject unsupported file types. An executable is a file with any of its three execute bits set. Ownership, timestamps, other mode bits, hard link identity and extended attributes are not recorded.

The store must be separate from the source tree. Capture requires a quiescent input tree. Restore only to a new destination. Verify manifest and blob bytes against their IDs, and validate the complete manifest before producing a visible destination. Never overwrite an existing destination. This format has no encryption or signature and conveys no authority. A snapshot ID must come from a trusted source.

## Backup format v1

A [generation ID](inspection.md#generation-identity) identifies logical
roots. A separate physical inventory checks the transfer. A vault may
contain many generations. Each generation has its own directory named
after its full lowercase ID. Only a directory requested by that ID
can be opened as a backup.

```text
GENERATION/
    manifest
    store/
        blobs/
        snapshots/
    runs/
        .yard-runs-v1
        .adoptions/
            .yard-attempt-v1
            state
            blobs/
            snapshots/
        .checkpoints/
            blobs/
            snapshots/
        ATTEMPT/
            .yard-attempt-v1
            state
```

Include zero or more attempt directories. All other shown entries are
mandatory, including empty directories. The three object stores keep
their separate namespaces. Only regular, singly linked files and real
directories are allowed. A source tree's symbolic links are encoded as
v1 objects. Markers are empty. Preserve every included record byte.

- Include every source manifest and its blobs.
- Include each durable attempt. Include the distinct checkpoint manifests
  named by `checkpoint` or `resumed_from` and their blobs.
- Include the current decision pointer and each decision blob on the
  selected chain through seed. The adoption snapshot directory is empty.
- Reject any other entry, including temporary state files, workspaces,
  unreferenced objects and nested mounts represented as extra entries.

The ASCII `manifest` consists of three header lines and one line per
regular file under `store/` and `runs/`. Every line ends with one LF.
The first line is exactly `yard-backup-v1`. The next two are the generation
ID and the selected decision ID. File lines follow in increasing unsigned
byte order of their relative paths, including the root prefix.

```text
pathhex SP length SP sha256 LF
```

Use lowercase hex of the raw relative path, one ASCII space, the decimal
byte count without padding, one space, and a lowercase SHA-256 of the
file's entire contents. For an attempt this includes the checksum header.
The manifest itself, ownership, permissions and timestamps have no lines.
Recompute this inventory from the verified graph before accepting it.
The archived manifest never directs a filesystem walk.

A [restored runner](recovery.md) has the same two roots. Its outer directory
holds a local `restore.json` receipt in place of the backup manifest.
Neither the receipt nor the location enters the logical generation.

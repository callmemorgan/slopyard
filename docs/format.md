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

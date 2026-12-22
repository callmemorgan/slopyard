# Yard snapshot formats

All names and hashes in this document are case sensitive.

A store has two flat directories. `blobs/<id>` holds file bytes or the bytes of a link target without a terminator. `snapshots/<id>` holds a manifest. Each ID is the 64 lowercase hexadecimal characters of SHA-256 of exactly that object's contents. Nothing points outside the store. Existing objects are immutable. Install blobs before installing the manifest. Publishing the manifest makes the snapshot visible. Unreferenced blobs are harmless. There is no mutable head.

A v1 manifest starts with the exact ASCII bytes `yard-snapshot-v1\n`. Each subsequent line is `kind SP id SP pathhex LF` with one ASCII space between fields. No blank lines or trailing spaces. Paths are lowercase hex of the relative POSIX path bytes, sorted strictly in ascending unsigned byte order of the decoded path, including slashes. No encoding normalization. Kinds are:

| Kind | ID | Restore |
|---|---|---|
| `d` | single `-` | directory, 0755 |
| `f` | blob ID | regular file, 0644 |
| `x` | blob ID | regular file, 0755 |
| `l` | blob ID | symbolic link without parent components |
| `p` | blob ID | parent-relative symbolic link, v2 only |

The root is implicit. Every non-root parent must occur earlier as a directory. No duplicate paths, empty paths, absolute paths, NULs, empty components, `.` or `..` components. All link targets must be nonempty, relative and free of NULs. An `l` target cannot have a `..` component. Never follow a link while saving, verifying or restoring. Reject unsupported file types. An executable is a file with any of its three execute bits set. Ownership, timestamps, other mode bits, hard link identity and extended attributes are not recorded.

The store must be separate from the source tree. Capture requires a quiescent input tree. Restore only to a new destination. Verify manifest and blob bytes against their IDs, and validate the complete manifest before producing a visible destination. Never overwrite an existing destination. This format has no encryption or signature and conveys no authority. A snapshot ID must come from a trusted source.

## Parent-relative links

Use the exact header `yard-snapshot-v2\n` if and only if the tree contains
a `p` record. Keep all other fields, ordering and object IDs unchanged.
A `p` target starts with one or more literal `..` components. Their count
cannot exceed the number of slashes in the link's own path. After the
first other component, including an empty component or `.`, further
`..` components are invalid. The target blob preserves the original bytes.
The target can be dangling.

For example, `app/ios/source -> ../../shared/source` is valid. The two
parents of the link are real directories in the manifest. A third ascent
would leave the tree. Reject `app/link -> dir/../other` too. Following
`dir` could change which parent a later ascent reaches.

The writer, verifier and standalone recovery reader enforce the same
classification. Deleting the last `p` record returns the tree to v1.
Existing IDs and the original reader remain valid for v1 trees. A reader
that predates v2 rejects the new header. Use the current standalone
reader for mixed stores. Template consent is a capture rule. Approved
examples use ordinary `f` records.

[Selective extraction](extraction.md) preserves each entry's original
path and depth. It checks only the requested payloads and the complete
manifest. It leaves the store unchanged.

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
v1 or v2 objects. Markers are empty. Preserve every included record byte.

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

## Incremental vault v1

The [incremental receiver](incremental.md) uses the same logical
generation and the same inclusion rules as the full backup. A vault
has one pool and any number of published generations.

```text
VAULT/
    .yard-pool-v1/
        store/            blobs/  snapshots/
        checkpoints/      blobs/  snapshots/
        decisions/        blobs/  snapshots/
        records/          blobs/  snapshots/
    GENERATION/
        index
```

Each area has both subdirectories. The `snapshots` directories for
decisions and records are empty. Object filenames are full lowercase
SHA-256 digests of the file bytes. Use regular files with a single
link and real directories. A hidden `.yard-backup-` directory followed
by 32 lowercase hex digits is an unpublished stage.

The ASCII `index` begins with these three lines. End every line,
including the last, with LF.

```text
yard-transfer-v1
GENERATION
DECISION
```

Use full lowercase IDs. Body lines follow in strictly increasing
unsigned byte order with exactly one ASCII space between fields.
`SIZE` is a decimal byte length without leading zeros, except `0`.

| Line | Object below `.yard-pool-v1/` |
| --- | --- |
| `a KEY ID SIZE` | `records/blobs/ID`, full attempt state including its checksum header |
| `b ID SIZE` | `store/blobs/ID` |
| `c ID SIZE` | `checkpoints/blobs/ID` |
| `d ID SIZE` | `decisions/blobs/ID` |
| `k ID SIZE` | `checkpoints/snapshots/ID` |
| `s ID SIZE` | `store/snapshots/ID` |

An attempt key is one to 128 ASCII bytes. Use letters or digits for
the first byte. Subsequent bytes may also be `.`, `_` or `-`. Include
one row per attempt and one per distinct object in each other area.
Identical source and checkpoint bytes retain separate identities in
storage. Reject malformed entries, repeated keys and duplicate scoped IDs.

Verify sizes, hashes and the full graph using only objects listed in
this index. Recompute the generation and re-encode the index. Both must
match exactly. Other objects in the pool can belong to other generations
or an unfinished transfer. Their presence cannot satisfy an omitted row.

Restore recreates the fixed [full backup directories](#backup-format-v1),
empty markers and one attempt directory per key. It writes the selected
decision ID followed by LF to `runs/.adoptions/state`, copies the exact
record bytes to `runs/KEY/state` and checks the restored graph before
installation. A reader needs no earlier generation.

The [pack format](pack.md#pack-format-v1) is a transfer between two such
indexes. It introduces no new stored snapshot or vault representation.

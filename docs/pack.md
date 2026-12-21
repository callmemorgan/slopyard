# Sending a change between offline vaults

Use a pack when two [incremental vaults](incremental.md) already have the
same verified generation. The sender writes one file. The receiver
reconstructs complete objects and a normal generation index. After
installation, recovery needs neither the pack nor the earlier index.

**Treat the file like a plaintext runner backup.** It can contain
checkpoint data, unadopted candidates, file names, notes and other
private evidence. Use trusted media. Keep packs outside project trees.
For sharing source alone use the [project adapter](github.md). Private
configuration uses its own [encrypted transfer](private.md#move-encrypted-history).

## Send and receive

Set `base` and `target` to full generation IDs from the trusted sender.
Both generations must be published in the sender's incremental vault.
For first use, seed the receiver with
`./yard transfer "$sender" "$base" "$receiver"`. Subsequent exchanges
need only the pack and the expected target ID.

```sh
./yard pack "$sender" "$base" "$target" "$delivery" --dry-run
./yard pack "$sender" "$base" "$target" "$delivery"
```

Choose a new file under an existing directory. The plan checks both
graphs and the destination, computes the exact bytes and writes nothing.
The writer installs a read-only file without replacing any existing path.
Transfer the file to the receiving machine. Supply the trusted target
ID independently. The file checksum can detect damage but cannot
authenticate a sender.

```sh
./yard unpack "$delivery" "$target" "$receiver"
./yard verify-backup "$receiver" "$target"
./yard restore-runner "$receiver" "$target" "$replacement"
```

Both commands that handle packs accept repeated `--require SNAPSHOT`
pairs for source snapshots that must be in the target. Always pass
the same requirements on receipt. Packing does not write a policy into
the file. Neither unpacking nor restoration executes a verifier or
changes any live runner's selected source.

## What moves

For one document edit on the [T3 Code example](../examples/t3code), four
new objects occupied 8,796,534 bytes. The new manifest accounted for
8,786,988 of those bytes. The complete index added another 2,843,732
bytes. The pack occupied **10,480 bytes**, including its 524-byte index
frame. The receiver verified the normal full index. The original 3b
recovery binaries then restored all 40,926 files and links and 5,993
directories with the base index and sender offline.

These figures describe one fixture with a small, trusted file check.
They depend on the edit, verifier and paths in the attempt record.
A pack saves bytes in transit. The installed vault still contains the
full new manifest and index, and both endpoints still verify the data.

Each command replies with one `pack.v1` JSON object.

| Field | Meaning |
| --- | --- |
| `status` | `planned` for a dry run, `packed` for a completed file, `created` or `existing` for an installed and verified generation |
| `base`, `generation` | Required receiver base and resulting generation |
| `checksum` | SHA-256 of everything preceding the checksum line |
| `pack_bytes` | Complete file size including framing and checksum |
| `objects`, `object_bytes` | Objects outside the base and their expanded bytes, independent of any previous transfer attempt |
| `manifest_deltas` | Number of source and checkpoint manifests sent using ranges |
| `index_bytes`, `index_frame_bytes` | Full target index size and its encoded frame size |

The receiver checks the complete file and reconstructed object digests
before installation. It can reuse fully installed objects after an
interruption. It checks the reconstructed graph, generation and exact
index before the atomic publication step. Retry the same command after
interruption or a lost reply. Unpublished objects and hidden staging
directories can remain. A damaged published generation is refused.
Use a separate receiver if the existing one is damaged.

Packs target small changes. The packed file, each index and each changed
object are limited to 64 MiB apiece. At most 8,192 objects and 512 MiB
of expanded object data can be added in one pack. Unchanged objects can
be larger. For an initial copy, larger updates or a receiver without
the base, use the ordinary streaming [transfer](incremental.md#move-an-existing-generation).

## Pack format v1

The first three LF-terminated lines are `yard-pack-v1`, the base ID
and the target ID. The last 65 bytes are the lowercase SHA-256 checksum
of all preceding bytes followed by LF. The body starts with a frame for
the complete target [index](format.md#incremental-vault-v1). Then comes
one frame for each target row whose pair of area tag and object ID is
absent from the base, in target index order. A reused object's size
must agree. No extra bytes follow the frames.

Lengths and offsets are decimal, with no sign or leading zeros except
for zero. Each field separator is one ASCII space. Header lines and
operation lines end in LF. Literal payloads contain exactly the declared
bytes with no added terminator.

- `f SIZE` is followed by SIZE literal bytes.
- `d SIZE LENGTH` is followed by LENGTH bytes of operations producing
  exactly SIZE bytes. The encoder uses this form only if it saves space.
- `= OFFSET COUNT` copies COUNT bytes from the base, starting at the
  zero-based byte offset. Ranges must advance without overlap.
- `+ COUNT` is followed by COUNT literal bytes. Both operation counts
  must be positive.

The index uses the base generation's index for ranges. Source manifests
use its selected source manifest when within the size limit. Checkpoint
manifests use the first checkpoint manifest within the limit in the base
index. Other areas always use literals. Only validated object IDs and
fixed storage areas select files. The encoder finds complete matching
lines and combines adjacent ranges, so inserts and deletions can shift
large unchanged sections without retransmitting them.

# Rehearse recovery with the sender offline

To recover a real backup, go to [recovery](recovery.md) instead.
Use this drill to test another Linux installation before relying on it.
It creates a synthetic project, saves a worker in mid-task and destroys
the trial sender's working directories. The receiver builds on that
checkpoint. A third process verifies the returned history using just
the starting backup and a small update.

Run the [trusted test program](../tests/host_recovery.py) from a built
Yard checkout on each host. Pin the same reviewed version of the program
on all hosts. Use [binaries built for each destination](installation.md)
and its libraries. The commands need Python 3.10+, `age`, `age-keygen`,
`ssh-keygen` and `/bin/sh`. Use only disposable identities and private
working directories. Nothing in this exercise needs a live project,
its credentials or its backup.

With an installed runtime and an unpacked source kit, work from the
kit's `yard/` directory. Use `yard-project` in place of `./dev` and
put `--tools /absolute/path/to/bin` between `tests/host_recovery.py`
and each phase name. For the sender's compiler restore below, use
`cp -a ../slop "$sender/compiler"` from the unbuilt source kit.

## First rehearse locally

On a checkout with the [pinned compiler saved](inspection.md#the-yard-project),
run `make check-drill`. To use a clean, unbuilt compiler tree instead,
run `make check-drill SLOP_SOURCE=/absolute/path/to/slop`. A source kit
contains such a tree before you build in it. This rehearsal runs each
phase in a new process and also checks that wrong receipt IDs fail.
It exercises one installation. Use the next steps for another machine.

## 1. Provision the receiver

Use a writable local filesystem that allows execution for the restored runner.
Set `TMPDIR` to an existing private directory on that filesystem.
Keep it outside the incoming media and the delivery directory.
For a minimal Linux guest, provide procfs, working `/dev/fd` links,
memory file seals and permission to execute a sealed test program.

```sh
set -eu
umask 077
receiver=$(mktemp -d)
./dev doctor "$receiver"
age-keygen -o "$receiver/device.key"
age-keygen -y "$receiver/device.key" > "$receiver/recipients"
```

Keep the identity on this machine. Deliver only the public recipients
file to the sender and check it independently. To use the same trial
for several machines, combine their authenticated public keys one per
line. Each listed recipient will be able to read the synthetic private
value. There is no real secret in the test.

## 2. Prepare a stopped sender

On the sender, put the public keys in `$sender/recipients` after creating
the directory. Use a trusted compiler tree with exactly the source files
named by the adopted pin.

```sh
set -eu
umask 077
sender=$(mktemp -d)
./dev compiler restore "$sender/compiler"
```

Once the recipients file is in place, run the preparation phase.

```sh
python3 tests/host_recovery.py prepare "$sender/media" \
    --compiler "$sender/compiler" --compiler-id "$(cat slop.snapshot)" \
    --recipients "$sender/recipients" > "$sender/receipt.json"
cat "$sender/receipt.json"
```

Copy the **whole** `media` directory to `$receiver/media`, preserving
hidden entries and modes. It contains a plaintext incremental vault,
two offers with detached signatures, a separate encrypted trial vault
and `input.json`. The pinned Slop source is in the ordinary vault.
The test deletes its temporary project and disposable signing keys
before reporting success.
For removable media, `cp -a "$sender/media" "$mount/media"` and then
`cp -a "$mount/media" "$receiver/media"` on the other machine work
with a private Linux filesystem and fresh destination paths.

Give the receiver the sender's full `input` value through an authenticated
channel independent of the data copy. It is the SHA-256 of the exact
input receipt, which binds the generation, selected source, decision,
checkpoint, offer, signer key, compiler and synthetic private reference.
Do not infer trust from a checksum recomputed from the incoming copy.

## 3. Recover on the other machine

Disconnect the trial environment from the network and leave the sender
unavailable. Set `INPUT_ID` to the trusted value. Keep the original
media read-only if possible. Use a new path for `delivery`.

```sh
python3 tests/host_recovery.py recover "$receiver/media" "$receiver/delivery" \
    --expect "$INPUT_ID" --identity "$receiver/device.key" > "$receiver/receipt.json"
cat "$receiver/receipt.json"
```

The test recreates the checker and rules at new paths from the trusted
test program. It never executes code from the transferred project.
It checks the complete inspection report, uses the standalone reader
to restore the compiler source, resaves that source to check its ID,
rechecks a frozen candidate, resumes the paused worker, adopts a
checked replacement and completes another task. It checks raw filename
bytes, a binary file, an executable, an empty directory, a parent-relative
link and the distinction between checkpoint scratch and selected output.

It also requires five refusals.

- Remove a needed checkpoint blob in a disposable copy. A partial
  runner must never become visible.
- Change the pinned rule. Rebinding must fail before a checker runs.
- Present the correct offer signed by a different key under the same
  claimed name. The recipient must reject it.
- Try to adopt an authenticated proposal without local verification.
- Try an unrelated decryption key. No private output may appear.

The matching identity must recover the generated value in a mode-0600
file. The program checks for the random value in the ordinary artifacts.
The receipt contains a digest of **random test data**. Never use this
method to publish digests of real credentials.

## 4. Verify the return independently

Transfer `delivery` to a verifier that has the original `media` and the
trusted test program. Only `changes.pack` and `result.json` should travel
back. Supply the receiver's `result` value independently as `RESULT_ID`.
The verifier requires no private identity and no live runner.

```sh
python3 tests/host_recovery.py confirm "$sender/media" "$sender/delivery" \
    --expect "$INPUT_ID" --result "$RESULT_ID"
```

The verifier reconstructs the outgoing generation, compares the
inspection report and each passing check's pins, verifies the archived
signature and reads the seed, earlier decision and current source.
Require four decisions and the same final snapshot on each receiver.
Generation and decision IDs can differ because evidence includes local
program paths. Keep the IDs and reports private. After verification,
retire only the disposable directories and identities you created.

## What this proves

The [recorded trials](validation.md#physical-host-recovery) used
network-isolated Linux processes on separate hardware. The harness does
not manage network isolation, power off a machine or transport files.
It does not prove that an existing production backup has every key,
checker, dependency or external service needed by its project.
Continue to [inspect and restore](recovery.md) real backups on
independent media.

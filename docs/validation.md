# Validation notes

These local Linux trials cover a real project and several recovery
scenarios. They used disposable runners and private temporary directories.
No change went back to the T3 Code project.

## Real project import

The [T3 Code example](../examples/t3code) uses revision
[`43ef78bf4e62`](https://github.com/pingdotgg/t3code/commit/43ef78bf4e62bd30402a93f3601c0bafd7a3892a).
A separate [comparison program](../tests/t3code.py) read the raw Git
objects and checked every path, file, executable bit and link. The
input had 40,833 ordinary files, 66 executables, 27 parent-relative
links and 5,993 directories. Four reviewed environment templates were
admitted by exact digest.

The verified Git tree was `b965fdd8fccf88ccf497d2128addde9e2466fc93`.
Its Yard snapshot was
`986958c6ad862031acd060f6590d6c531d63f1f5ccc93c5a2f7da4c7dba5a8d3`.
Different Git histories can share this tree and snapshot.

## Using the project's own checker

The pilot used Node 26.14.0 and pnpm 12.26.0. We populated a disposable
dependency store from the frozen lockfile with install scripts disabled.
For execution, a separate Linux environment had networking disabled and
no access to the original checkout. That isolation came from the test
setup. Yard itself does not isolate host processes.

1. The first documentation edit exposed a pnpm wrapper that worked
   through a shell but failed direct execution. We kept the failed
   attempt, provisioned the native pnpm executable and rechecked the
   same frozen bytes. T3 Code selected formatting, which passed.
2. A second worker added one test for terminal label numbering in
   `packages/shared/src/terminalLabels.test.ts`. Git, Node and pnpm
   were named verification inputs. T3 Code's `check:changed` ran
   formatting, its static check, Knip, HTML preview asset validation,
   i18n, Astro checks and tests in two files. All passed.
3. The runner adopted both results in order. Its three decisions
   (including the seed) and inspection report matched a fresh restore
   from the incremental vault. Moving the checker and two tools produced
   `relocated` evidence. With the same files at their new locations, an
   undo passed the affected checks again. Adopting it in the restored
   runner reproduced the exact snapshot after step 1. The original
   runner still selected step 2.

These are changed-file checks. The trial did not run all T3 Code tests,
build all its applications or publish anything.

## Parallel work and transport

Separate trials used a small trusted document checker so concurrency and
transport could be tested independently of the JavaScript build.

- Eight assignments changed eight different documents. The runner
  verified each result, checked their combination and adopted it in a
  single decision. The inverse reproduced the original source ID.
- Another runner accepted a signed document change while retaining
  its unrelated local edit. A recovered receiver could reverify the
  stored proof without the sender's private key.
- A one-document pack occupied 10,480 bytes with a shared base. The
  eight-result pack occupied 72,830 bytes, including the changes to
  nine snapshot manifests. The reconstructed generations used ordinary
  indexes. They remained readable without the sender or the base index.
- The standalone reader extracted a document and two required parent
  directories from the 46,919-entry combined tree. Review exported
  eight changed documents on each side. Their bytes and modes matched
  the complete source trees.

## Competing results

Three agents got different goals for one small sign-in package. One
moved its global state into a class, one added API keys and one corrected
when a session ends. Each passed the project's checks and all three
rewrote the same file. The runner tried two routes to one result.

| Route | Outcome |
| --- | --- |
| Reconcile all three together | Passed on the first answer. |
| Adopt the class, then reconcile the other two as older results | The first assignment could not be finished. Its grant left out two files the adopted result had added. A second assignment named them and passed on its first answer. |

A separate grader wrote 128 checks from the three goals without showing
them to the workers. Both outcomes passed all of them. No single result
met more than its own goal. The grader also recomputed the account of
whose change was taken, kept out or rewritten, and it was exact in both.

A line merge with default Git settings left six conflicts between the
three. The keys and
the session fix alone merged with none, and that merge passed all 32
project tests. It also let an API key outlive its promised lifetime,
which was the fault the session fix had been asked to remove.

The helper now grants the files of an adoption that overtook an older
result. Repeating the refused assignment on a copy of that runner
included both missing files. The grader also found a fault in the second
outcome that no check had caught. Removing expired keys changed a
collection while reading it.

This was one synthetic project with one resolver on each route. Every
worker was an agent. It says little about larger conflicts or weaker
checks.

## Local storage observations

One initial incremental transfer on local Btrfs involved 39,539 objects
and 469,588,795 payload bytes. A serial sync run took 52.6 seconds. Two
runs with a bounded window of 32 pending syncs each took about 6.1
seconds. Repeating an unchanged backup copied zero payload bytes.
Separate inspection of the eight-result runner took about 1.0 second
when each distinct payload was verified once per storage area in the
scan. Every manifest and every link placement still gets checked.

The samples used one machine, different development builds, local
storage and uncontrolled filesystem caches. Pack sizes depend on the
selected files and prior generation. Repeat the [project exercise](../examples/t3code)
and [backup checks](incremental.md) on the intended storage before
planning capacity.

## Independent builds and recovery

The release trial used the local Linux environment and a Debian 12
container on the same physical machine. Both ran with external networking
disabled. The Debian trial began with a C compiler, a copy of the
single-file reader source and the recovered pair of data directories.
It compiled that reader, recovered both source trees, checked the Slop
bootstrap inputs and built Yard. The inspection report matched the
original, including the selected source and generation ID.

The native environments used different C compilers and different
libcrypto versions. Each rebuilt the four native tools byte for byte
from its own source archive. Compare executable IDs within the same
build environment. Use the verified source IDs to compare the two
installations.

A [retained vault copy](incremental.md#copy-a-retained-set-to-a-new-vault)
also covered both T3 Code generations from the changed-file trial.
Its planned union of 79,090 objects and 965,552,284 payload bytes matched
the installed copy. Each restored history matched its original inspection
report with no access to the sender.

## Physical host recovery

On December 21, 2026 (Pacific), the [offline handoff](machine-recovery.md)
ran across three physical machines. The sender created synthetic work
and removed its temporary runner and signing keys before recovery. The
same x86-64 workstation backup went to two laptops.

- A native Ubuntu x86-64 installation on a second computer returned a
  6,305-byte update pack.
- A Debian ARM64 Linux guest on an Apple Silicon laptop returned a
  5,913-byte pack. Apple Virtualization ran the guest on ARM hardware
  with no virtual network device or shared host directory. This trial
  covers Linux on ARM64. Native macOS remains untested.
- The ARM64 guest also prepared a new backup and powered down. The
  Ubuntu laptop recovered that backup. A fresh ARM64 boot and the
  original workstation each verified the 6,241-byte return pack.

Both laptops compiled the single-file C reader, restored the pinned
Slop M33 source from the test vault and reproduced the compiler seed
and core header. All 29 examples passed. Both generated Yard C with
SHA-256 `531ba233011f0ea544c6a4420b7e752a56a583da60e5facf592d82f23021d0c8`.
Trusted Yard build inputs and host tools were supplied separately.

Two host requirements surfaced. The minimal guest needed the standard
`/dev/fd` link to procfs. On Ubuntu the checker needed permission to
execute a sealed file. A transient user service let the checker run
with the host's normal policy. It denied socket creation and network
connections while allowing anonymous local socket pairs used by two
Slop worker examples. The trial checked refusals for IPv4, IPv6 and
named Unix sockets inside the service.

The x86-64 and ARM64 senders supplied 6,737,008 and 6,736,911 bytes of
regular files respectively, including the encrypted trial vault, offers
and receipts. These counts exclude the installation and transport
framing. Each return also included a JSON receipt under 6 KiB.

All three receivers preserved the initial inspection report and
recovered a checkpoint, verified a signed offer, repeated the local
check, finished the paused task and completed a new one. Each rejected
a missing blob, changed rule, unknown signer, unchecked adoption and
wrong decryption key. Independent return verification found eight
attempts, six passing check records and four decisions. All three
produced snapshot
`945d3e09d4e1ebe19e858fffd550fc816fc2f629d5e286480a490d7f32961313`.
The history IDs differed because the test roots and evidence differed.

One operator coordinated the trials. Disposable recipient keys stayed
on their own machines and were removed with the temporary directories.
No live project history or existing private vault moved. Test a real
backup, independent key custody and a second operator separately.

## What to repeat before relying on an installation

- Run [the host check](installation.md#check-a-new-host) in the intended
  parent directory and restore a private test generation from separate
  media. Retain trusted IDs outside the data being tested.
- Run `make check check-dev check-guides` on reviewed source. For the
  original reader and Git boundary use `make check-v1 check-git` from a
  full checkout. Run `make bootstrap` to recover both projects and
  finish a checkpointed task across the rebuild.
- Verify a [release](release.md) against the full package ID, then
  rebuild on the same toolchain to compare all four executables.
- Run `make check-drill` and then [test a second host](machine-recovery.md).
  Test physical machine loss and independent key recovery separately.
  Process interruption tests cannot reproduce every power failure or
  prove durability of storage hardware.

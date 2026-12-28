# Yard roadmap

**Local pilot.** A trusted Linux runner can own a project's
working history, including parallel attempts, failed checks and decisions.
It can recover from a separate vault and exchange selected changes with
another runner. Use independent backups. Keep the existing publication
path for as long as other tools depend on it.

The question behind a milestone is simple. If Git had never existed and
humans had never written software, would a team of workers still need
this? Workers need to know which inputs they received, what they may
return, what ran, what became the next input and how to recover it.
Those questions guide the order below.

## What works now

| Need | Available behavior |
| --- | --- |
| Start from ordinary files | [Folder projects](yard-first.md) and independent [workspaces](milestone-2.md). Git is optional. |
| Keep the intended change | [Preview](preview.md), guard the exact result, [check the tools](evidence.md) and explicitly [adopt](adoption.md). Scratch stays outside the result. |
| Coordinate concurrent work | [See conflicting paths](queue.md), [combine passing results](combination.md) and check the whole proposal. [Reconcile](reconciliation.md) the ones that conflict. [Replay and undo](composition.md) produce new evidence. |
| Move between installations | [Offer selected changes](offers.md) with optional [signer policy](signatures.md). The recipient reviews the local candidate before execution. |
| Recover a lost machine | [Inspect](inspection.md), make an [incremental backup](incremental.md), [pack updates](pack.md), [restore](recovery.md) or [rescue selected paths](extraction.md). |
| Separate private material | [Encrypt selected configuration](private.md) in an independent vault. [Change recipients or export one version](rotation.md) without adding secrets to the public tree. |
| Use Yard for Yard | [Develop locally](development.md), [publish adopted files](github.md), and [build a release](release.md) from recovered Yard and Slop sources. |

See the [validation notes](validation.md) for exactly what has been
exercised, including the [T3 Code project](../examples/t3code).

## 1. Recover on a different machine

The [physical host drill](validation.md#physical-host-recovery) passed
between Linux installations on separate machines, including x86-64 to
ARM64 and back. It used synthetic project history. A fresh agent has also
[recovered a project](validation.md#recovery-from-the-documentation-alone)
from the written instructions. The remaining step is for a second person
to do the same with independently stored media and separately recorded IDs.

1. Provision a trusted [runtime or offline source kit](installation.md).
   Run `doctor` on the destination filesystem before importing real work.
2. With the sender unavailable, check the expected generation, compiler
   source and selected decision. Recover an unfinished checkpoint and a
   previously checked candidate. Rebind the trusted verification programs.
3. Require the same selected bytes and history. Fail closed for an altered
   input, an unrecognized signer and a missing backup object. Complete
   one new checked task without consulting the sender.
4. Recover a synthetic private file with a separately provisioned
   recipient. Verify its absence from every ordinary artifact.

Record which files the operator needed to supply, what was copied and
whether they could verify the return without consulting the first host.
Keep a real project's recovery media and keys in separate failure domains.

## 2. Keep storage predictable

A running project accumulates checkpoints, frozen candidates and backup
generations. [Retention accounting](incremental.md#estimate-retention)
and `copy-vault` already let an operator plan and verify an independent
copy of selected generations. Neither command removes data.
[Storage reports](storage.md) count selected source, checkpoints,
superseded work and unreferenced objects on a live runner, with an
optional growth log. Tests fill small disks while Yard saves source, runs,
reconciles and adopts attempts and copies backups. The older history has
to verify while the disk is full and again after the next step. Proposals,
offers and private vaults have
[not been tested](storage.md#what-has-been-measured) that way.

Nobody has measured a month of actual work yet, including failed
attempts. Run that on a separate pilot. Any future
reclamation command needs to coordinate with readers, pin the exact
reviewed plan and prove a recoverable copy exists before removing a
single object. Keep reclamation disabled until those tests pass.

## 3. Resolve competing results

[Reconciliation](reconciliation.md) gives a worker the current input, the
competing entries, each result's goal and its evidence. It accounts for
every contribution and checks the outcome against the exact decision.
[Tests](../tests/reconcile.py) cover a file versus a directory, a changed
link target, removal versus an edit, identical results, a joint failure
on different paths and results from an older decision. They also compare
the account with a separate model on random trees.

In a [first trial](validation.md#competing-results) two resolvers settled
three competing changes to one synthetic package. It has since settled
one [real conflict](validation.md#a-real-conflict-in-this-project) in
Yard, and the first answer survived review. Keep recording how often
that happens. Make the brief point out names defined on both sides.

Yard cannot tell whether a passing outcome kept every goal. Find out
which failures the project's checks miss before letting a resolver run
unattended.

## Deliberate limits

- Keep the existing v1 snapshot IDs and the v2 extension for parent
  links. A new storage optimization must leave both independently
  recoverable by the single-file C reader.
- An offer can identify a signer. Only explicit local trust permits
  execution. A checksum does not decide whom to trust.
- A runner is not a sandbox. Before hosting untrusted work, define the
  execution boundary, key custody and resource limits, then test them on
  a separate host. No always-on service or automatic publishing is needed
  for the local pilot.
- A Git mirror carries adopted source. It cannot reconstruct attempts,
  failed work, trusted checkers or private files. Keep [migration and
  projection designs](git-endpoints.md) separate from recovery promises.

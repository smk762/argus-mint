---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [contracts, dependencies, chain]
---

# 0011. Pin OpenZeppelin Contracts at v5.4.0 and `evm_version = "cancun"`, and move them together

## Context and problem

OpenZeppelin Contracts 5.5 and later emit the `clz` opcode, which needs the Osaka hard fork. Whether the target L2
supported Osaka was unknown when the contracts were written: "5.5+ needs Osaka (clz), which the target L2 may not
support yet" (commit 06ff823). Once the target became Base, its Osaka support was still unconfirmed (commit 752dfe5;
[ADR-0010](0010-target-base-with-keyless-json-rpc.md)).

A contract compiled for an EVM version the chain doesn't run fails at deploy or, worse, at a call that reaches the
unsupported opcode.

## Decision drivers

- The contracts must run on the target chain as deployed (commit 06ff823).
- The two settings fail together: a newer OZ with `cancun`, or `osaka` without chain support, are both wrong
  (smk762/argus-mint#54).

## Considered options

1. **Stay on OZ v5.4.0 with `evm_version = "cancun"` until Osaka support is verified, then bump both.** Chosen
   (commit 06ff823).

Not recorded: no other option is recorded as considered.

## Decision

- `contracts/lib/openzeppelin-contracts` is pinned at v5.4.0 and `contracts/foundry.toml` sets
  `evm_version = "cancun"` (commit 06ff823; CLAUDE.md "Settled decisions").
- Bump both together, and only after verifying Base supports Osaka, e.g. by deploying a CLZ probe to Base Sepolia
  (CLAUDE.md "Settled decisions").
- Checked by `must_never::test_openzeppelin_and_evm_version_move_together` (smk762/argus-mint#54).

## Consequences

- Good: the deployed bytecode uses only opcodes the target chain is known to run.
- Bad: fixes and features in OpenZeppelin 5.5+ are unavailable until the bump.

## When to revisit

When Base's Osaka support is verified on Base Sepolia (CLAUDE.md "Settled decisions").

## Sources

- Commit 06ff823 (2026-11-08), M2 contracts; commit 752dfe5 (2026-11-08), Base and the reworded pin.
- smk762/argus-mint#54, the paired-pin test.
- CLAUDE.md "Settled decisions", "Must never happen".

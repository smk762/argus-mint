---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [chain, deploy, base]
---

# 0010. Target Base, reached over plain JSON-RPC with no explorer key

## Context and problem

The contracts needed a chain to deploy to. On the day they were written the target was only "the target L2"
(commit 06ff823). The same day it became Base: "chosen 2026-11-08 for consumer onboarding and ecosystem exposure"
(commit 752dfe5; CLAUDE.md "Settled decisions").

Running anything against a chain often drifts into needing an explorer API key or a paid RPC. For a pre-alpha with a
demo deployment, that is a cost for every operator (commit f5596c3; CHANGELOG 0.1.0, "Keyless RPC").

## Decision drivers

- Consumer onboarding and ecosystem exposure (CLAUDE.md "Settled decisions"; commit 752dfe5).
- An OP Stack sequencer's `latest` head is unsafe; `safe` trails it by about 2 minutes on mainnet.base.org (CLAUDE.md
  "Settled decisions").
- No key should be needed to deploy, mint, read or index (CLAUDE.md "Settled decisions"; commit f5596c3).

## Considered options

1. **Base mainnet (8453) and Base Sepolia (84532), with keyless public RPC failover and Sourcify verification by
   default.** Chosen (commits 752dfe5, f5596c3).

Not recorded: no other chain is recorded as considered.

## Decision

- `networks.py` holds Base and Base Sepolia constants; `foundry.toml` has `base` and `base_sepolia` RPC and Basescan
  entries; `make deploy [NETWORK=base]` deploys and verifies, with the deployer from a Foundry keystore, never a raw key
  in a file (commit 752dfe5; CLAUDE.md "Settled decisions").
- Indexers follow `Web3Rpc(w3, head="safe")` with `confirmations=0` (CLAUDE.md "Settled decisions").
- `networks.*.public_rpcs` lists keyless endpoints and `chain.connect()` fails over between them, skipping any on the
  wrong chain id; public endpoints cap `eth_getLogs`, so use `max_blocks≈500` (CLAUDE.md "Settled decisions").
- Contract verification defaults to Sourcify (free); `VERIFIER=blockscout|etherscan` are alternatives, and only
  etherscan needs a key (commit f5596c3; CLAUDE.md "Settled decisions").

## Consequences

- Good: a demo went live on Base Sepolia and then Base mainnet the same day, Sourcify-verified (CHANGELOG 0.1.0).
- Bad: Base's Osaka support was unconfirmed, which holds OpenZeppelin back
  ([ADR-0011](0011-pin-openzeppelin-5-4-0-and-cancun-together.md)).
- Bad: the mainnet deployment is a demo; the contracts have had no external review (CHANGELOG 0.1.0).

## When to revisit

smk762/argus-mint#47 defers "the network epic" to its third phase: "Networks for minting are a later epic".

## Sources

- Commit 06ff823 (2026-11-08), "the target L2"; commit 752dfe5 (2026-11-08), "Target Base"; commit f5596c3
  (2026-11-08), keyless RPC and free verification.
- CLAUDE.md "Settled decisions"; CHANGELOG.md 0.1.0.
- smk762/argus-mint#47, phases.

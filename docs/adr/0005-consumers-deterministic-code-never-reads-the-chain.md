---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [consumers, indexer, chain]
---

# 0005. A consumer's deterministic code never reads the chain; the indexer copies chain state into its database

## Context and problem

A consumer such as atlas-realms runs deterministic game logic (rules, a tick engine). If that code read the chain
directly, its results would depend on RPC availability, reorgs and which head an endpoint reports, and a replay would
not give the same answer (commit a41fe96, CLAUDE.md "Hard rules", rule 6).

The rule governs code that lives in each consumer, so argus-mint can't check it in its own tests. CLAUDE.md's "Must
never happen" table listed it as UNENFORCED (smk762/argus-mint#41, #53).

## Decision drivers

- Deterministic code must give the same result on replay (CLAUDE.md "Hard rules", rules 6 and 7).
- A consumer's indexer process legitimately imports web3, so a repo-wide ban doesn't fit (smk762/argus-mint#61).
- Base's sequencer head is unsafe; the indexer should follow the `safe` head (CLAUDE.md "Settled decisions";
  commit 752dfe5).

## Considered options

1. **The indexer copies chain state into the consumer's database; game logic reads that copy; each consumer checks
   its own deterministic code with an import test.** Chosen (commit a41fe96; smk762/argus-mint#61;
   smk762/argus-realms#19).
2. **An argus-ci suite rule a consumer turns on.** Proposed in smk762/argus-mint#53. Rejected because "Suite rules
   apply to a whole repo", and this rule must cover only a consumer's deterministic code (smk762/argus-mint#61).

## Decision

- argus-mint ships `indexer`, a stateless confirmed-blocks follower with deep-reorg detection, and a `Web3Rpc` adapter
  (CHANGELOG 0.1.0, "M3 clients"). On Base, follow `Web3Rpc(w3, head="safe")` with `confirmations=0` (CLAUDE.md
  "Settled decisions").
- Game logic reads the consumer's database copy, never the chain (CLAUDE.md "Hard rules", rule 6).
- Enforcement is consumer-side: argus-realms' `tests/test_deterministic_imports.py` imports its rules and tick engine in
  a fresh interpreter and fails if a chain, network or database client was loaded (smk762/argus-realms#19). A new
  consumer adds the same (CLAUDE.md "Must never happen").

## Consequences

- Good: game outcomes don't depend on an RPC endpoint, and the chain stays a record, not an input.
- Bad: each consumer must write and keep its own check; argus-mint can't see whether it does (CLAUDE.md "Must never
  happen", rule 6 row).
- Bad: the database copy lags the chain by the safe-head delay, about 2 minutes on mainnet.base.org (CLAUDE.md
  "Settled decisions").

## When to revisit

If argus-ci's suite rules gain a way to scope a rule to part of a repo, option 2 could replace the per-consumer test
(implied by the rejection reason in smk762/argus-mint#61; not stated as a trigger).

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Hard rules", rule 6.
- Commit 752dfe5 (2026-11-08), safe-head indexing on Base; CLAUDE.md "Settled decisions".
- smk762/argus-mint#41, #53 (the UNENFORCED row and the suite-rule proposal), #61 (enforced in the consumer).
- smk762/argus-realms#19, the consumer's import test.
- CHANGELOG.md 0.1.0.

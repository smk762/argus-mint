---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [ledger, merkle, contracts, verifier]
---

# 0008. Use sha256 for Ledger commitments and OpenZeppelin `StandardMerkleTree` leaves for anchors

## Context and problem

The `Ledger` contract anchors a consumer's commit/reveal secrets and Merkle roots per epoch, so anyone can verify the
consumer's records (commit a41fe96, CLAUDE.md "What this is"). Two hash choices had to be fixed before the contract
shipped, because a deployed, non-upgradeable contract can't change them (CLAUDE.md "Settled decisions": "Contracts are
not upgradeable").

## Decision drivers

- The first consumer, atlas-realms, already publishes `sha256(secret)` (CLAUDE.md "Settled decisions").
- Proofs must be checkable with a widely used reference library, in Python, Solidity and JS alike (CHANGELOG 0.1.0,
  "M1 pure core", "M4 verifier").

## Considered options

1. **sha256 commitments; Merkle leaves as OpenZeppelin `StandardMerkleTree` `["bytes32"]` (double keccak).** Chosen
   (commit a41fe96).

Not recorded: no other option is recorded as considered.

## Decision

- `Ledger` commitments are sha256; `reveal` works once per epoch and is open to anyone; anchors are write-once
  (CLAUDE.md "Settled decisions"; CHANGELOG 0.1.0, "M2 contracts").
- `merkle` is a port of OpenZeppelin's `StandardMerkleTree` for `["bytes32"]` leaves with the `standard-v1` dump format
  (CHANGELOG 0.1.0, "M1 pure core").
- `tests/fixtures/merkle.json` comes from `@openzeppelin/merkle-tree` and is never regenerated to make a test pass. CI's
  `verifier` job rebuilds it and fails on any diff (smk762/argus-mint#54; CLAUDE.md "Must never happen").
- Teaser anchors reuse the same tree: leaves are the posted PNGs' sha256 as `bytes32` (smk762/argus-mint#57).
- `anchor --tree` writes the tree dump before sending, so a landed root always has its tree (CLAUDE.md "Facts the
  code doesn't show"; smk762/argus-mint#93).

## Consequences

- Good: atlas-realms' existing commitments verify without change, and proofs check with OpenZeppelin's own libraries.
- Bad: two hash functions in one system (sha256 for commitments, keccak for leaves) for a reader to keep apart.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Settled decisions".
- Commits 06ff823 (M2 contracts) and a02e1c4 (M4 verifier), 2026-11-08; CHANGELOG.md 0.1.0.
- smk762/argus-mint#54 (fixture rebuilt in CI), #57 (teaser anchors), #93 (anchor tree kept).
- CLAUDE.md "Must never happen", "Facts the code doesn't show".

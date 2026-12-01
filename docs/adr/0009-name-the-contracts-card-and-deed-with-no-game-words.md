---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [contracts, naming, scope]
---

# 0009. Name the contracts `Card`, `Deed` and `Ledger`, with no game words

## Context and problem

argus-mint's first consumer is a strategy game with units, battles and hexes, and the obvious name for its
transferable token was `UnitCard` (commit a41fe96, CLAUDE.md "Settled decisions"). But argus-mint "has no game in it":
a consumer supplies a template's variables, a record to show and 32-byte leaf hashes, and argus-mint never knows what
they mean (CLAUDE.md "What this is"). A game word in a contract or EIP-712 domain would tie every deployment to one
game.

## Decision drivers

- One contract set serves any consumer; teasers for fiction later used the same `Card` contract
  (smk762/argus-mint#47, #57).
- The EIP-712 domain is part of every signed voucher, so it can't be renamed after launch without a new deployment
  (CLAUDE.md "Settled decisions": contracts are not upgradeable).

## Considered options

1. **`Card`, with token name and symbol as constructor arguments.** Chosen (commit a41fe96).
2. **`UnitCard`.** Rejected: "no game words in argus-mint" (CLAUDE.md "Settled decisions").

## Decision

- The transferable ERC-721 is `Card`; the soulbound ERC-721/ERC-5192 is `Deed`; the commitment and anchor contract is
  `Ledger` (CHANGELOG 0.1.0, "M2 contracts").
- EIP-712 domain name `"argus-mint Card"`, version `"1"`. Token name and symbol are constructor arguments, so a
  consumer names its own collection (CLAUDE.md "Settled decisions").
- A `Deed`'s `recordId` mints once, ever; a consumer derives per-player records, e.g. `keccak256(feat, player)`
  (CLAUDE.md "Settled decisions").

## Consequences

- Good: the same contracts and verifier serve a game and a fiction project (smk762/argus-mint#57).
- Bad: a consumer's own vocabulary lives only in its adapter and collection name.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "What this is" and "Settled decisions".
- Commit 06ff823 (2026-11-08), the contracts; CHANGELOG.md 0.1.0.
- smk762/argus-mint#47, #57 (teasers mint on `Card`).

---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [contracts, metadata, scope]
---

# 0004. Tokens carry no power, and nothing pays out

## Context and problem

argus-mint mints provenance tokens for a game's assets (commit a41fe96, CLAUDE.md "What this is"). If a token held a
number the game read back as a stat, or a contract decided outcomes, buying a token would buy advantage in the game.
If a contract paid anything out, the project would be running a financial product. The first commit puts game rules
and stats, marketplaces, fungible tokens, staking and yield out of scope (commit a41fe96).

## Decision drivers

- argus-mint "has no game in it": it never knows about units, battles, hexes or coins (CLAUDE.md "What this is").
- Card text a consumer supplies (class, stats) still needs to appear somewhere (smk762/argus-mint#2, "Frames and
  text"; CLAUDE.md "Hard rules", rule 4).
- A bio from a language model might invent numbers (smk762/argus-mint#54).

## Considered options

1. **Metadata describes a record and carries no stat; contracts have no game hooks and no payout; royalties, if any,
   are standard ERC-2981 on resale.** Chosen (commit a41fe96, rules 4 and 5).

Not recorded: no other option is recorded as considered.

## Decision

- Metadata never holds a number a game reads back as a stat. Card text (class, stats) is display text the consumer
  supplies, drawn on the image only. argus-mint's own metadata has `attributes == []`; attributes a consumer adds are
  its adapter's to check (CLAUDE.md "Hard rules", rule 4; "Must never happen").
- The bio writer is told to write no numbers or stats, and a reply with a digit in any script is retried
  (smk762/argus-mint#54; `test_bios::test_a_bio_with_a_number_is_retried_and_never_reaches_the_card`).
- Contracts have no hooks a game calls to decide outcomes (CLAUDE.md "Hard rules", rule 4).
- No fungible token, revenue share or staking. `Card` implements ERC-2981 for resale royalties (CHANGELOG 0.1.0,
  "M2 contracts"; CLAUDE.md "Hard rules", rule 5).
- Checked by `must_never::test_no_contract_pays_out`: no ABI has an ERC-20 surface or a payout-shaped function, and
  `Card.mint` is the only payable (smk762/argus-mint#54).

## Consequences

- Good: a token's value can't come from game advantage or yield, and the contracts stay small.
- Bad: a consumer that wants stats on-chain can't get them from argus-mint; stats stay in the consumer's database
  (see [ADR-0005](0005-consumers-deterministic-code-never-reads-the-chain.md)).
- Gap: attributes a consumer adds through its own adapter are not checked here (CLAUDE.md "Must never happen").

## When to revisit

Not recorded. smk762/argus-mint#47 names "a sale or claim mechanism" for a later public drop, which would touch
`Card.mint`'s payable path.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "What this is" and "Hard rules", rules 4 and 5.
- smk762/argus-mint#2 (card text), #54 (must-never checks, numeric bios), #47 (later drop phase).
- CLAUDE.md "Must never happen"; CHANGELOG.md 0.1.0.

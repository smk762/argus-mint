---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [metadata, hashing, vouchers]
---

# 0006. Hash canonical metadata over image and provenance only, and leave unset fields out

## Context and problem

A card's mint voucher commits to its metadata, so anyone can check that the token describes what was signed. Two
things threaten that check. First, a card's base URI and attributes can be refreshed while it is live (`Card.refresh`,
before freeze), so a hash over the whole document would break on the first refresh (commit a41fe96, CLAUDE.md
"Settled decisions"). Second, provenance keeps growing new fields (frame, art, bio, style, variables, model, LoRAs,
pose), and a field added later must not change the hash of a card already minted (smk762/argus-mint#2, #15).

The bytes must also be the same in every language that verifies them: the JS verifier must reproduce a hash Python
made (smk762/argus-mint#18).

## Decision drivers

- Verification after live refreshes (commit a41fe96).
- Minted cards' hashes never change (CLAUDE.md "Must never happen", rule 7 rows).
- Cross-language reproducibility: Python wrote `1.0` where JavaScript writes `1` (smk762/argus-mint#18).

## Considered options

1. **`contentHash` = keccak256 of the canonical JSON of `{"image", "provenance"}` only; canonical = sorted keys,
   compact separators, UTF-8; optional fields omitted when unset.** Chosen (commit a41fe96; smk762/argus-mint#2, #15).

Not recorded: no other option is recorded as considered.

## Decision

- Metadata JSON is canonical: sorted keys, compact separators, UTF-8 (CLAUDE.md "Hard rules", rule 7).
- The voucher's `contentHash` is keccak256 of canonical `{"image": …, "provenance": …}`, the immutable part.
  `metadata.content_hash()` is the one place it is computed, for cards and teasers alike (CLAUDE.md "Settled
  decisions"; smk762/argus-mint#57).
- Every field added to provenance or templates is left out while unset, so earlier cards hash as before. This held for
  `frame` and `art` ("tested against all seven minted cards", smk762/argus-mint#2), for `variables`, `model` and
  `loras` (smk762/argus-mint#15), and for teaser `pose` (CHANGELOG Unreleased). New fields must keep it so (CLAUDE.md
  "Facts the code doesn't show", "Hash stability").
- Whole numbers serialize as integers (`_whole_as_int`) so a JS verifier gets the same bytes (smk762/argus-mint#18).
- Checked by `test_metadata::test_canonical_is_byte_stable`, `::test_canonical_known_bytes`,
  `::test_unset_render_choices_leave_the_content_hash_as_it_was`,
  `test_frames::test_existing_demo_metadata_still_hashes_to_its_voucher` and
  `test_posting::test_card_metadata_is_byte_identical` (CLAUDE.md "Must never happen").

## Consequences

- Good: a card stays verifiable after metadata refreshes, and after argus-mint adds provenance fields.
- Good: a render can be rebuilt from public provenance (smk762/argus-mint#15).
- Bad: attributes outside provenance aren't covered by the voucher.
- Bad: every new field carries a hash-stability obligation and a test.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Hard rules", rule 7, and "Settled decisions".
- smk762/argus-mint#2 (frame and art), #15 (render choices), #18 (whole numbers), #57 (teasers share `content_hash`).
- CLAUDE.md "Must never happen", "Facts the code doesn't show"; CHANGELOG.md Unreleased.

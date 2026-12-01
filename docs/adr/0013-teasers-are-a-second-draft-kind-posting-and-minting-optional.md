---
status: proposed
date: 2026-11-18
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [teasers, posting, review, metadata]
---

# 0013. Teasers are a second kind of draft, and posting and minting are each optional after review

## Context and problem

Mint was asked to make a second kind of image besides game cards: an image-and-quote **teaser** for upcoming fiction,
built in layers (background, character, quote), with characters that keep their look from one teaser to the next
through a LoRA trained in the suite (smk762/argus-mint#47). Teasers are posted to social channels; not every one should
become a token. And the card path, including every card already minted, must not change because teasers exist
(smk762/argus-mint#57).

## Decision drivers

- "Sign-off is unchanged: the moderator approves, then the owner signs with their wallet (SIWE)" (smk762/argus-mint#47);
  see [ADR-0012](0012-moderator-and-owner-approve-the-exact-image-before-publish.md).
- Card metadata must stay byte-identical (smk762/argus-mint#57; [ADR-0006](0006-hash-canonical-metadata-image-and-provenance-only.md)).
- darkroom takes at most 2 LoRAs per render, and inpainting is SDXL-only, so one character LoRA plus one style LoRA,
  one character per teaser (smk762/argus-mint#47, "Constraints").
- A teaser must mint at most once (smk762/argus-mint#57, "For the maintainer").

## Considered options

1. **A `CardDraft` with `kind: "teaser"`, built from reviewed project files; after both approvals a draft can be
   posted, published, both or neither.** Chosen (smk762/argus-mint#47, #52, #57).

Not recorded: no other design is recorded as considered. One deviation from the plan is recorded: lines are one quote
per file, "so each is reviewed on its own", instead of a single `lines.yaml` (smk762/argus-mint#55).

## Decision

- A project is reviewed catalogue files (`project`, identities, scenes, lines, teaser links, later frames and poses),
  each `draft → approved → retired`. Approval needs a passing SingGuard verdict on the current text under the project's
  policy and no matching spoiler rule; spoiler hits are reported by rule number only (smk762/argus-mint#48, #55).
- A teaser draft is a `CardDraft` with `kind: "teaser"`: no `asset_id`, `consumer` or bio, plus a `teaser` record; a
  card draft written before `kind` loads as `kind: "card"` (CLAUDE.md "Facts the code doesn't show"; smk762/argus-mint#56).
- **Posting.** argus-herald polls `GET /posts/ready` and reports posts back to `POST /drafts/{id}/posted` with a poster
  token that does nothing else and must differ from the moderator token; mint refuses a post whose `sha256` isn't the
  draft's image. Mint never pushes. Posts live in `posts.json` beside the draft (smk762/argus-mint#52, #57).
- **Anchoring.** `argus-mint teasers anchor` puts posted teasers' PNG sha256s in a Ledger Merkle root per epoch
  (smk762/argus-mint#57; [ADR-0008](0008-sha256-commitments-and-openzeppelin-merkle-leaves.md)).
- **Minting.** `publish` takes teasers with `TeaserProvenance` (`kind: "teaser"`); the asset id is
  `keccak256(utf8("argus-mint/teaser/<project>/<T n>"))`, so a teaser number mints once per `Card` contract
  (smk762/argus-mint#57).
- Checked by `test_posting::test_only_an_approved_teaser_is_posted`, `::test_a_post_for_another_image_hash_is_refused`,
  `::test_the_poster_token_does_nothing_but_post` and `::test_card_metadata_is_byte_identical` (CLAUDE.md "Must never
  happen").

## Consequences

- Good: one review flow and one contract serve both kinds; card metadata, vouchers and signatures are unchanged
  (smk762/argus-mint#57).
- Bad: a teaser number is fixed per project, so a later draft of `T1` with a new line can't be minted again on the same
  contract (smk762/argus-mint#57).
- Bad: `minted` in the tracker means published (pinned with a voucher); mint doesn't watch the chain (smk762/argus-mint#57).
- Gap: networks for minting, contract review and a sale or claim mechanism are a later epic (smk762/argus-mint#47).

## When to revisit

The public-drop phase of smk762/argus-mint#47 ("the network epic, contract review, a sale or claim mechanism").

## Sources

- smk762/argus-mint#47 (2026-11-18), the teaser epic; #48, #55 (project files); #52, #57 (posting, anchoring,
  optional minting); #56 (teaser drafts).
- CLAUDE.md "Settled decisions", "Must never happen", "Facts the code doesn't show".

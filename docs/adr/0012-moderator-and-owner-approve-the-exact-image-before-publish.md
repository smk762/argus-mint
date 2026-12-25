---
status: proposed
date: 2026-11-09
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [review, siwe, server, ipfs]
---

# 0012. The moderator and the owner each approve the exact image before anything is pinned or signed

## Context and problem

v0.1.0 shipped a one-step `argus-mint mint` that rendered, pinned and signed in one go (smk762/argus-mint#2;
CHANGELOG 0.2.0, "Changed (breaking)"). Approved templates bound what could be asked
([ADR-0002](0002-only-approved-catalogue-files-make-cards.md)), but nobody looked at the actual image before it was on
IPFS with a signed voucher, and a pin or a signature can't be taken back.

Two parties sign off a card: the moderator for the platform, and the owner, whose wallet the card is minted to
(commit 6062ddb; smk762/argus-mint#2, "Review gate"). The sources don't record a fuller rationale for requiring both.

## Decision drivers

- Nothing irreversible (an IPFS pin, a voucher) before a person has seen the image (commit 6062ddb).
- Each role must not be able to act as the other: the moderator by bearer token, the owner by a wallet signature
  (smk762/argus-mint#2, "HTTP service").
- An approval must be of these bytes, not of a draft that changed afterwards (commit 6062ddb).

## Considered options

1. **`draft` → `review` (moderator and owner each approve the image, bound to its sha256) → `publish`.** Chosen
   (commit 6062ddb; smk762/argus-mint#2).
2. **One-step `mint`.** The v0.1.0 behaviour, replaced as a breaking change (CHANGELOG 0.2.0, "Changed (breaking)").
3. **The moderator edits a card's text and style.** Rejected: "The owner, not the moderator, changes a card. The
   moderator only approves or rejects" (smk762/argus-mint#4).

## Decision

- `cards.check_publishable` refuses a draft that lacks either approval, was rejected, or whose files changed; a
  rejection closes that image; nothing reaches IPFS or a voucher before both approvals (CLAUDE.md "Hard rules", rule 9;
  smk762/argus-mint#2).
- The owner signs an EIP-4361 (SIWE) challenge naming the draft, the decision and the image hash. The signer must be the
  card's `to`; a nonce is single use, lives in memory and expires in 10 minutes (smk762/argus-mint#2; CLAUDE.md "Facts
  the code doesn't show", the service).
- Only the owner edits, by a signed challenge covering the sha256 of the canonical edit; an edit redraws the card and
  needs both approvals again (smk762/argus-mint#4; CLAUDE.md "Facts the code doesn't show").
- With `ARGUS_MINT_AUTO_MODERATE=1` the platform's checks (darkroom's image and text checks, the word filter) may stand
  in for the moderator; the owner always reviews. "The platform gates on safety, the owner on quality" (CHANGELOG
  0.2.0, "Auto-moderation"; CLAUDE.md "Hard rules", rule 9).
- Checked by `test_cli::test_publish_needs_both_approvals`, `::test_publish_refuses_a_changed_image`,
  `::test_rejection_closes_the_draft` and `test_server::test_owner_must_sign_with_the_cards_wallet` (CLAUDE.md "Must
  never happen").

## Consequences

- Good: every published image was seen and accepted by both parties, and the acceptance is bound to its bytes.
- Bad: publishing needs the owner present with their wallet. In a public drop the owner isn't known at review time,
  which smk762/argus-mint#47 leaves to a later phase.
- Bad: a server restart voids open SIWE challenges (CLAUDE.md "Facts the code doesn't show").

## When to revisit

The public-drop phase of smk762/argus-mint#47, where "the owner isn't known at review time in a public drop".

## Sources

- Commit 6062ddb (2026-11-09), draft/review/publish; smk762/argus-mint#2, the v0.2.0 release.
- smk762/argus-mint#4, owner edits; commit 451efff, auto-moderation.
- smk762/argus-mint#47, phases.
- CLAUDE.md "Hard rules", rule 9, "Must never happen", "Facts the code doesn't show"; CHANGELOG.md 0.2.0.

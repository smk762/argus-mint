---
status: proposed
date: 2026-12-25
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [training, teasers, samples, access, privacy]
---

# 0018. Training images and records need the moderator token; background and sample images stay open

## Context and problem

Three kinds of image exist only for the moderator to work with: an identity's training candidates, a scene's
backgrounds and a template's samples. All three were served to anyone who could reach the server.
[ADR-0016](0016-drafts-and-their-images-are-readable-without-a-token.md) kept drafts open because their owners have no
token. That reason doesn't apply here, and it left these images undecided.

An audit asked for the token on candidate images (audit pack `pack-argus-mint-651241ed02`). argus-assay loaded them
with a plain `<img src>`, which can't send one, so that had to change first (smk762/argus-assay#128).

## Decision drivers

- A candidate can show a real person's likeness. Their consent record covers training
  ([ADR-0014](0014-identity-references-need-cleared-provenance-and-consent.md)), not being shown to anyone who asks.
- A background is an empty setting. The one a teaser uses already shows in that teaser's draft, which is open.
- A sample is a trial card from a template. `GET /templates` already lists every template, unapproved ones included.

## Considered options

1. **Token for candidate images and the training record that describes them.** Chosen.
2. **Token for all three kinds of image.** Rejected: while drafts and templates are open it hides only unused settings
   and the trial images. It would also need the token on the background and sample lists and on
   `POST /frames/{id}/{version}/preview` (which draws a frame on any sample's art), and new image loading in
   argus-assay.
3. **Leave all three open.** Rejected for candidates, for the first driver above.
4. **Token for candidate images, with the record open but for its captions and errors.** Rejected: a field added to the
   record later would be public until someone remembered to hide it.

## Decision

`GET /projects/{id}/identities/{identity}/{version}/training/candidates/{n}` calls `require_token` before it looks
anything up, so a refusal doesn't say whether a candidate exists. Checked by
`test_audit_training::test_a_candidate_image_needs_the_moderator_token` (INVARIANTS.md).

The training record (`GET .../training`) needs the token too, by the same check
(`::test_the_training_record_needs_the_moderator_token`). It holds no images, but it does hold the training images'
captions, which can describe a real person, and each run's error, which can say that someone's consent was revoked or
has expired. `GET /projects/{id}` already keeps consent problems from a caller without the token. The whole record is
closed rather than those fields alone, so a field added later isn't public by default, and only the moderator acts on
training.

Background and sample images, and their lists, stay open.

## Consequences

- Good: a consented person's likeness in training renders, and what is written about it, is shown to the moderator
  only.
- Bad: an older argus-assay shows no training until it is updated: candidate images need smk762/argus-assay#135, and
  the record needs smk762/argus-assay#137.
- Bad: nobody can follow a training's progress without the token.
- Bad: anyone who can reach the server can see a teaser project's settings, rejected and unused ones included, and
  trial cards from unapproved templates.

## When to revisit

If a server the public can reach must keep unreleased teasers private. Locking backgrounds and samples alone wouldn't
do that: drafts would have to be closed as well (ADR-0016).

## Sources

- The owner's decision of 2026-12-25; audit pack `pack-argus-mint-651241ed02`; this change's PR.
- smk762/argus-assay#128, #135, #137; ADR-0014; ADR-0016; docs/api.md.
- smk762/argus-mint#155, whose review found that this record first described the training record wrongly, as holding
  no more than requests, hashes and scores, and left it open.

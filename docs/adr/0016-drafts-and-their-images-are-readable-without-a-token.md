---
status: proposed
date: 2026-12-25
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [drafts, review, access]
---

# 0016. Drafts and their images are readable without a token, whatever their status

## Context and problem

`GET /drafts`, `GET /drafts/{id}`, `GET /drafts/{id}/image` and `GET /drafts/{id}/art` need no token, and they answer
for every status, `pending` and `rejected` included (docs/api.md "Drafts"). `GET /projects` and `GET /projects/{id}`
do hide drafts from a caller without the moderator token, so an audit asked whether open draft reads were intended
(audit pack `pack-argus-mint-65672a9b3a`). The docs didn't say.

## Decision drivers

- The owner has to see the exact image before approving it
  ([ADR-0012](0012-moderator-and-owner-approve-the-exact-image-before-publish.md)).
- The owner has no token. They prove who they are only by signing a challenge for one decision (docs/api.md "Auth").

## Considered options

1. **Leave draft reads open.** Chosen.
2. **Put unapproved drafts and their images behind the moderator token.** Rejected: an owner could no longer see the
   card they are asked to approve. It would first need a way for owners to sign in to read.
3. **Leave reads by id open, and list unapproved drafts only for the moderator token.** Rejected on 2027-01-02: ids are
   random, so an owner with a link could still read their draft, but argus-assay's review queue loads the list without
   a token and would lose its pending and rejected drafts. docs/api.md says to put access control in front instead.

## Decision

The four draft reads above stay open for every status. A client must not present a pending draft as private.

This covers drafts (cards and teasers) only. It doesn't cover:

- Training candidate images. They can show a real person who consented to training, and they are to need the
  moderator token once argus-assay sends it (smk762/argus-assay#128).
- `GET /posts/ready`, which needs the poster or moderator token.
- Background and sample images, which are also open today. This record doesn't decide whether they should be.

## Consequences

- Good: an owner can review from any client, with nothing but their wallet.
- Bad: anyone who can reach the server can see drafts before they are approved, and rejected ones, including a
  teaser's image and quote. Limiting who sees them means limiting who can reach the server; `argus-mint serve` listens
  on 127.0.0.1 by default.

## When to revisit

If owners get a way to sign in for reads, or if unapproved teasers must stay private on a server the public can reach.

## Sources

- The owner's decision of 2026-12-25, on audit pack `pack-argus-mint-65672a9b3a`; this change's PR.
- The owner's decision of 2027-01-02 on option 3, on audit pack `pack-argus-mint-02ab41fad8`.
- docs/api.md "Auth" and "Drafts"; ADR-0012; smk762/argus-assay#128.

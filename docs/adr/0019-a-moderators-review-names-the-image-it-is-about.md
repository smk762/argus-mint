---
status: proposed
date: 2026-12-29
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [review, wire]
---

# 0019. A moderator's review must name the image it is about

## Context and problem

Both reviewers approve one exact image
([ADR-0012](0012-moderator-and-owner-approve-the-exact-image-before-publish.md)). The owner's signed challenge names
it. The moderator's request could name it since wire 1.23, as `image_sha256`, but didn't have to. Without it, the
decision counted for whatever image the draft had when the request arrived. If the owner changed the card's text while
the moderator was looking at it, the moderator approved an image they had never seen.

## Considered options

1. **Require `image_sha256` from the moderator.** Chosen.
2. **Keep it optional.** Rejected: whether the rule holds would depend on each client remembering to send it.

## Decision

`POST /drafts/{id}/review` with `role: "moderator"` and no `image_sha256` is refused (422), for approvals and
rejections. The owner may still leave it out. This breaks clients that don't send it, so the wire version goes to 2.0.

## Consequences

- Good: a moderator's decision over HTTP is always about the image their client showed.
- Not covered: `argus-mint review` takes no hash. It records the image in the draft directory when it runs.
- Bad: a client that knows only wire 1.x stops working or warns. argus-assay has sent the hash since wire 1.23, but
  has to accept major 2 before this is deployed.

## Sources

- The owner's decision of 2026-12-29; docs/api.md "Drafts"; docs/review.md.

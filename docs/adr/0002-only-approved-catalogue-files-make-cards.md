---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [review, templates, frames, bios]
---

# 0002. Only approved templates, frames and bio templates make cards

## Context and problem

A template decides what the image model is asked ([ADR-0001](0001-render-only-from-a-template-and-fixed-list-variables.md)),
so the template itself has to be checked by a person before it renders anything that is published (commit a41fe96,
CLAUDE.md "Hard rules", rule 2). Frames and bio templates arrived a day later and shape the card just as much: a frame
is drawn onto every card that uses it, and a bio template prompts a language model (commits 6062ddb, 0efe320).

Reviewers still need to see what a draft template produces before approving it, so drafts must be renderable
somewhere without that output becoming a card (commit 6062ddb).

## Decision drivers

- Approval is a human step and has to be on record in the file (`approved_by`, `approved_at`) (commit a41fe96).
- A reviewer needs sample output from a draft (commit 6062ddb; CHANGELOG 0.2.0, "`argus-mint sample`").
- Retiring a file must not change what already-minted cards point at; see
  [ADR-0007](0007-leave-status-out-of-the-template-hash.md).

## Considered options

1. **A `draft | approved | retired` status on each catalogue file; only `approved` files make cards; drafts render
   to local files for review only.** Chosen (commit a41fe96 for templates; commit 6062ddb for frames; commit 0efe320
   for bio templates).

Not recorded: no other option is recorded as considered.

## Decision

- Templates, frames and bio templates each carry `status: draft | approved | retired`. Only `approved` templates
  render cards, only `approved` frames go on them, and only `approved` bio templates write their bios (CLAUDE.md
  "Hard rules", rule 2).
- Approval is recorded in the file as `approved_by` and `approved_at`. Approval over HTTP rewrites the YAML in place,
  keeping comments, and restores the file if it no longer validates (`catalogue.record_decision`; CHANGELOG 0.2.0,
  "Catalogue review over HTTP").
- `argus-mint sample` and `render.render_for_review` render drafts to local files only: never pinned, signed or
  minted (commit 6062ddb; CLAUDE.md "Hard rules", rule 2).
- With a darkroom configured, the server refuses (409) to approve a template that `darkroom.check_template` finds
  problems in (CLAUDE.md "Facts the code doesn't show", darkroom).
- The same status flow covers teaser project files (smk762/argus-mint#48, #55); see
  [ADR-0013](0013-teasers-are-a-second-draft-kind-posting-and-minting-optional.md).
- Checked by `test_templates::test_non_approved_rejected`, `test_render::test_unapproved_template_never_reaches_darklight`,
  `test_frames::test_draft_refuses_a_draft_frame` and `test_bios::test_bio_templates_are_reviewed_and_keep_the_name_out`
  (CLAUDE.md "Must never happen").

## Consequences

- Good: every input that shapes a published card has a named approver and date on record.
- Bad: catalogue approval over the API edits files the server serves, so those directories must be writable and an
  approval leaves a file change to commit (CLAUDE.md "Facts the code doesn't show", the service).
- Bad: an approved file can't be edited; a change is a new version and a new review.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Hard rules", rule 2 (templates).
- Commit 6062ddb (2026-11-09), frames and `argus-mint sample`; commit 0efe320 (2026-11-09), bio templates;
  smk762/argus-mint#2.
- smk762/argus-mint#48, #55, project files reviewed the same way.
- CLAUDE.md "Must never happen", "Facts the code doesn't show"; CHANGELOG.md 0.2.0.

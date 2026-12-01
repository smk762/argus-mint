---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [render, safety]
---

# 0003. Retry a safety rejection with a new deterministic seed; never loosen the prompt or the check

## Context and problem

The image service screens every render, and an approved template will sometimes produce an image the safety check
rejects. Something has to happen next. Editing the prompt or skipping the check would publish output that no reviewer
approved and that the provenance can't reproduce (commit a41fe96, CLAUDE.md "Hard rules", rules 3 and 7).

## Decision drivers

- What renders must be what was reviewed ([ADR-0001](0001-render-only-from-a-template-and-fixed-list-variables.md),
  [ADR-0002](0002-only-approved-catalogue-files-make-cards.md)).
- Renders are reproducible from template, variables and seed (CLAUDE.md "Hard rules", rule 7).
- Not every darkroom outcome is a safety rejection: `refused` means pre-flight judged the template text, so "another
  seed can't help" (CLAUDE.md "Facts the code doesn't show", darkroom).

## Considered options

1. **Retry with a new seed derived deterministically from the original, up to the template's `max_attempts`,
   recording every attempt.** Chosen (commit a41fe96; commit 1211630, "`render`").

Not recorded: no other option is recorded as considered.

## Decision

- A safety rejection is retried with `derive_seed(seed, n)` (sha256-derived) up to `max_attempts`. The prompt is never
  changed and the check is never disabled. Every attempt's seed and outcome is recorded (CLAUDE.md "Hard rules",
  rule 3; CHANGELOG 0.1.0, "M3 clients").
- darkroom outcomes map onto this: `passed` is accepted; `review` is a safety rejection unless `accept_review`;
  `deleted`/`omitted` are safety rejections and retried; `refused` and `failed` are errors and stop at once. Transport
  retries belong inside the client (CLAUDE.md "Facts the code doesn't show", darkroom).
- The same rule covers bios (a flagged or numeric reply is retried; smk762/argus-mint#2, #54), background renders and
  identity-training candidates (CLAUDE.md "Must never happen", rules 1 and 3 rows).
- Checked by `test_render::test_retries_safety_rejections_with_new_seeds` and
  `test_darkroom::test_safety_outcomes_retry_with_new_seeds` (CLAUDE.md "Must never happen").

## Consequences

- Good: a published image always comes from the reviewed prompt, and the seed that made it is on record.
- Bad: a template whose output is rejected often burns GPU time on retries and can fail after `max_attempts`; the fix is
  a new template version, not a looser request.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Hard rules", rule 3.
- Commit 1211630 (2026-11-08), M3 render client.
- smk762/argus-mint#2 (bios), #54 (numeric bios retried).
- CLAUDE.md "Must never happen", "Facts the code doesn't show"; CHANGELOG.md 0.1.0.

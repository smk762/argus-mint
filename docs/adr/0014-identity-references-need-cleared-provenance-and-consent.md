---
status: proposed
date: 2026-11-18
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [teasers, identities, consent, privacy]
---

# 0014. An identity's references need cleared provenance, and a real person needs a consent record

## Context and problem

A teaser identity keeps its look through a LoRA trained on reference images (smk762/argus-mint#47, #50). Teasers are
public, so a reference whose source isn't cleared, or one showing a real person who hasn't agreed, would put that image
or person into public output (smk762/argus-mint#59). Consent can also be withdrawn after an identity is approved
(smk762/argus-mint#59, "Training").

## Decision drivers

- "Photo references are allowed. Their provenance is a cortex `Provenance`, and real-person references need a valid
  `ConsentRecord`" (smk762/argus-mint#48).
- Teasers are public, so only cleared kinds can be approved (smk762/argus-mint#59).
- Consent records name people and must never be served or logged (smk762/argus-mint#59).

## Considered options

1. **Each reference carries an argus-cortex `Provenance`, checked with cortex's own models; only cleared kinds; a
   `consented` reference needs a `ConsentRecord` that binds the image and covers training today.** Chosen
   (smk762/argus-mint#59).
2. **A `generated` / `licensed` / `personal` label with a `consent` id.** The earlier shape,
   replaced by option 1 (smk762/argus-mint#59). No reason beyond the replacement is recorded.

## Decision

- `references.py` checks every reference on save and before an identity is approved (409). Only `stock`, `synthetic`
  and `consented` are approved (`CLEARED_KINDS`) (smk762/argus-mint#59).
- A `consented` reference needs its record at `ARGUS_MINT_CONSENT_DIR/<release_sha256>.json`; the record must match the
  release the provenance names, list the image's sha256, and cover `training` of the subject's face today: not
  revoked, signed, not expired (smk762/argus-mint#59).
- Records are read fresh each time, so a revocation counts at once. They are never served or logged; problems name the
  file and cortex's refusal code, never the subject (smk762/argus-mint#59).
- Training checks references again whenever it uses them; a held-out reference never reaches training
  (smk762/argus-mint#58, #59; CLAUDE.md "Must never happen").
- Checked by `test_references::test_uncleared_and_invalid_provenance_are_refused`,
  `::test_a_consented_reference_needs_a_valid_record_that_binds_it` and
  `test_training::test_references_are_checked_again_whenever_training_uses_them` (CLAUDE.md "Must never happen").

## Consequences

- Good: no public teaser is built on an uncleared image or an unconsented person, and a revocation stops training at
  once.
- Bad: `references.py` isn't pure, because importing argus-cortex loads its HTTP clients (CLAUDE.md "Layout";
  smk762/argus-mint#59).
- Gap: that no route serves a consent record is only partly tested (CLAUDE.md "Must never happen", consent row).

## When to revisit

Not recorded.

## Sources

- smk762/argus-mint#47 (2026-11-18), the teaser epic; #48 (references and consent); #50, #58 (training); #59
  (cortex `Provenance` and consent, replacing the earlier label shape).
- CLAUDE.md "Must never happen", "Layout".

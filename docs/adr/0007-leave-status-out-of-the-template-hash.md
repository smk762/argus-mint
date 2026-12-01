---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [templates, hashing]
---

# 0007. Leave `status` out of the template hash, and keep the approval in it

## Context and problem

A card's provenance names the template that made it by id, version and hash. Templates move through `draft`,
`approved` and `retired` ([ADR-0002](0002-only-approved-catalogue-files-make-cards.md)). If the hash covered the
status, retiring a template would change the hash every card made from it carries, and those cards could no longer be
matched to the file (commit a41fe96, CLAUDE.md "Settled decisions").

## Decision drivers

- Cards already minted keep a matching template hash (CLAUDE.md "Must never happen", rule 7 rows).
- Who approved a template, and when, is part of what a card's provenance attests (commit a41fe96).

## Considered options

1. **keccak256 of the canonical JSON of the template minus `status`; `approved_by` and `approved_at` included.**
   Chosen (commit a41fe96).

Not recorded: no other option is recorded as considered.

## Decision

- `Template.hash` dumps the template without `status` and hashes its canonical JSON (`src/argus_mint/templates.py`;
  CLAUDE.md "Settled decisions").
- `approved_by` and `approved_at` stay in the hash. Approving a draft therefore changes its hash, so a library entry
  is checked against the approved template with the hash set aside (CLAUDE.md "Facts the code doesn't show", "Hash
  stability").
- Fields added to templates later (`models`, `guidance`, sampling overrides and the like) are left out while unset, as
  in [ADR-0006](0006-hash-canonical-metadata-image-and-provenance-only.md).
- Checked by `test_templates::test_hash_ignores_status_but_not_content` and
  `test_library::test_models_are_a_reviewed_choice_and_old_hashes_hold` (CLAUDE.md "Must never happen").

## Consequences

- Good: retiring a template is safe for cards already minted.
- Bad: a draft's hash is not its approved hash, which the library check has to account for.

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "Settled decisions".
- CLAUDE.md "Must never happen", "Facts the code doesn't show"; CHANGELOG.md 0.1.0 ("template hash excludes
  `status`").

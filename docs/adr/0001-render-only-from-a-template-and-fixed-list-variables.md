---
status: proposed
date: 2026-11-08
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [render, safety, templates]
---

# 0001. Render only from a template id and variables picked from its fixed lists

## Context and problem

argus-mint renders art for tokens anyone can see, through an image model (darklight, served by argus-darkroom). If a
caller could pass a prompt, any text a player or consumer typed would reach the model, and the template review that
argus-mint relies on would review nothing (CLAUDE.md "Hard rules", rule 1; commit a41fe96). "Free-text prompts" are
listed as out of scope from the first commit (commit a41fe96, CLAUDE.md "What this is").

The same question came back with LLM bios: a card has a free-text name, and a bio writer that saw the name would be a
model reading free text (commit 0efe320; smk762/argus-mint#2).

## Decision drivers

- Reviewed templates only mean something if nothing else reaches the model (CLAUDE.md "Hard rules", rules 1 and 2).
- Renders must be reproducible from public data: same template version, variables and seed give the same request
  (CLAUDE.md "Hard rules", rule 7; smk762/argus-mint#15).
- Cards carry free text (a name, display text) that has to go somewhere (commit 0efe320).

## Considered options

1. **A template id plus variables, each from that template's fixed list; free text only in metadata and drawn on the
   image.** Chosen (commit a41fe96).

Not recorded: no other option is recorded as considered.

## Decision

- A render request is a template id and version plus variables. `templates.fill` rejects a value outside the list, a
  missing key or an extra key (CLAUDE.md "Hard rules", rule 1).
- Free text (the card name, consumer display text) may appear in metadata and on the card image, never in a model
  request (CLAUDE.md "Hard rules", rule 1).
- The bio writer sees only the variables and a literal `{name}` token; the name is substituted afterwards in
  `bios.write_bio` (commit 0efe320; smk762/argus-mint#2, "Bios").
- Provenance records the variables (from the fixed lists, so no free text is added), checkpoint and LoRAs, so the
  request can be rebuilt from public metadata (smk762/argus-mint#15).
- Checked by `test_templates::test_value_outside_list_rejected`, `::test_missing_and_extra_variables_rejected` and
  `test_bios::test_name_goes_in_after_the_model_and_never_to_it` (CLAUDE.md "Must never happen").

## Consequences

- Good: what a model can be asked is bounded by reviewed files; `argus-mint preflight` and `darkroom.check_template`
  can check every combination before approval (CHANGELOG 0.1.0; CLAUDE.md "Facts the code doesn't show").
- Good: a card's render can be rebuilt from its public provenance (smk762/argus-mint#15).
- Bad: a new look needs a new or edited template and a review, not a request parameter.
- Bad: free text on the image and in metadata still needs its own screening; the word filter covers names and display
  text (CHANGELOG 0.2.0, "Auto-moderation").

## When to revisit

Not recorded.

## Sources

- Commit a41fe96 (2026-11-08), CLAUDE.md "What this is" and "Hard rules", rule 1.
- Commit 0efe320 and smk762/argus-mint#2 (2026-11-09), card text slots and LLM bios.
- smk762/argus-mint#15, provenance records the render's choices.
- CLAUDE.md "Must never happen"; CHANGELOG.md 0.1.0 and 0.2.0.

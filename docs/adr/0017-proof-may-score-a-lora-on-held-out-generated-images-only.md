---
status: proposed
date: 2026-12-25
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [training, identities, evaluation]
---

# 0017. Proof may score an identity's LoRA against held-out generated images only

## Context and problem

Training an identity renders candidates from its prompt. `select` keeps the closest ones, trains on most of them and
holds the rest out as proof's references. References the identity itself marks `held_out` join them (docs/projects.md
"The steps"). An identity that marks none is therefore scored only against images from the same checkpoint and prompt
as its training set.

An audit pointed out that such a score shows the LoRA agrees with its generator, not that it matches an independent
reference, and recommended allowing only real references (audit pack `pack-argus-mint-57d92f0061`).

## Decision drivers

- An identity may have no real references at all: its look can be defined by its prompt alone.
- A held-out image must never be one the LoRA was trained on (INVARIANTS.md "A held-out reference is used in
  training").

## Considered options

1. **Allow generated held-out images as the only references, and add the identity's own when it marks any.** Chosen.
2. **Accept only real, cleared references.** Rejected: an identity that has none could never be trained.

## Decision

`_select` in `training.py` keeps holding out `training.held_out` generated candidates, and `evaluate` may pass a LoRA
on those alone. `check_held_out` still refuses any reference that is a training image, by sha256.

The training record shows which case applies: `selection.held_out` lists the generated images, and
`selection.held_out_sha256` covers every reference used. It has more entries when the identity's own were added.

## Consequences

- Good: an identity defined only by its prompt can be trained, evaluated and pinned.
- Bad: for such an identity, a pass means the LoRA reproduces the look its checkpoint gives the prompt. It is not
  evidence of likeness to a real person or an outside design. An identity that has to match one should mark some of
  its references `held_out`.
- A person still reviews the pinned identity version before it is used, and the moderator and the owner review every
  teaser's image.

## When to revisit

If a LoRA that passed on generated images alone turns out not to hold its identity in teasers, or if proof can report
the two kinds of reference separately.

## Sources

- The owner's decision of 2026-12-25, on audit pack `pack-argus-mint-57d92f0061`; this change's PR.
- docs/projects.md "The steps" and "The record"; `src/argus_mint/training.py`; INVARIANTS.md.

# CLAUDE.md — argus-mint

This file holds only what no check catches. Rules a check enforces are in [INVARIANTS.md](INVARIANTS.md): a failing
test there names its row. Decisions and their reasons are in [docs/adr/](docs/adr/README.md); read the relevant one
before reversing a decision, and record a new one as a new ADR. How a module works is in its docstring. Human-facing
usage is in [README.md](README.md).

## What this is

Provenance tokens for game assets: a Python package (and an HTTP service, `argus-mint serve`) plus Foundry contracts
that render art from reviewed templates through darkroom, pin it to IPFS, mint transferable **Card**s and soulbound
**Deed**s, and anchor commit/reveal secrets and Merkle roots in a **Ledger** so anyone can verify a consumer's records.
First consumer: atlas-realms (smk762/argus-realms), which writes its own adapter.

**argus-mint has no game in it**, not even in names. It never knows about units, battles, hexes or coins: a consumer
supplies a template's variables, a record to show, and 32-byte leaf hashes. Out of scope: game rules/stats,
marketplaces, fungible tokens, staking or yield, free-text prompts, a frontend (only the JS verifier ships; the UIs
are argus-studio and argus-assay, clients of `argus-mint serve`).

## Argus suite
<!-- argus-suite: keep this block; argus-ci checks for it -->
This repo is part of the Argus suite. The suite map below lists every sibling and what it owns; check it before
building something a sibling may already do. **On every release, update this repo's row and capabilities in
argus-cortex's SUITE.md** (a PR to argus-cortex in the same release).

@../argus-core/SUITE.md

Not checked out? Read https://github.com/smk762/argus-cortex/blob/main/SUITE.md

## Hard rules (a change that breaks one is a bug)

Each has an ADR and rows in INVARIANTS.md; docstrings cite them by number.

1. **No raw prompts.** A render is a template id + variables picked from that template's fixed lists. Free text (the
   card name, display text) may appear in metadata and on the image, never in a model request.
2. **Only reviewed templates, frames and bio templates make cards.** `draft | approved | retired`; approval is a human
   step recorded in the file. Drafts render only for their reviewer, to local files: never pinned, signed or minted.
3. **Retry, don't loosen.** A safety rejection gets a new deterministic seed, up to `max_attempts`; never a changed
   prompt or a disabled check. Every attempt's seed and outcome is recorded.
4. **Tokens carry no power.** Metadata describes a record, never a number a game reads back as a stat; contracts have
   no hooks a game calls to decide outcomes.
5. **Nothing pays out.** No fungible token, revenue share or staking; royalties, if any, are ERC-2981 on resale.
6. **Consumers' deterministic code never reads the chain.** The indexer copies chain state into the consumer's DB.
7. **Reproducible.** Same template version + variables + seed → same render request; metadata JSON is canonical. A
   new provenance or template field is left out while unset, so minted cards hash as before.
8. **Pure core.** `templates`, `metadata`, `merkle`, `vouchers`, `siwe` (and `_codec`, `projects`, `spoilers`) do no
   I/O; network code lives in thin, injectable clients behind `Protocol`s.
9. **Every card image is reviewed before it is published.** The moderator and the owner each approve the exact image
   (its sha256) before anything is pinned or signed. `ARGUS_MINT_AUTO_MODERATE=1` lets the platform's checks stand
   in for the moderator; the owner always reviews, and only by SIWE (the moderator never edits).

## Must never happen (gaps)

Rows no check fully covers yet; they need a check, not more prose. When one closes, move its row to INVARIANTS.md
with its first cell unchanged. A rule about code shape (a banned import or API) can go in argus-ci's suite-rules
catalogue instead of a test here.

| Must never happen | Enforced by |
|---|---|
| A consumer's deterministic code reads the chain | Consumer-side, in each consumer: argus-realms' `tests/test_deterministic_imports.py` (its rules and tick engine import no chain, network or database client; smk762/argus-realms#19). A new consumer adds the same |
| A spoiler's text appears in a response, draft, fixture or log | **Partial**: `test_server_projects::test_example_project_trips_the_spoiler_rule_by_number_only` (responses name rule numbers only) |
| A consent record (it names a person) is served, or its subject appears in a problem | **Partial**: `test_references::test_a_missing_or_broken_record_is_a_problem_that_names_no_one`; no route reads `CONSENT_DIR` except the check |
| A frame capture loads anything from the network | **Partial**: `test_audit_frames::test_the_route_refuses_every_non_file_url`, `::test_playwright_render_aborts_network_and_websocket_requests_and_fails` (fake Playwright context; Chromium isn't a test dependency); `test_project_frames::test_the_example_frame_records_the_sources_it_was_captured_from` |
| A teaser's stage is worked out anywhere but mint (a client computes it) | **Partial**: mint serves it (`test_teasers::test_the_tracker_reports_each_teasers_stages_from_the_files_and_drafts`); the client side is argus-assay's to check |

Also unchecked: library thumbnails are previews only, never a card's image.

## Judgment calls

- Contracts are not upgradeable: a new version is a new deployment.
- Real teaser projects, consent records, training runs and anchors live outside the repo (`ARGUS_MINT_PROJECTS_DIR`,
  `ARGUS_MINT_CONSENT_DIR`, `ARGUS_MINT_TRAINING_DIR`, `ARGUS_MINT_ANCHORS_DIR`); only the neutral
  `projects/example-teasers` is committed.
- No explorer API key is needed to run anything: keep deploy, mint, reads and indexing on plain JSON-RPC.
- Forge tests: `sha256(...)` and `ecrecover` are precompile *calls*, so they consume a pending `vm.prank` /
  `vm.expectRevert`. Compute hashes before the cheatcode.
- Every tag (pre-releases too) needs a Keep a Changelog section in CHANGELOG.md; each milestone ends with a
  pre-release tag. Versions come from git tags (`hatch-vcs`).

## Commands

Set up with `uv sync --locked --all-extras` (plain pip test environment: `pip install -r requirements-test.txt`).
`make help` lists the targets. `make check` (lint, test, forge-test, verifier-test) must be green at the end of every
milestone. After a change, regenerate and commit what it touches in the same commit: `make cli-docs` (CLI), `make abi`
(contracts), `make schema` (wire), `make env-example` (a setting in `src/argus_mint/declared.py`), `make lock`
(dependencies; the same pins go in `requirements-test.txt`), `scripts/py_fixtures.py` (forge fixtures),
`scripts/api_fixture.py` (`fixtures/api/`, when responses change shape).
Foundry lives in `~/.foundry/bin` (the Makefile finds it there); Node in `~/.local/bin`.

## Branches

`dev` is the default branch and the base for every PR. Cut feature branches from `origin/dev` and bring them up to date by merging `origin/dev`, never `main`. Never open a PR against `main` or push work to it directly: `main` must never be ahead of `dev`. A release fast-forwards `main` to a `dev` commit that passed CI (`git push origin origin/dev:main`), then tags it. If `main` is protected and needs a PR, merge the release PR, then immediately merge `main` back into `dev` so the merge commit is not left on `main` alone.

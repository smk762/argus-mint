# Architecture decision records

argus-mint's own decisions, one per file, in the MADR format that argus-cortex's
[ADR-0001](https://github.com/smk762/argus-cortex/blob/dev/docs/adr/0001-record-architecture-decisions.md) sets out.
Suite-wide decisions live in argus-cortex's [`docs/adr/`](https://github.com/smk762/argus-cortex/tree/dev/docs/adr).

Start a new record from [`0000-template.md`](0000-template.md) with the next free number, and add it to this table. An
accepted ADR is never edited: a change of mind is a new ADR that supersedes it, and only the old one's `status` and
`superseded-by` change.

The records below were backfilled from CLAUDE.md, the CHANGELOG and merged PRs (smk762/argus-mint#90). Each stays
`proposed` until a person accepts it. ADRs 0001 to 0014 cite sections CLAUDE.md no longer has ("Settled decisions", "Facts
the code doesn't show", "Layout") and "Must never happen" rows now in [INVARIANTS.md](../../INVARIANTS.md): read them in
`git show af784fb:CLAUDE.md`.

| ADR | Title | Status | Date |
|---|---|---|---|
| [0001](0001-render-only-from-a-template-and-fixed-list-variables.md) | Render only from a template id and variables picked from its fixed lists | proposed | 2026-11-08 |
| [0002](0002-only-approved-catalogue-files-make-cards.md) | Only approved templates, frames and bio templates make cards | proposed | 2026-11-08 |
| [0003](0003-retry-safety-rejections-with-new-seeds-never-loosen.md) | Retry a safety rejection with a new deterministic seed; never loosen the prompt or the check | proposed | 2026-11-08 |
| [0004](0004-tokens-carry-no-power-and-nothing-pays-out.md) | Tokens carry no power, and nothing pays out | proposed | 2026-11-08 |
| [0005](0005-consumers-deterministic-code-never-reads-the-chain.md) | A consumer's deterministic code never reads the chain; the indexer copies chain state into its database | proposed | 2026-11-08 |
| [0006](0006-hash-canonical-metadata-image-and-provenance-only.md) | Hash canonical metadata over image and provenance only, and leave unset fields out | proposed | 2026-11-08 |
| [0007](0007-leave-status-out-of-the-template-hash.md) | Leave `status` out of the template hash, and keep the approval in it | proposed | 2026-11-08 |
| [0008](0008-sha256-commitments-and-openzeppelin-merkle-leaves.md) | Use sha256 for Ledger commitments and OpenZeppelin `StandardMerkleTree` leaves for anchors | proposed | 2026-11-08 |
| [0009](0009-name-the-contracts-card-and-deed-with-no-game-words.md) | Name the contracts `Card`, `Deed` and `Ledger`, with no game words | proposed | 2026-11-08 |
| [0010](0010-target-base-with-keyless-json-rpc.md) | Target Base, reached over plain JSON-RPC with no explorer key | proposed | 2026-11-08 |
| [0011](0011-pin-openzeppelin-5-4-0-and-cancun-together.md) | Pin OpenZeppelin Contracts at v5.4.0 and `evm_version = "cancun"`, and move them together | proposed | 2026-11-08 |
| [0012](0012-moderator-and-owner-approve-the-exact-image-before-publish.md) | The moderator and the owner each approve the exact image before anything is pinned or signed | proposed | 2026-11-09 |
| [0013](0013-teasers-are-a-second-draft-kind-posting-and-minting-optional.md) | Teasers are a second kind of draft, and posting and minting are each optional after review | proposed | 2026-11-18 |
| [0014](0014-identity-references-need-cleared-provenance-and-consent.md) | An identity's references need cleared provenance, and a real person needs a consent record | proposed | 2026-11-18 |
| [0015](0015-publish-the-kubo-rpc-on-loopback-only.md) | Publish the Kubo RPC on 127.0.0.1 only, with no override of its address | proposed | 2026-12-06 |
| [0016](0016-drafts-and-their-images-are-readable-without-a-token.md) | Drafts and their images are readable without a token, whatever their status | proposed | 2026-12-25 |
| [0017](0017-proof-may-score-a-lora-on-held-out-generated-images-only.md) | Proof may score an identity's LoRA against held-out generated images only | proposed | 2026-12-25 |
| [0018](0018-only-training-candidates-need-the-moderator-token-among-working-images.md) | Training images and records need the moderator token; background and sample images stay open | proposed | 2026-12-25 |
| [0019](0019-a-moderators-review-names-the-image-it-is-about.md) | A moderator's review must name the image it is about | proposed | 2026-12-29 |
| [0020](0020-refuse-an-unlisted-host-on-every-request.md) | Refuse an unlisted Host on every request, and trust mint's own service names | proposed | 2027-01-01 |

`0000-template.md` is the template, not a decision.

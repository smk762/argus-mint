# Drafts: from render to publish

A card starts as a **draft**: local files that nobody outside the service has seen. It becomes public only when it is **published**, after both reviewers approve it ([review.md](review.md)).

```
draft  →  review (moderator + owner)  →  publish (pin, metadata, signed voucher)  →  mint (on-chain, by the owner's wallet)
                                      ↘  post (a teaser, through argus-herald)
```

Publishing and posting are both optional, and either can come first.

## Making a draft

A draft is made from an **approved** template, with values picked from the template's fixed lists, plus optionally an approved frame and an approved bio template ([catalogue.md](catalogue.md)). The art comes from one of:

| Source | `renderer` | Notes |
|---|---|---|
| darkroom render | `darkroom` | the usual path: rendered on request through argus-darkroom's safety checks |
| library entry | `darkroom` | a portrait rendered earlier by `argus-mint library build`; no GPU needed. The draft records the entry in `library`. It's allowed only if the approved template renders exactly the request the entry was made from. |
| supplied image | `supplied` | CLI only (`draft --image`); auto-moderation always holds it |
| placeholder | `placeholder` | CLI dry runs only; can never be published |

Then, if a bio template was named, a language model writes the bio, and if a frame was named, the art is composited into it with the card's name, bio and display text.

Over HTTP: `POST /drafts` (moderator token). From the CLI: `argus-mint draft`. Both make the same record.

Each draft also records what made it, in `made_with`: `{"argus-mint": <version>}`, plus `"darkroom": <version>` when darkroom rendered the art for this draft (the version from darkroom's record of that render). Library and supplied drafts leave darkroom out. Drafts made before argus-mint recorded this have an empty `made_with`. A UI reads the "made with" line from here, not from `/health`, which reports the server running now.

## Draft status

`GET /drafts/{id}` and `GET /drafts` report a `status`, worked out from the reviews of the **current** image:

| Status | Meaning |
|---|---|
| `pending` | at least one reviewer hasn't decided on the current image, and nobody rejected it |
| `approved` | the moderator and the owner both approved the current image; ready to publish |
| `rejected` | a reviewer rejected the current image. It can't be reviewed or published; the owner may edit the card, which makes a new image and a new `pending` review |
| `published` | pinned and signed; edits and reviews are closed, though `argus-mint publish` can re-sign an expired voucher for the same contract and asset while unminted |

`awaiting` lists the roles that haven't reviewed the current image yet: `["moderator", "owner"]`, `["owner"]`, `["moderator"]` or `[]`. A UI uses it to show who is next. With auto-moderation on, a draft that passes the platform's checks starts with only `["owner"]` awaiting.

`GET /drafts?status=pending` filters by status, newest first, paged with `limit` (up to 200) and `offset`.

## What a draft records

`GET /drafts/{id}` returns `{id, status, awaiting, draft, published, posts}`. `posts` lists each recorded post of a teaser ([projects.md](projects.md#posting)), kept beside the draft in `posts.json`. The `draft` record holds:

| Field | What it is |
|---|---|
| `kind` | `card` (the default; drafts made before teasers are cards) or `teaser` ([projects.md](projects.md#teaser-drafts)) |
| `request` | the exact render request: template id, version and hash, prompt, negative prompt, checkpoint, LoRAs, sampling, size and the **final** seed. For a teaser, the template fields name the scene (a viewpoint teaser's background) or the identity (an inpainted figure), and `init_image` holds the sha256 of the background and mask it was painted on |
| `attempts` | every render attempt, in order (below) |
| `renderer` | `darkroom`, `supplied` or `placeholder` |
| `library` | the library entry id, when the art came from one |
| `asset_id`, `to` | the consumer's 32-byte asset id (`null` for a teaser), and the wallet the card is minted to (the owner, who signs the review) |
| `name`, `description`, `external_url`, `consumer` | metadata text. `description` defaults to the bio. A teaser has no `consumer` and is named `<title> T<n>` |
| `teaser` | for a teaser: its project and number, each linked file (project, teaser links, line, identity, scene) by id, version and hash, `presence`, the background's id and sha256, and the alt text |
| `frame` | the frame's id, version and hash, when framed |
| `bio` | the bio template (id, version, hash, model), the text, every writing attempt, and `edited` if a person changed it |
| `texts` | the consumer's display text by frame slot (class, stats…) |
| `style` | the owner's styling of the frame ([customise.md](customise.md)) |
| `art_sha256`, `image_sha256` | the unframed render and the finished card image (equal when unframed) |
| `reviews`, `edits`, `auto_check` | the review history ([review.md](review.md)) |
| `created_at` | when the draft was made |

`GET /drafts/{id}/image` is the card image the reviewers approve. `GET /drafts/{id}/art` is the unframed render.

## Attempts

darkroom checks every render. When its safety check rejects one, argus-mint **retries with a new seed**, derived deterministically from the first, up to the template's `max_attempts`. The prompt never changes between attempts, and the check is never turned off. Each attempt is recorded:

| Field | |
|---|---|
| `seed` | the seed of this attempt |
| `outcome` | `ok`, `safety_rejected` or `error` (`supplied` for a supplied image) |
| `ref` | darkroom's record id for the attempt |
| `detail` | darkroom's reason, for a rejection or error |
| `workflow` | darkroom's workflow `{name, sha256}`, when it said |

A darkroom error (it refused the template text, or failed) stops at once. If every attempt is rejected, no draft is made, and `POST /drafts` answers 422 with the attempts.

A bio is written the same way: a reply that darkroom's text check flags, or that is unusable, is rewritten, up to the bio template's `max_attempts`, and every attempt is kept in `bio.attempts`.

## Publishing

`POST /drafts/{id}/publish` (moderator token), or `argus-mint publish`, takes an **approved** draft, a card or a teaser, and:

1. checks the art and card image still hash to what was reviewed, and that both reviewers approved;
2. pins the unframed art (framed cards only) and the card image to IPFS;
3. builds the canonical ERC-721 metadata. A card's `provenance` names the template, seed, attempt count, variables, checkpoint, LoRAs, frame, bio template and style. A teaser's names the teaser record instead ([projects.md](projects.md#minting)), and its asset id is derived from its project and number;
4. signs an EIP-712 mint voucher for the owner's address, with the metadata's content hash, a price (default 0) and a deadline (default: now plus `ARGUS_MINT_VOUCHER_TTL`, 3600 s).

The result goes in `published` on the draft: the signer, the render summary, the reviews, the metadata and its CID, the voucher, the signature and the typed data. A draft is pinned and published **once** via `POST /drafts/{id}/publish`; `argus-mint publish` keeps that record in `publish.json` and, once a voucher expires while the asset is unminted, can re-sign a new voucher for the same contract and asset id (replacing the expired voucher, signature and typed data in `publish.json`). Placeholder art is refused.

The CLI and a running server can share a drafts directory: each change to a draft holds a lock on it (`.lock` in its directory) from the read to the write, so two decisions at once are both kept, and a draft changed or published by the other while it was being pinned is refused.

**Signing again never makes a second card.** `argus-mint publish` signs a new voucher only once the last one has expired, for the same contract and asset id, and it replaces the old one in `publish.json`. The Card contract enforces the rest: it refuses an expired voucher (`VoucherExpired`) and mints each asset id once (`AssetAlreadyMinted`), so of all the vouchers ever signed for an asset, at most one is redeemed.

Nothing reaches IPFS or a voucher before both approvals. Minting itself happens on-chain, sent by the owner's wallet (or `argus-mint submit`).

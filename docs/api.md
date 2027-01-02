# HTTP API

`argus-mint serve` puts the card workflow behind HTTP for the suite's UIs (argus-studio's pages and argus-assay). It listens on `127.0.0.1:8108` by default. The server decides; a UI only shows what it says.

The request and response shapes are pinned in [schema/mint-wire.schema.json](https://github.com/smk762/argus-mint/blob/dev/schema/mint-wire.schema.json) (`argus-mint schema`). `GET /health` reports its `wire_version`; additive changes bump the minor, breaking ones the major. Recorded example responses live in [fixtures/api/](https://github.com/smk762/argus-mint/tree/dev/fixtures/api).

## Auth

| Who | How |
|---|---|
| anyone | reads (except where a route says otherwise), the frame layout and preview, owner challenges ([ADR-0016](adr/0016-drafts-and-their-images-are-readable-without-a-token.md), [ADR-0018](adr/0018-only-training-candidates-need-the-moderator-token-among-working-images.md)) |
| **moderator** | `Authorization: Bearer <ARGUS_MINT_MODERATOR_TOKEN>`. 403 if the server has no token set, 401 if it's wrong |
| **poster** | `Authorization: Bearer <ARGUS_MINT_POSTER_TOKEN>` (argus-herald's). Accepted by `GET /posts/ready` and `POST /drafts/{id}/posted`, where the moderator token works too; every other route refuses it (401). It must differ from the moderator token |
| **owner** | a signed EIP-4361 challenge from the wallet the card is minted to (`message` + `signature` in the body). See [review.md](review.md) |

Writes from a browser origin the server wasn't told about (`ARGUS_MINT_CORS_ORIGINS`) are refused, and with `ARGUS_MINT_READ_ONLY` every write is. Server-to-server calls send no `Origin` and are allowed. A page mint serves itself (`/docs`) may write when it is opened by IP address or `localhost`; under any other name, that name must be in both `ARGUS_MINT_TRUSTED_HOSTS` and `ARGUS_MINT_WRITE_HOSTS` (comma-separated, no port).

Every request, reads and `/health` included, is a `403` `{"detail": "untrusted Host"}` unless its `Host` is an IP address, `localhost` or a name in `ARGUS_MINT_TRUSTED_HOSTS` (comma-separated, no port). The compose service names `mint` and `argus-mint` must be listed like any other. Otherwise a web page could point its own domain name at mint (DNS rebinding) and read unreleased drafts ([ADR-0020](adr/0020-refuse-an-unlisted-host-on-every-request.md)).

## Errors

Errors are JSON `{"detail": …}`. `detail` is usually a sentence; a failed render or bio is an object with the attempts.

| Code | Meaning |
|---|---|
| 400 | malformed id |
| 401 / 403 | missing or wrong token; bad, reused or expired challenge; signer isn't the owner |
| 404 | no such draft, template, frame, bio, sample or library entry |
| 409 | the state doesn't allow it: already reviewed, rejected, published, not approved, nothing changed, darkroom can't render the template |
| 422 | the request is invalid (a value outside a template's list, an unknown slot, a past deadline), or a draft's render/bio attempt loop ended without a usable result (`{error, attempts}` when every render attempt is rejected or darkroom errors mid-attempt; `{error, bio_attempts}` when every bio attempt fails checks) |
| 502 | a backend (darkroom, the bio writer, IPFS) failed outside a draft's attempt loop (for example template checks, bio-writer transport errors, or IPFS pinning) |
| 503 | the server isn't configured for this (no darkroom, writer, SIWE domain, signer, IPFS or Card) |

## Health

| Endpoint | Returns |
|---|---|
| `GET /health` | `version`, `wire_version`, `read_only`, `network`, `chain_id`, `card`, `consumer`, `reviewers`, `siwe_domain`, `capabilities`, and `backends` (does darkroom, the writer and IPFS answer). Since wire 1.18 the same body is argus-cortex's `ServiceHealth`: `service_version`, `status` (`ok`, or `degraded` when a configured backend doesn't answer; the route is 200 either way), `started_at`, `wire`, `checks` (one per configured backend), `build`, `peer`. `?checks=0` skips the checks |

`capabilities` tells a UI which controls to enable:

| Capability | True when |
|---|---|
| `create_drafts` | moderator token set, not read-only, and darkroom configured or a library served |
| `write_bios` | as above, with darkroom and a bio writer |
| `moderate` | moderator token set, not read-only |
| `owner_review`, `edit_text` | SIWE domain set, not read-only |
| `publish` | moderator token, IPFS, a signer and the Card address set, not read-only |
| `sample` | moderator token and darkroom, not read-only |
| `review_catalogue` | moderator token, catalogue directories writable, not read-only |
| `library` | a pre-rendered library is served |
| `check_templates` | a darkroom is configured to check templates against |
| `auto_moderate` | auto-moderation is on |
| `author_catalogue` | moderator token set, projects directory writable, not read-only |
| `backgrounds` | moderator token and darkroom, not read-only |
| `teasers` | moderator token set, not read-only (painting an embodied identity in also needs darkroom) |
| `post` | a poster or moderator token set, not read-only |
| `identity_training` | moderator token, darkroom, curator, lens, forge and proof, the shared exports and LoRA directories, not read-only |
| `identity_check` | proof configured, not read-only: an embodied identity's teasers are scored against its references |

## Catalogue

See [catalogue.md](catalogue.md).

| Endpoint | Auth | |
|---|---|---|
| `GET /templates` | | every template file, any status: `{hash, file, combinations, template}` |
| `GET /templates/{id}/{version}/check` | | `{template, ok, problems}`: what would make darkroom refuse it. 503 without a darkroom |
| `GET /frames` | | every frame: `{hash, file, width, height, frame}` |
| `GET /frames/{id}/{version}/overlay` | | the overlay PNG |
| `GET /bios` | | every bio template: `{hash, file, bio}` |
| `POST /templates/{id}/{version}/review` | moderator | `{decision: "approve" \| "retire", by}`; writes it into the YAML. A template darkroom can't render isn't approved (409) |
| `POST /frames/{id}/{version}/review` | moderator | the same, for a frame |
| `POST /bios/{id}/{version}/review` | moderator | the same, for a bio template |

## Teaser projects

See [projects.md](projects.md): `GET /projects`, `GET /projects/{id}`, `POST /projects/{id}/files/{kind}/{item}/{version}` (save a draft, teaser links included), and `POST /projects/{id}/files/{kind}/{item}/{version}/review`. Writes need the moderator token. Without the moderator token, `GET /projects/{id}` omits draft files and spoiler-held files, replaces each reference to a real person with `{"provenance": {"kind": "consented"}}` (omitting `file`, `sha256`, `source`, `license`, `subject` and `release_sha256`), and empties `checks.problems`.

Backgrounds and teaser drafts ([projects.md](projects.md#backgrounds)):

| Endpoint | Auth | |
|---|---|---|
| `POST /projects/{id}/scenes/{scene}/{version}/backgrounds` | moderator | render the scene's backgrounds that have no image yet, as a job (202): the set, with its `job` |
| `GET /projects/{id}/backgrounds` | | `{sets}`: every scene version's set |
| `GET /projects/{id}/scenes/{scene}/{version}/backgrounds` | | one set: `{project, scene, scene_version, scene_hash, wanted, backgrounds, failed, job}` |
| `GET /projects/{id}/backgrounds/{bg}/image` | | the background's PNG |
| `POST /projects/{id}/backgrounds/{bg}/review` | moderator | `{decision: "approve" \| "reject", by, note}`; once per background |
| `POST /projects/{id}/teasers/{n}/draft` | moderator | `{to}`: a teaser draft from `T<n>` (201, `{id, status, awaiting, draft}`), reviewed like any draft; its identity check is in `draft.auto_check.identity` |
| `POST /drafts/{id}/identity-check` | moderator | run a pending teaser's [identity check](projects.md#the-identity-check) again (proof was down, say): `{id, status, awaiting, draft}`. 409 for a card, or a teaser that is decided or published |
| `GET /projects/{id}/tracker` | | `{project, links_version, teasers}`: per teaser, its `stages` (`quote_final`, `concept_chosen`, `image_made`, `posted`, `minted`), `background` and `drafts` |

Training an embodied identity's LoRA ([projects.md](projects.md#training-an-identity)):

| Endpoint | Auth | |
|---|---|---|
| `GET /projects/{id}/identities/{identity}/{version}/training` | moderator | `{project, identity, version, steps, next, record}`: each step's status (`not_started`, `queued`, `running`, `done`, `failed`), the one step that may start now (`next`, or `null`), and the record (`null` before the first step) |
| `POST /projects/{id}/identities/{identity}/{version}/training/{step}` | moderator | start one step as a job (202), `step` one of `candidates`, `select`, `caption`, `train`, `evaluate`, `pin`. 409 unless the step before it is done, nothing of this training is queued or running, and the step isn't done; 503 when training isn't set up |
| `GET /projects/{id}/identities/{identity}/{version}/training/candidates/{n}` | moderator | candidate `n`'s PNG |

Posting ([projects.md](projects.md#posting)):

| Endpoint | Auth | |
|---|---|---|
| `GET /posts/ready` | poster or moderator | `{items, total}`: approved teaser drafts, newest first, without those superseded, made from a retired file or held by a spoiler rule; each `{id, project, title, number, status, current, created_at, approved_at, image_url, image_sha256, alt, quote, attribution, label, posted, posts}`. `?project=`, `?limit=`, `?offset=` |
| `POST /drafts/{id}/posted` | poster or moderator | `{where, url, at, sha256}`: 201 `{id, image_sha256, posts}` (200 for a post already recorded). 409 when `sha256` isn't the draft's image, or the draft isn't an approved teaser |

## Library

| Endpoint | Auth | |
|---|---|---|
| `GET /library` | | `{template, models, count, items}`; each item `{id, group, model, variables, seed, sha256}`. 404 if none is served |
| `GET /library/{id}/image` | | the entry's PNG; `?thumb=<width>` (up to 1024) for a cached JPEG preview. Thumbnails never go on cards |

## Drafts

See [drafts.md](drafts.md) and [review.md](review.md).

The four reads need no token, for every status: a card's owner has no token and must see the image they are asked to approve ([ADR-0016](https://github.com/smk762/argus-mint/blob/dev/docs/adr/0016-drafts-and-their-images-are-readable-without-a-token.md)). `GET /drafts` lists every draft as well, so anyone who can reach the server can find and read all of them, the pending and rejected ones included, without knowing an id. The CORS, `Host` and write checks don't stop another program, a proxy or a container on the same Docker network from reading them.

**Never expose mint beyond localhost without access control in front of it**: a reverse proxy or tunnel that decides who gets through, or a VPN. Mint has no setting that closes these reads. [deploy.md](deploy.md#9-behind-a-public-hostname-optional) has the steps.

| Endpoint | Auth | |
|---|---|---|
| `GET /drafts` | | `{items, total}`, newest first. `?status=pending\|approved\|rejected\|published`, `?limit=` (1–200, default 50), `?offset=` |
| `GET /drafts/{id}` | | `{id, status, awaiting, draft, published, posts}`. `draft.kind` is `card` or `teaser` |
| `GET /drafts/{id}/image` | | the card image the reviewers approve (PNG) |
| `GET /drafts/{id}/art` | | the unframed render (PNG) |
| `POST /drafts` | moderator | make a draft (201) |
| `POST /drafts/{id}/challenge` | | the sign-in message for the owner's wallet |
| `POST /drafts/{id}/review` | moderator or owner | record a decision; bound to the image the reviewer was shown (moderator sends `image_sha256`, required since wire 2.0, 422 without it; owner's signed EIP-4361 challenge binds `urn:sha256:<image_sha256>`), and 409 if the card was redrawn since |
| `POST /drafts/{id}/edit` | owner | change text or style; the card is redrawn and reviewed again |
| `POST /drafts/{id}/publish` | moderator | pin and sign an approved draft, a card or a teaser |

### `POST /drafts`

```json
{
  "template": {"id": "example-portrait", "version": 1},
  "variables": {"gender": "female", "role": "ranger", "colour": "emerald", "pose": "on guard", "background": "forest"},
  "seed": 81234,
  "model": null,
  "loras": [],
  "asset": "unit-17",
  "to": "0x…",
  "name": "Hana of the Strait",
  "frame": {"id": "card-green", "version": 1},
  "bio": {"id": "example-bio", "version": 1},
  "texts": {"class": "Ranger of the Strait"}
}
```

- Give exactly one of `asset` (the asset id is keccak256 of its UTF-8) or `asset_id` (`0x` + 64 hex).
- Instead of `variables`/`seed`/`model`, give `library: "<entry id>"` to use a pre-rendered portrait; its variables, seed and checkpoint apply. `variables` and `model` may be left out or must match the entry; `seed` is ignored; `loras` must be empty.
- Optional: `description` (default: the bio), `external_url`, `style`.
- The template, frame and bio template are named by id and version, never by path, and must be approved. The shipped `card-green` and `example-bio` are drafts: review them first, or leave `frame`, `bio` and `texts` out.

Rendering can take a while: the request returns when the draft is made. If every render attempt is rejected (or darkroom errors during an attempt) the answer is 422 with `{error, attempts}`; if every bio attempt fails checks the answer is 422 with `{error, bio_attempts}`. Backend failures outside the attempt loop (for example a bio-writer transport error) return 502.

### `POST /drafts/{id}/challenge`

`{"action": "review", "approve": true}` for a review, or `{"action": "edit", "edit": {name?, bio?, texts?, style?}}` for an edit. Returns `{message, nonce, expires_at}`. The EIP-4361 message binds the draft id and its current `image_sha256` (`urn:sha256:<image_sha256>` in its resources), is valid for 10 minutes, and works once. A review challenge needs the draft `pending` and awaiting the owner; an edit challenge needs an unpublished framed card (pending, rejected or approved). A published draft, a teaser, or an unframed card is 409.

### `POST /drafts/{id}/review`

Moderator: `{"role": "moderator", "approve": true, "by": "mod-1", "note": "", "image_sha256": "<draft.image_sha256 as shown>"}` with the bearer token. Owner: `{"role": "owner", "approve": true, "message": "…", "signature": "0x…"}`; `by` is taken from the signature, and the signed challenge already binds the draft's `image_sha256` (optional `image_sha256` in the body is checked too), returning 409 if the card was redrawn since the challenge was issued. Returns the draft.

### `POST /drafts/{id}/edit`

`{name?, bio?, texts?, style?, message, signature}`: the same fields the edit challenge was issued for. Works on an unpublished framed card (pending, rejected or approved), never on a published one, a teaser, or an unframed card (409). Returns the draft with its new image. See [customise.md](customise.md).

### `POST /drafts/{id}/publish`

`{"price": 0, "deadline": null}`: price in wei; deadline in unix seconds (default now + `ARGUS_MINT_VOUCHER_TTL`). Returns the draft with `published`: `{signer, render, reviews, metadata, metadata_cid, voucher, signature, typed_data}`. A draft publishes once.

## Samples and frame previews

Sample reads, background reads, and frame layout/preview need no token for any status ([ADR-0018](adr/0018-only-training-candidates-need-the-moderator-token-among-working-images.md); draft art stays open under [ADR-0016](adr/0016-drafts-and-their-images-are-readable-without-a-token.md)).

| Endpoint | Auth | |
|---|---|---|
| `POST /samples` | moderator | a sample job (202). Body: `template`, optional `frame`, `bio`, `model`, `loras`, `count` (1–12, default 4), `variables` (fixed values; the rest vary), `seed`, `name`, `texts`, `style`. Any status |
| `GET /samples` | | jobs, newest first, `{items, total}`, paged with `limit`/`offset` |
| `GET /samples/{id}` | | `{id, status: queued\|running\|done\|failed, items, …}`; each item says whether `art` and `framed` exist |
| `GET /samples/{id}/{n}/art`, `/framed` | | sample *n*'s images (PNG) |
| `POST /frames/{id}/{version}/preview` | | a frame (any status) on existing art: `{"art": {"draft": "<id>"}}` or `{"art": {"sample": "<id>", "n": 1}}` (samples count from 1), plus optional `name`, `bio`, `texts`, `style`. Returns a PNG |
| `POST /frames/{id}/{version}/layout` | | `{"texts": {…}}` → where each line goes, for a browser preview |
| `GET /frames/{id}/{version}/fonts/{font}` | | a font the frame names: `{font}` is a multi-segment path parameter matching the exact relative key declared in the frame YAML (for example `fonts/CrimsonText-Regular.ttf`), looked up only in the frame's loaded font map rather than the filesystem; any undeclared or traversal path answers 404 |

Samples run one at a time on a background thread and are never pinned, signed or minted. A job left queued or running by a restart reads as `failed`.

## Configuration

The server is configured by `ARGUS_MINT_*` environment variables; see the README's *Configuration* and [.env.example](https://github.com/smk762/argus-mint/blob/dev/.env.example). From the command line: `argus-mint serve --host 127.0.0.1 --port 8108 --cors <origins>` ([cli.md](cli.md)).

# Changelog

All notable changes to this project are documented here. Versions come from git tags (`hatch-vcs`).

## [Unreleased]

### Breaking changes

- **Wire 2.0: a moderator's review must name the image it is about.** `POST /drafts/{id}/review` with
  `role: "moderator"` and no `image_sha256` is refused (422). Send the `draft.image_sha256` that the moderator was
  shown ([ADR-0019](docs/adr/0019-a-moderators-review-names-the-image-it-is-about.md)). Upgrade argus-assay first: a
  build that knows only wire 1.x warns about this server.

### Changed

- Needs `argus-cortex>=0.26.0,<0.27`: sample, background and training jobs run on its `SerialWorker`.

### Security

- **Breaking:** every request, `GET` and `/health` included, is refused with `403` `untrusted Host` unless its `Host`
  is an IP address, `localhost` or a name in `ARGUS_MINT_TRUSTED_HOSTS`, a new setting. A web page that
  pointed its own domain name at mint (DNS rebinding) could read drafts that aren't released yet, with their images.
  **Migration:** if a browser, proxy, probe or another service reaches mint by any other name (the compose
  service names `mint` and `argus-mint`, a machine name, `host.docker.internal`, a generated container name), add that
  name to `ARGUS_MINT_TRUSTED_HOSTS`. argus-assay's proxy needs this when `ASSAY_MINT_PROXY` uses such a name.
- **A trusted host name doesn't let a page write.** A page mint serves itself (`/docs`) may write under a name only when
  that name is also in `ARGUS_MINT_WRITE_HOSTS`, a new setting. An IP address and `localhost` need no entry.
- **Every owner edit needs both approvals again, even one that changes no pixel.** An edit to text that isn't visible
  on the card (the cut-off end of a long bio) drew the same image, so the moderator's approval still counted and the
  new text could be published unseen. An edited card's PNG now holds the edit's number, so its sha256 always changes.
  Publishing (CLI and server) refuses an unpublished draft edited before this release, because its PNG has no edit
  stamp: edit it again, or render a new draft, and get both approvals on the new image.

## [0.7.0] - 2026-12-27

### Changed

- **Every setting is declared in `argus_mint.declared` (cortex ADR-0010).** `.env.example` is generated from it
  (`make env-example`), with every line commented out, and CI fails when it is stale. No variable is renamed.
- **Every `ARGUS_MINT_*` setting but the signing ones can come from the suite file.** Only the peers' URLs and tokens did before. The
  environment still wins, and the CLI's options take the file's values for the variables they name. If a suite file
  already has an `ARGUS_MINT_*` line, it now takes effect: check it before upgrading. Keep the moderator's and
  poster's tokens in mint's own environment. `ARGUS_MINT_ACCOUNT`, `ARGUS_MINT_SIGNER_KEY`, `ARGUS_MINT_KEYSTORE_DIR`
  and `ARGUS_MINT_KEYSTORE_PASSWORD_FILE` are read only there: the file is ignored for them.
- **`make deploy`'s variables moved to `deploy.env.example`** (`cat deploy.env.example >> .env`). An existing `.env`
  works as it is.

### Fixed

- **A teaser is refused (409) when an identity's consent for its reference photos has expired or been revoked.** It is
  now checked before a draft is made and before an identity check is run again, not only at registration and training.
- A trigger word already in the prompt in fullwidth letters or with decomposed accents is not added a second time.
- `GET /drafts` skips a stray or unreadable entry in the drafts folder instead of failing.
- The published wire schema states the rules `AutoCheck` and `IdentityCheck` already enforced.

### Security

- A training candidate whose recorded file is absolute, or leads outside its record's directory (`..`, a symlink), is
  refused: never served by the candidate route, never uploaded to curator.
- **A public `GET /projects/{id}` no longer reports spoiler hits from the project's frame files**, which could be
  drafts. `checks.spoiler_rules` covers only the files it shows; the moderator's read still scans the frames.
- A frame crops very wide or tall art before resizing it, so such an image can't make mint build a huge bitmap.

## [0.6.0] - 2026-12-25

**Before upgrading:**

- **`compose.suite.yaml` is gone** (`compose.yaml` has mounted `/etc/argus` itself since 0.4.0). If a host's
  `COMPOSE_FILE` names it, drop that entry, or compose fails to start.
- **The image keeps training records in `/data/training` and anchors in `/data/anchors`**, on the data volume. If a
  container has trained an identity, copy its records out before recreating it (`docker compose cp mint:/app/training
  ./training`), then into `/data/training`, owned by uid 1000. Remove `ARGUS_MINT_TRAINING_DIR=training` and
  `ARGUS_MINT_ANCHORS_DIR=anchors` from the `.env` compose reads.
- **More settings stop startup when they are wrong:** an unrecognised `ARGUS_MINT_READ_ONLY` or
  `ARGUS_MINT_AUTO_MODERATE` (`on` and `off` now work; `on` used to leave the server writable), a voucher TTL of zero
  or less, a `ARGUS_MINT_SIWE_DOMAIN` that isn't `host[:port]`, a `ARGUS_MINT_SIWE_URI` that isn't a URI, and a
  blocklist term that can never match, or that is one or two characters once its punctuation is dropped (`c++`).
- **A template is refused** if `sampling_by_family` or `negative_by_family` names a family none of its checkpoints are
  in. Run `argus-mint templates` on your own templates first.

### Changed

- A malformed draft id is 400 on every draft route, and a damaged draft is 500 on every read. A bio on a server without
  darkroom is 503. A damaged background manifest or image is 500.
- `GET /drafts` and the tracker list drafts newest first by creation; a review no longer moves one to the top.
- darkroom's record must also name the checkpoint, negative prompt, sampling, size and LoRAs that were asked for, or the
  image is refused.
- A live `argus-mint publish` publishes a draft once: it writes the draft's `publish.json` and refuses a draft that has
  one, unless its voucher has expired and the new one is for the same contract. `publish` reads `ARGUS_MINT_CARD` and `ARGUS_MINT_VOUCHER_TTL`, `draft` reads `ARGUS_MINT_CONSUMER`, and every
  command with `--policy` reads `ARGUS_MINT_POLICY`. The network stays a flag.
- `argus-mint export` fails with the reason when a background or a draft's posts can't be read.
- `chain.connect` clients raise `chain.RpcError` in place of requests' exceptions, and `chain.send` raises
  `chain.TxPending` when a transaction was sent, or may have been, and isn't confirmed. A transaction is posted once.
- The JS verifier throws `no Ledger at <address>` when there is no contract there. It used to read as "nothing anchored".
- CI checks the branch rules: PRs into `dev`, and `main` following `dev` (`.github/workflows/branch-rules.yml`).
- Wire 1.23: `ReviewRequest.image_sha256` (optional) names the image the reviewer was shown, and the decision is refused (409) if the card was redrawn since. `TextEdit.name` can't be empty. `SaveProjectFile.doc` is typed as an object in the schema again.
- `GET /posts/ready` leaves out an approved teaser that is superseded, was made from a file since retired or a project version since replaced, or matches a spoiler rule (the file is read on each request). It used to list them.
- Teaser links are approved only when each frame they name is approved, as drafting from them already required.
- Wire 1.22: `SaveProjectFile.doc` refuses `status`, `approved_by`, `approved_at` and `guard` at runtime; `PoseUse.area` has a non-negative origin and a positive size; `Tint.strength` and `SlotBackground.opacity` are 0 to 1 in the schema; `CreateDraft.library` leaves `loras` empty.
- Wire 1.21: `CreateDraft.asset_id` is `0x` plus 64 hex digits; a moderator `ReviewRequest` requires a non-empty `by`; `SaveProjectFile.doc` refuses `status`, `approved_by`, `approved_at` and `guard`.
- `GET /projects` without the moderator token leaves out draft projects. `GET /projects/{id}` without the moderator token leaves out draft files, omits a consented reference's `subject` and `release_sha256`, and returns empty `checks.problems`. The moderator token still returns every project and every file as stored.
- `GET /posts/ready` needs the poster or moderator token. Approved but unposted teasers are no longer listed to anyone who can reach the server. The poster token is accepted on that route and on `POST /drafts/{id}/posted`.
- Everything under `/projects/{id}/identities/{identity}/{version}/training` needs the moderator token, the training record and candidate images included: a candidate can show a real person, and the record's captions and errors can describe one. An older argus-assay shows no training until it is updated: it needs smk762/argus-assay#137 (ADR-0018).
- `docs/api.md` says drafts and their images are readable without a token on purpose, and `docs/projects.md` says what a proof pass on generated images alone shows (ADR-0016, ADR-0017).

### Fixed

- An RPC error after connecting no longer prints the provider URL with its API key.
- Training's `train` step accepts the full export path forge reports. It compared it with the bare name, so it refused
  every finished run.
- Recreating the container no longer loses identity training records.
- Blocklist terms of seven or more words, with doubled spaces, or with punctuation at either end now match.
  Auto-moderation could approve such text before.
- `publish` checks the address, contract, price and deadline before it pins anything, in the CLI and the server.
- A transaction that isn't confirmed in time is reported as sent and maybe still landing, not as failed, and
  `teasers anchor` no longer overwrites the tree of an anchor that may still land.
- Project files are written by rename, so a crash or a concurrent read never meets half a file. Saving refuses (409) a
  file that already holds another item, and pinning a trained identity refuses a version saved meanwhile.
- A file that isn't UTF-8 or holds an impossible date is reported by name; one bad `project.yaml` no longer fails
  `GET /projects`.
- Approving a template or frame is refused (409) if its file changed while it was being checked.
- Training's `select` step refuses an export whose images aren't the candidates it recorded, and `train` checks the
  config hashes forge 0.5.0 reports.
- Saving or approving a project file while darkroom's text check is down answers 502, not 500.
- A background job that ends while its set is being read no longer shows as interrupted.
- One damaged draft, sample job or `posts.json` no longer fails a whole list; the damaged one is logged.
- `GET /health` keeps mint's own fields when a backend answers with something other than HTTP, and reports `publish` off
  when the keystore is missing.
- Trigger words such as `<sks>` are matched as darkroom matches them, so a good render is no longer thrown away.
- Card text with a word wider than its slot is clipped on every line. A truncated overlay is refused when it loads.
- `argus-mint library build` refuses to resume after the template's text changed.
- The CLI reports expected errors as one `error:` line instead of a traceback, and refuses a bad `--to` before it renders.
- `scripts/capture_frame.py` refuses WebSocket connections and records the hash of the bytes it served.
- The verifier's `block` option takes a number or BigInt. `scripts/kubo-vps.sh` stops when the daemon doesn't start. A
  patch release on an older line no longer moves the image's `latest` tag back.
- `DraftStore.ids` stats each `draft.json` once and skips a draft that disappears during the listing, instead of raising `FileNotFoundError`.
- An owner's signed review or edit is refused if the card was redrawn while the signature was being checked.
- Publishing pins outside the drafts lock, so a slow IPFS node no longer stalls other drafts. The draft being published refuses reviews and edits meanwhile.
- A library that couldn't be read is read again on the next request, even if its manifest keeps the same modification time.
- A training try that recovers a forge run whose start answer was lost checks it by the config it was started with, and no longer rewrites that config.
- The `argus-mint` command without the `cli` extra says which extra to install.
- `DraftStore.add_post` refuses a draft that doesn't exist, and `posts` reports an unreadable `posts.json` as a `DraftError`.
- `_validate_recipient` refuses a value that is not `0x` followed by 40 hex digits, including a 32-byte hash and an unprefixed address.
- A training try that follows an earlier try's forge run records that run's base model and config hashes too. If that try stopped early, the next one refused the run while it was active, or trained again once it had succeeded.
- Training clients keep a JSON error body when it has no `detail`, and `_maybe` records the HTTP status on the error.
- `docs/api.md` and `docs/review.md` say an unpublished framed card may be edited, including one already approved.

### Removed

- `compose.suite.yaml`, and the Basescan upload bundle in `demo/base-sepolia/basescan/` (docs/deploy.md says how to
  rebuild it).
- Unused API: `DarkroomClient`'s `advisory_policies` and `thinking`, `Rendered.provenance` (use `Provenance.for_render`),
  `metadata.content_hash_hex`, `library.dumps`, `Library.maybe`, `frames.tint_matrix(None)`, `teasers.TeaserNotFound`,
  `Network.public_rpc`, `.block_time`, `.blockscout_api` and `.address_url`, `server.DEFAULT_PORT`,
  `cards.write_atomic` and `cards.write_atomic_bytes` (use `argus_cortex.fs.write_atomic`).
- The error for an unversioned `teasers.json`, which no release wrote; such a file is ignored.

## [0.5.0] - 2026-12-22

**Before upgrading:**

- **argus-proof 0.10.0 already requires a service token** on its write routes off loopback, and mint 0.4.0 doesn't send
  one: its identity checks and training's proof run fail against that proof. Set `ARGUS_PROOF_API_TOKEN` in the suite
  file, one line for proof and its callers, and give mint proof's `https://` URL (or list its host in
  `ARGUS_PLAIN_HTTP_KEY_HOSTS`).
- **Python 3.12 or later.** The Docker image is on 3.13.
- **Files that 0.4.0 accepted can be refused.** A draft whose `external_url` doesn't start with `http://`, `https://` or
  `ipfs://` (lowercase) no longer loads, and `GET /drafts` leaves out a draft it can't load without saying so: compare
  the list before and after. Paths of LoRAs, frame overlays and fonts take letters, digits, spaces, `.`, `_`, `-` and `/`,
  each part starting with a letter or digit, so `style(v2).safetensors`, `_overlay.png` and `./overlay.png` are refused:
  rename the file and the reference to it.
- **Compose starts `mint` only once `kubo` reports healthy** (a new healthcheck, `ipfs diag healthy`). If mint doesn't
  start, look at `docker compose ps kubo` first.

### Changed

- Requires argus-cortex 0.23 (`>=0.23.0,<0.24`; was `>=0.20.0,<0.21`) and Python 3.12 or later (was 3.11, which cortex 0.23 no longer supports); CI uses argus-ci v1.4.0. The Docker image runs Python 3.13 (was 3.12, #130).
- **argus-proof is sent its service token** (#132, proof ADR 0019). `ProofClient` sends `ARGUS_MINT_PROOF_API_TOKEN`, else the suite-wide `ARGUS_PROOF_API_TOKEN`, each from the environment and then the suite file, on the identity check (`POST /score`) and training's proof run (`POST /run/stream`). Set it before upgrading to a proof that requires it. As for every sibling, it is not sent over plain `http://` to a host that is neither loopback nor in `ARGUS_PLAIN_HTTP_KEY_HOSTS`. A 401 from proof is an `error` whose reason names the variables and says whether the token was unset, withheld or refused; a 503 is still `unavailable`. Lens's 401 message names its variables in every case too.
- Wire 1.20: `CreateDraft.external_url`, `CardDraft.external_url`, `Post.url` and `PostRequest.url` name their allowed schemes in the schema.
- **Requests are checked more strictly, and the schema (wire 1.20) says so.** Each of these is a 422:
  - `to` that isn't `0x` and 40 hex digits, is the zero address, or is mixed-case with a wrong EIP-55 checksum
    (`CreateDraft`, `CreateTeaserDraft`);
  - an owner's `ReviewRequest` without `message` and `signature`, and a `ChallengeRequest` for `edit` without `edit`;
  - an `ArtSource` that isn't exactly one of `draft`, or `sample` with `n`;
  - `loras` on a draft made from a library entry, which is already rendered (they were recorded though never used);
  - a LoRA `weight` outside -4 to 4.
- The schema also states what a teaser draft and a card draft must and can't have, that `texts` takes no key outside its
  pattern, and that `Post.recorded_at` has a time zone. A render request is at most 8192 pixels a side.
- `POST /drafts/{id}/challenge` answers 429 at 64 open challenges for one draft, or 4096 in all.
- `compose.yaml`: `kubo` has a healthcheck and `mint` waits for it.
- The Dockerfile pins the `uv` image by digest, and CI pins Foundry to v1.9.0.
- `docs/deploy.md` backs up the deployer key as the encrypted keystore file plus its password, and no longer suggests
  printing the raw key.

### Added

- **Property-based tests (Hypothesis, #127).** `tests/test_properties.py` generates sign-in messages, Merkle trees, vouchers and JSON documents and checks what must hold for all of them (a message reads back from its own text, every value verifies with its own proof only, a voucher's digest is the one `eth_account` computes from its typed data, `content_hash` moves only with `image` and `provenance`). `tests/test_indexer_model.py` runs `indexer.follow` against a chain in memory that grows and reorganises, between the RPC calls of one pass too. `tests/test_draft_review_model.py` runs reviews, owner edits, saves and loads of a card draft in any order against a model of the review rules. CI runs a fixed set of examples; a local run explores new ones, and `HYPOTHESIS_PROFILE=deep` hunts. `hypothesis` is a new `dev` dependency.

### Fixed

- `siwe.parse` and `SiweMessage.text()` follow EIP-4361's ABNF for statement-less messages (`address LF LF [ statement LF ] LF "URI: "`: two blank lines between the address and `URI:` when omitted, three when `statement=""`).
- An owner challenge is refused after its stored ten-minute lifetime, even when the signed message omits `Expiration Time`.
- Draft art and card images are written by rename, so a failed save leaves the previous image and its `image_sha256` in place.
- `schema/mint-wire.schema.json` constrains `external_url` and post `url` to http(s) (and ipfs for `external_url`). Wire 1.20.
- `Settings` leaves `writer_key`, `moderator_token` and `poster_token` out of `repr`.
- `.gitignore` covers `.env.*` (keeping `.env.example`), `*.pem`, `*.key`, `keystore/` and `*.keystore`.
- Curator `select` percent-encodes `scan_id` in the request path.
- A teaser record is refused unless `links.id` matches `project.id`.
- A corrupt or truncated published record is a `DraftError` naming the file, not an uncaught `JSONDecodeError`.
- A teaser's `alt` can't be blank: whitespace alone got past the rule that a posted image has alt text.
- Training treats a forge run as over only when forge says `succeeded`, `failed` or `cancelled`, so a run in any other
  state, such as queued, isn't started a second time. A forge answer with `dry_run: true` is refused as a preview.
- darkroom's pose record is refused when an entry in `people` isn't an object; such entries were skipped before the
  one-person count. A proof answer whose `scorers` isn't a list is an `error` record.
- `scripts/capture_frame.py` reports a deeply nested spec, or an existing frame YAML it can't read, as a `CaptureError`,
  and refuses `true` as a width or height.
- `argus-mint schema` finds the committed schema from any directory of a checkout.
- `siwe.parse` reads a sign-in message whose statement is the empty string. `SiweMessage(statement="").text()` writes the statement as an empty line, as EIP-4361 lays it out, and `parse` refused that text; it now reads it back as the same message.
- `indexer.follow` checks the cursor's block after it has pinned the range it is about to read, not before. A reorg deeper than `confirmations` that replaced the cursor's block between that check and the read of the head was not raised: the pass carried on along the new branch. It now raises `ReorgTooDeep` and delivers nothing. A pass makes the same RPC calls, with `block_number` first.

## [0.4.0] - 2026-12-09

**Upgrading beside the rest of the suite.** Its services now bind loopback by default and expose themselves only on
an explicit opt-in (argus-curator ADR 0013, argus-forge ADR 0010), and argus-lens needs `LENS_API_TOKEN` on every
`POST` off loopback (lens ADR 0020). A mint container's `host.docker.internal` can't reach a port published on the
host's loopback, so point each peer at a URL mint can reach: its public `https://` hostname behind the host's
reverse proxy or tunnel (`ARGUS_<PEER>_URL` in the suite file, once for every service), or a network the two share.
Set `ARGUS_LENS_API_TOKEN` in the suite file before lens enforces it (one line for lens and its callers;
`ARGUS_CURATOR_API_TOKEN` and `ARGUS_FORGE_API_TOKEN` likewise once those services require them), and give mint
`https://` URLs for those peers: a token is no longer sent over plain http to another host unless
`ARGUS_PLAIN_HTTP_KEY_HOSTS` lists it. Mint itself is unchanged: `serve` binds
`127.0.0.1`, compose publishes `127.0.0.1:8108` (`MINT_PUBLISH`), and every write needs the moderator token, the
poster token or an owner's SIWE signature. To serve it on a public hostname, point the proxy or tunnel at
`127.0.0.1:8108` and set `ARGUS_MINT_CORS_ORIGINS` and `ARGUS_MINT_SIWE_DOMAIN` to the UI's hostname
([docs/deploy.md](docs/deploy.md#9-behind-a-public-hostname-optional)).

### Changed

- **Sibling tokens come from argus-cortex's `peers` (cortex 0.20, cortex ADR-0012).** The cortex pin is now `>=0.20.0,<0.21`. `LensClient` finds lens's token with `peer_auth_headers("lens", url, "ARGUS_MINT_LENS_TOKEN", "LENS_API_TOKEN")`: both old names still work and win, and the suite-wide `ARGUS_LENS_API_TOKEN`, the variable lens's server checks, is read after them, each from the environment and then the suite file. `CuratorClient` and `ForgeClient` now send `ARGUS_CURATOR_API_TOKEN` and `ARGUS_FORGE_API_TOKEN` when set, ahead of those services requiring a token on their write routes; nothing is sent while they are unset, and proof is sent nothing. Each client still sends only its own sibling's token, and none appears in an error or `repr`. `Settings.lens_token` is gone: the client reads the token itself.
- **Behaviour change: no token over plain http off loopback.** A sibling's token, and `ARGUS_MINT_WRITER_KEY` (cortex's `RemoteBackend`), is no longer sent over plain `http://` to a host that is neither loopback nor listed in `ARGUS_PLAIN_HTTP_KEY_HOSTS`; cortex logs one warning naming the host. Lens then answers 401, which mint now reports as "was not sent: the lens URL is plain http…". Use the sibling's `https://` URL, or list a host on a network you trust (`ARGUS_PLAIN_HTTP_KEY_HOSTS=lens.lan:8100`, in the suite file for every service).
- **Training binds a forge run to the exact config mint asked for.** mint records the sha256 of the `config.toml` and `dataset.toml` forge's `/config` answer shows (`forge_config_toml_sha256`, `forge_dataset_toml_sha256` on the train run) and refuses a run whose files differ, so another `/config` that changes only, say, the learning rate is caught too. A `/config` answer for a base model other than the identity's own is refused before any run starts. Each forged file is refused if a symlink leads it out of the export, and both are read as UTF-8 whatever the host's locale. A LoRA copy that fails partway leaves no `.part` behind; an export name with a NUL is a `TrainingError`.
- `scripts/capture_frame.py` opens each page asset one path component at a time, following no symlink at any of them (`O_NOFOLLOW` alone guards only the last), and a frame overlay with a NUL or a symlink loop is not the same file rather than an exception.
- An identity score too large for a float is an `error` record, not an `OverflowError`.
- `.dockerignore` also leaves out PKCS#12/JKS keystores, SSH private keys, seed and mnemonic files, `.npmrc` and `.netrc`. The image check reads only the final build stage, each command of a `&&`/`||`/`;` chain, and `COPY/ADD --chown`, and flags mint owning `/app` through a parent of it or anything under it outside the dirs the service writes; compose's `user: 0` counts as root.
- CI's verifier job runs on Node 24 with its npm cache (the inputs were on the checkout step); the release workflow runs one at a time, so a cortex-dispatch rebuild and a tag push can't move `latest` backwards.
- **Training checks the base model of every forge run**, not only an identity's own `base_model`: with none set, the run must have trained on forge's default as forge's `/config` answered it (recorded on the train run as `forge_base_model`). A run an earlier try started without that record is not adopted; while it is still running the step is refused rather than starting a second run beside it, and once it has ended the step starts a new one. A forge that reports its `lora` must give its `sha256` (64 hex), or the run is refused rather than its LoRA published unchecked.
- `.dockerignore` leaves out `.env`, `.env.*` and `secrets` at any depth (`**/`), not only at the build root.
- Release workflow: only the two PyPI publish jobs get an OIDC token (`id-token: write`); both skip a version already uploaded, so a re-run after a later job failed can still create the GitHub Release; and `latest` is set from the release tag, so a cortex-dispatch rebuild of the newest final release moves it too. Dependabot waits 7 days before proposing a new release (`cooldown`).
- `scripts/capture_frame.py` reads each page asset once, without following a symlink, and serves its bytes, so a file swapped after the check is refused; a reviewed frame naming the overlay as `./x.png` or `sub/../x.png` still protects it.
- An `AutoCheck` that passed must name what was checked.
- CI calls argus-ci at its `v1.0.0` release, pinned by commit SHA, instead of the moving `@v1` tag; Dependabot proposes each later argus-ci release as a PR.
- CI calls argus-ci at its `v1.2.0` release (suite-rules, suite-check). The suite-rules baseline takes the hits of the rules new to it (`dockerfile-user-copy` 3, `agent-instruction-owners` 2, `compose-loopback` 2, `entrypoints-on-top` 1) as their to-do list.
- **Compose publishes the Kubo RPC on 127.0.0.1 only, whatever the environment says.** `IPFS_API_PUBLISH` is gone; `IPFS_API_PORT` (default 5001) moves the host port, never the address. **Existing setups:** an `IPFS_API_PUBLISH` in `.env` is now ignored; set `IPFS_API_PORT` if it only changed the port.
- **`mint` no longer owns `/app` itself in the image**, only the files it writes: the reviewed `templates`, `frames`, `bios` and `projects`, and `library` and `training` (made empty), all chowned after the `COPY`. So the service can't replace the code or `gpu-tenant.yaml`. `.dockerignore` also leaves out `.env.*`, `secrets`, keys, keystores, wallets, `.claude`, `.cursor` and local data (`library`, `training`, `backgrounds`, `anchors`), so none of them reaches an image layer.
- **The image runs as `mint` (uid/gid 1000), not root.** It owns `/data` and the reviewed files under `/app` (`templates`, `frames`, `bios`, `projects`), which reviews and guard verdicts write into; the code stays root-owned. **Existing deployments:** a `mint-data` volume made by the root image holds root-owned files, so give it to uid 1000 once before upgrading: `docker compose run --rm --no-deps --user root --entrypoint chown mint -R 1000:1000 /data`. Bind mounts over `/app/templates`, `/app/frames`, `/app/bios` or `/app/projects` (and a mounted keystore and password file) must be readable by uid 1000, and writable where reviews are recorded. `python -m argus_cortex.settings --as 1000:8120` checks the suite file for this user.
- **argus-cortex 0.16 → 0.18**, pinned `>=0.18,<0.19` (#92). Nothing mint calls changed shape; 0.18 adds `RemoteBackend`'s per-call `base_url=` and a 4xx/5xx `BackendError` that names no URL.
- **Compose mounts the suite settings directory itself (#92, ADR-0009 in argus-cortex).** `mint` mounts `/etc/argus` read-only with `group_add: ["8120"]`, so `/etc/argus/suite.env` (root-owned, group `argus`, mode 640; `python -m argus_cortex.settings --container` prints the host steps) is read without the opt-in file. A host without the directory still starts. `compose.suite.yaml` now repeats the same directory mount, so a setup that still names it starts; the old single-file mount of `~/.config/argus/suite.env` is gone (a root image refuses a file another user owns, argus-cortex#218).
- **The bio writer calls Ollama directly, on the node its GPU lease names (#91).** `ARGUS_MINT_WRITER_URL` is now an Ollama (`http://<gpu-host>:11434`), called at its OpenAI-compatible `POST /v1/chat/completions` with the same request and reply as before. When the argus-iris broker places the bio's `ollama:<model>` lease on a node, the bio is written on that node's Ollama (the lease's `base_url`), where the VRAM was reserved; a fallback lease, or none, uses `ARGUS_MINT_WRITER_URL`. `ARGUS_MINT_WRITER_KEY` is sent only to that URL's origin. `GET /health` probes the writer at `/api/version`. **Behaviour change:** a writer URL that names agent-composer's rag-chat (`POST /chat`, `:9150`) no longer works; point it at an Ollama. `ChatWriter` is an argus-cortex `RemoteBackend`, so it takes the suite's retry rule: a bio request is re-sent only when it never reached Ollama (connect errors, pool timeouts), never after a read timeout, which could have written a second bio. Its errors name the host, never the URL (which can carry credentials).

- `compose.yaml`: `mint` sets `ARGUS_PEER=mint`, so `GET /health` reports the peer its `argus.peer` label names (it was `null`).
- The kubo container in `compose.yaml` is marked `# nosemgrep: service-peer-label` (a third-party IPFS node, not a suite peer), so argus-ci's `service-peer-label` rule passes.
- **`GET /health` is also argus-cortex's `ServiceHealth` (wire 1.18, smk762/argus-cortex#212).** It is served by `install_health`, and every field it had keeps its name and value: `service`, `version`, `wire_version`, `read_only`, `network`, `chain_id`, `card`, `consumer`, `reviewers`, `siwe_domain`, `backends`, and `capabilities` as the same object of booleans (cortex 0.16.1 accepts that form). New beside them, and optional on `wire.Health`: `service_version`, `status`, `started_at`, `wire` (`{"wire_version": ...}`), `checks`, `build`, `peer`. The route still answers 200. `status` is `degraded` when a backend this server was given (darkroom, the writer, IPFS) doesn't answer, each reported in `checks` and cached for 10 s; a backend that isn't configured has no check. `GET /health?checks=0` skips the checks. **Behaviour changes:** the response carries `Cache-Control: no-store`; the route is no longer in `/openapi.json` (the wire schema is where `Health` is defined); darkroom is probed at `/health?checks=0`; and the three backend probes run at once instead of one after another.
- **argus-cortex 0.15 → 0.16**, pinned `>=0.16.1,<0.17` (smk762/argus-cortex#212, #209). Cortex now reads the GPU broker's URL and token through its suite file (`~/.config/argus/suite.env`, or `/etc/argus/suite.env` in a container) when the environment doesn't set them; with no suite file nothing changes. `ARGUS_GPU_COORDINATOR=none` keeps a host off a suite-wide broker.
- **Peer URLs fall back to the suite-wide name** (`argus_cortex.peers`). `argus-mint serve` reads `ARGUS_MINT_DARKROOM_URL`, `ARGUS_MINT_CURATOR_URL`, `ARGUS_MINT_LENS_URL`, `ARGUS_MINT_FORGE_URL` and `ARGUS_MINT_PROOF_URL` first, as before, then `ARGUS_DARKROOM_URL`, `ARGUS_CURATOR_URL`, `ARGUS_LENS_URL`, `ARGUS_FORGE_URL` and `ARGUS_PROOF_URL`, each from the environment and then the suite file. The CLI's `--darkroom` does the same. `off` leaves a peer unconfigured whatever the suite says. **Behaviour changes:** a value that is not an absolute `http(s)` URL now stops startup (`PeerRefused`, naming the variable and never the value) instead of failing on the first call; a trailing slash is dropped; and a host that sets a suite-wide name gets the capability it configures (`ARGUS_PROOF_URL` turns on `capabilities.identity_check`). `ARGUS_MINT_URL` is still only where others find mint. Compose's darkroom default takes `ARGUS_DARKROOM_URL` from `.env` before the host's `:8106`.
- **Compose labels the `mint` container for discovery**: `argus.peer: mint`, `argus.service: argus-mint`, `argus.health: /health`, `argus.port: "8108"`. The suite file is mounted by the opt-in `compose.suite.yaml` (`COMPOSE_FILE=compose.yaml:compose.suite.yaml`; compose can't skip a missing file). It now mounts the `/etc/argus` directory as `compose.yaml` does, and the image runs as uid 1000 (both above), so `suite.env` there must be readable through group 8120 (root-owned, group `argus`, mode 640), no longer root-owned only (smk762/argus-cortex#218); and `.env.example` drops `ARGUS_GPU_BROKER_FALLBACK` (compose still defaults it to `none`; docs/deploy.md keeps it).
- **argus-cortex 0.14 → 0.15**, pinned `>=0.15,<0.16`. `ARGUS_GPU_BROKER_URL` (and `ARGUS_GPU_BROKER_TOKEN`) is all the GPU broker needs: cortex selects the broker from the URL alone and finds `gpu-tenant.yaml` in the working directory or at `/app/gpu-tenant.yaml`, where the image ships it. Compose no longer defaults `ARGUS_GPU_COORDINATOR` to `none` or sets `ARGUS_GPU_TENANT_MANIFEST`, the image drops its `ARGUS_GPU_TENANT_MANIFEST`, and `.env.example` and docs/deploy.md list the URL and token only. **Behaviour change:** a host whose `.env` sets `ARGUS_GPU_BROKER_URL` without `ARGUS_GPU_COORDINATOR` now leases bios from the broker; set `ARGUS_GPU_COORDINATOR=none` to keep the old behaviour.

### Added

- **Teaser poses (wire 1.19, smk762/argus-puppet#1).** A project may hold reviewed **pose** files, `poses/<id>-v<n>.json`: one person's 133 keypoints from argus-puppet, their frame, a `description` (SingGuard reads it), a `source`, and `strength`, `hands`, `face`, `fit` and an optional `controlnet`. A teaser's entry in the teaser links may name one (`pose`: id and version), and its embodied figure is then painted in that pose: mint sends darkroom the keypoints and the scene's `character_area` with the inpainting request, and darkroom has argus-puppet draw them and steers the render with a pose ControlNet. Poses are authored and approved through the project file routes (kind `pose`); the links are approved only when the pose is; a teaser draft needs it approved with a fresh passing verdict. darkroom must offer an inpainting workflow with a pose (`inpaint_pose_lora_counts` in its `/models`) and a ControlNet, or the draft is refused: a figure is never painted without the pose its teaser names. The image is accepted only when darkroom's record names the keypoints sent, in that area, at that strength. `argus-mint teasers pose` writes a draft pose from an argus-puppet pose library entry or pose result. The draft's `request.pose` and `teaser.pose`, and the minted metadata's provenance `pose`, name the file. **Nothing changes for a teaser without a pose**: `pose` is left out of every document when unset, so existing links, requests, records and metadata hash as before. Needs argus-darkroom with pose input alongside inpainting. [docs/projects.md](docs/projects.md#poses).
- **Architecture decision records** in [docs/adr/](docs/adr/README.md): 14 ADRs backfilled from CLAUDE.md, the CHANGELOG and merged PRs, in argus-cortex's MADR format, each `proposed` until a person accepts it (#90).
- **`argus-mint serve` registers with the GPU broker at startup** (`gpu.keep_registered`, in the app's lifespan, with the bio writer's coordinator), re-registers every five minutes and signs off at shutdown, so argus-iris knows the tenant before its first bio. Nothing without a writer or a broker URL; a down broker never blocks startup. The CLI still registers with its first lease.

### Fixed

- **The wire schema types `RenderRequest` and `TeaserRecord` again.** Wire 1.19 left `pose` out of a document with a wrap `model_serializer`, which made both bare objects in `schema/mint-wire.schema.json`, so clients generated untyped requests and teaser records. `pose` is now `Field(exclude_if=...)` on them and on `TeaserLink`: the documents and their hashes are unchanged, and a test fails on any model the schema leaves untyped.
- **Captioning sends lens its API token** (#118, smk762/argus-lens#242, lens ADR 0020). A lens bound anywhere but loopback (every container) will refuse `POST /caption/batch` without `Authorization: Bearer $LENS_API_TOKEN`. `LensClient` now sends `ARGUS_MINT_LENS_TOKEN`, else `LENS_API_TOKEN`, each from the environment and then the suite file; curator, forge and proof are never sent it. A 401 says the token is missing or was refused, a 503 that lens may have none of its own, and no error, `repr` or log carries the token. Nothing changes with neither variable set.
- **The train step checks the run trained the config mint recorded.** forge's `/run` executes whatever `/config` last wrote for the export, so mint now reads back the `forge/kohya/config.toml` and `dataset.toml` it ran and refuses the run unless they carry the recorded `output_name`, `base_model` (when the identity sets one) and trigger. This also applies to an older forge that doesn't report its LoRA, where the check was a tautology before. The export must be a directory under `ARGUS_MINT_TRAINING_EXPORTS_DIR`, and a `lora` forge reports that isn't an object is a training error, not a crash.
- **`scripts/capture_frame.py` serves a page only the kinds of file a page renders** (HTML, CSS, scripts, fonts, images), so a key, keystore or `.env` beside the page is refused rather than captured.
- CI runs with `permissions: contents: read`, and the ABI check fails on a newly exported ABI that isn't committed (it used `git diff`, which doesn't see untracked files).
- **A framed card can't be published without its unframed art in its provenance.** `CardDraft.provenance` raises `DraftError` when a framed card is given no art CID, instead of leaving `art` out of a record that is then pinned and anchored.
- **`ARGUS_MINT_CORS_ORIGINS` may not be `*`.** `argus-mint serve` refuses to start with a wildcard origin; name each origin. **Behaviour change** for a deployment that set `*` (it was never documented).
- The release workflow pins every third-party action to a commit SHA, as CI already did.
- **Audit fixes of 2026-12-06 (c).** An identity-check record's `outcome` must fit its `score` and `min_score` (no `passed` its numbers deny, no NaN or infinity), and a score whose proof scorer pins no weights is an `error`. An `AutoCheck` can't be `passed` while anything is held for a person. `DraftStore.save_published` raises `DraftNotFound` for an unknown draft. A library thumbnail is served only after the image matches the manifest, cached under the image's sha256. `scripts/capture_frame.py` stops when a sibling frame can't be read, or names the overlay but doesn't parse, and refuses keys YAML would read back as something else (`on`, `a: b`). The must-never checks read the Dockerfile as Docker does (keywords in any case, indented, continuations joined) and check that the chown follows the `COPY`.
- **Training never starts a second forge run for one try's lost answer.** The train step records an `Idempotency-Key` before `POST /run` and sends it, so a retry after mint stopped before recording the run id gets that run back from forge. A succeeded run must name the export it trained, and its LoRA is resolved and must stay inside that export (a symlink in it can't point mint elsewhere).
- **A project that lists no `frames` lets its teasers use none.** The teaser links' check skipped the frame rule when `project.yaml` listed no frames, so any frame passed.
- **`scripts/capture_frame.py` serves the page each file it checked**, by its resolved path (`route.fulfill`), and records that path, so a symlink retargeted after the check can't swap in another file; a spec that isn't UTF-8 is a capture error, not a traceback.
- **`anchor` and `teasers anchor` resolve the sender before writing the tree**, and write it staged and renamed: a missing or bad account used to leave a tree dump behind, which `teasers anchor` then refused to write over on the retry.
- **darkroom's pose record is read defensively**: an `area` that isn't a list or a `controlnet` that isn't an object is reported as a mismatch (the image is refused) instead of crashing the check.
- **`teasers anchor` no longer overwrites a recorded anchor's tree.** The tree is written before the transaction, and its default path is `epoch-<N>-tree.json`, so anchoring an epoch the chain still allows (another ledger or network) replaced the only proof of a root already landed. A tree path any record in `anchors.json` names is now refused before anything is sent; `--tree` writes the new one elsewhere.
- **`scripts/capture_frame.py` never truncates the old overlay.** The PNG was written in place, so a write that failed partway left a truncated overlay, and the rollback rewrote it in place the same way. Both writes now stage the bytes beside the target and rename them over it, keeping the old file's mode.

## [0.3.1] - 2026-11-23

### Changed

- **The server's project, scene, identity and sample job id checks use argus-cortex's `fs.safe_name`** (ai-code-auditor#60), with mint's own patterns in place of its default, so each is exactly as strict as before. `server_projects.is_id` replaces the copies of the id regex in `server_projects`, `server_teasers` and `server_training`. The base-install modules (`cards`, `library`, `training`, `backgrounds`, `posting`) keep their local checks.
- **The `train` step takes the LoRA forge reports (smk762/argus-forge#52).** forge now puts a succeeded run's LoRA on `GET /run/{id}` (`lora`: `export_path`, `sha256`), read from the config the trainer ran. mint uses that file instead of assuming kohya's layout, and refuses the step when forge reports no LoRA or the file mint sees hashes differently from forge's. A forge without the field (no `lora` key) is handled as before. With training disabled, forge now answers a writing `/config` with 403; the warning check stays for older forges.
- **argus-cortex `>=0.14,<0.15` is a base dependency** (it was only in the `server` extra, at `>=0.9,<0.10`; the server extra moves to the same range). Digests go through `argus_cortex.hashing.sha256_hex`, the same bytes as the local helpers, so nothing stored changes. `cards.sha256_hex`, `projects.text_sha256` and `capture_frame`'s own sha256 helper are gone. The requirements-test name check uses `packaging.utils.canonicalize_name`.

### Fixed

- **Auto-moderation off holds a card's check too.** `auto_check` with approval off records the hold for a card as it already did for a teaser, so `passed` is false. An identity check holds unless the outcome is `passed` or `uncalibrated` (a viewpoint's `skipped` stays clear); an outcome added later holds by default. The word filter loads when the server starts, whatever auto-moderation is set to, and a missing or unreadable list stops startup. A spoiler rule is matched against each text on its own.
- **An approved `project.yaml` can't be replaced.** Saving another version over a reviewed one is 409. Approving a file re-checks it under the lock, and anchor writes are locked. Malformed posting, consent and darkroom error inputs raise errors.
- **Training resumes only a run that still matches.** A resumed forge run or a reused proof report is used only when it matches the current config and LoRA sha256. Held-out references are checked against their sha256 before export. Run ids are escaped in URLs, and only finite scores count. An image ranked twice counts once in the train/held-out split. The copied LoRA is hashed before it replaces the published file, so a bad copy leaves the published one in place.
- **`capture_frame` resolves a path before it accepts it**, so a raw `..` path is refused. It always writes `status: draft` and the new overlay name, strips colour profiles and keeps file modes. A background id can't point outside its set. Chromatic aberration's shift is clamped to the image. Whole floats from 2^53 serialise the way JavaScript writes them, so a content hash still matches a JS verifier.
- **The example lamp-room figure box gives the keeper's head room.** `character_area` is `{x: 128, y: 256, width: 272, height: 768}`: left of centre, to the bottom edge, clear of the sill lamp and the wall picture, and tall enough for the head. The scene is a draft, edited in place, and its background seeds are unchanged.

## [0.3.0] - 2026-11-19

### Added

- **Frame effects (wire 1.17, #63, epic #47).** A frame may list `effects`, applied in order in `frames.compose` to the art once it covers the window, inside the window only, before the overlay and text: `barrel` (`strength`), `scanlines` (`spacing`, `thickness`, `opacity`), `noise` (`amount`, `monochrome`), `chromatic_aberration` (`shift`) and `vignette` (`strength`, `start`), each with every parameter required and bounded, at most eight (`frame_effects.py`). They are part of the frame's YAML, so reviewed with it and in its hash; an empty list is left out of the hash, so every frame without effects keeps its hash. Pillow only (no numpy; the `frames` extra is unchanged). Byte-stable: the noise is SHAKE-256 of a fixed tag, the art's sha256 and the effect's place, so the same art and frame give the same PNG in any compose (draft, edit redraw, preview, teaser bake), and the tests pin each effect's output. The browser's SVG preview can't draw effects; argus-assay should say "effects not previewed: the baked PNG is what's reviewed" for a frame with any. The example harbour-camera frame has mild ones. [docs/catalogue.md](docs/catalogue.md#effects).
- **The spoiler list reads a project's frames.** `GET /projects/{id}` scans each of the project's own frame files as raw text (every string and every comment) and reports hits by rule number in `checks.spoiler_rules`; approving such a frame through `POST /frames/{id}/{version}/review` is refused (409, `held by spoiler rule N`). Text drawn into an overlay PNG can't be scanned: the frame review docs say the reviewer checks the overlay by eye.
- **A project's own frames, and building an overlay from HTML (wire 1.16, #62, epic #47).** A teaser project may keep reviewed frames in `<project>/frames/`, named `<project>/<name>` (`example-teasers/harbour-feed`): the id is in the YAML, so it is in the hash, and a global frame's id has no `/`, so the two never collide. Where a file lives decides its scope (`frames.frame_scope`): `load_frame` refuses a scoped id outside its project's `frames/` and an unscoped (or another project's) id inside it. The server merges them into its frame table, so they are listed (`GET /frames`, with the new `FrameInfo.project`, and `file` relative to the projects directory), served, previewed, laid out and reviewed through the frame routes, which take the two-part id with the `/` plain or encoded (a `frame_id` URL convertor; the version in those routes is now digits only, so the id parses one way). `project.yaml`'s `frames`, a viewpoint identity's `frame` and the teaser links take them (`projects.FrameLink`, which dumps as a `Ref`, so project files hash as before); the checks report a frame of another project; a teaser draft pins the frame by hash as before, and a card draft refuses a project's frame (422). Global frames and their hashes are unchanged. **`scripts/capture_frame.py`** renders a local HTML page to a transparent PNG with Playwright's Chromium (every non-`file://` request refused) and writes or updates a draft frame YAML from a JSON spec (window, text slots), recording in comments, so no hash moves, the rebuild command, the sha256 of the HTML and of every local file it loaded, the vendored kit's name and commit, and the Playwright and Chromium versions; it never overwrites an approved or retired frame and validates before replacing anything. Playwright isn't a dependency (the tests use a stub renderer). Example: `example-teasers/harbour-feed` v1, a harbour-camera overlay made of its own CSS, full bleed, now the `lamp` identity's frame and T2's. How to vendor a kit such as monohud at a pinned commit: [docs/catalogue.md](docs/catalogue.md#building-an-overlay-from-html). The API fixture's server now has an empty projects directory, so it is the card demo wherever it runs.
- **The identity check on each teaser (wire 1.15, #51, epic #47).** After a teaser of an embodied identity is composed, argus-proof's `POST /score` scores its unframed art (`art.png`), cropped to the scene's `character_area` (the art's own pixels: mint refuses art of another size or with an EXIF orientation, and checks proof's echo of the crop), against the identity's `proof_export` on its `check_metric` (`identity_check.py`). The result is recorded in the draft's `auto_check.identity` (`IdentityCheck`): `outcome` (`passed`, `below`, `uncalibrated`, `skipped`, `unavailable`, `error`), the reason in words, metric, score, `min_score`, export, crop, and proof's provenance (`proof_version`, the scorer's name, version and pinned `model_file`). Under `min_score`, with no references to score against (an embodied identity with no `proof_export`), or with proof unreachable, answering 503 or refusing, the draft is held with the reason; an uncalibrated score (no `min_score` yet) is recorded and not held on, but can't stand in for the moderator. A viewpoint identity is skipped, saying why. A teaser's `auto_check` is now recorded whether auto-moderation is on or not; with it off, `passed` is false and `held` says so, and only with it on, and every check passed, is the moderator's approval recorded. `POST /drafts/{id}/identity-check` (moderator) runs a pending teaser's check again, against the files it was made from. `ProofClient.score` and `TrainingClientError.status` in `training_clients.py`; new capability `identity_check` (proof configured, not read-only). [docs/projects.md](docs/projects.md#the-identity-check).
- **Identity references carry an argus-cortex `Provenance`, and a real person's needs consent (#48).** `Reference.provenance` is cortex `Provenance` JSON (replacing the `generated`/`licensed`/`personal` label and `consent` id), checked server-side by `references.py` with cortex's models: only cleared kinds (`stock`, `synthetic`, `consented`) are approved, and a `consented` one needs its `ConsentRecord` in the private `ARGUS_MINT_CONSENT_DIR` (`<release_sha256>.json`), matching the provenance (`consent_matches`), binding the image's sha256, and covering `training` of the face today (`consent_valid`). Problems appear in `checks.problems` and block approving the identity; they never name the subject. Training checks again whenever it uses the references (the `select` and `evaluate` steps), so a consent revoked after approval stops it. `projects.py` stays pure.
- **Training an identity's LoRA (wire 1.14, #50, epic #47).** For an approved embodied identity with a reviewed `training` block, the moderator runs six steps one at a time, `POST /projects/{id}/identities/{identity}/{version}/training/{step}`: `candidates` (darkroom renders of the identity's prompt on one checkpoint, no LoRA, `batch` priority, derived seeds, safety rejections retried and recorded), `select` (argus-curator uploads and scans them with faces on, `face_source` keeps one adult identity, mint ranks and splits the closest into `train` images and `held_out` references, curator exports both by `selection`; a sha256 check refuses a reference that is a training image), `caption` (argus-lens `/caption/batch`, its `training` caption with the trigger word first, written as `<image>.txt`), `train` (argus-forge `/config` then `/run`, only where forge's training is enabled; the LoRA is hashed and copied into the shared LoRA directory), `evaluate` (argus-proof `/run/stream` against the held-out references, then `/report/{run}`) and `pin` (the report re-read, the LoRA checked against `/report/{run}/manifest`, and a new **draft** identity version saved with `lora`, `proof_run` and `proof_export`). A step runs only when the one before it is done, never twice once done, and never beside another step of the same training; a failed step resumes (rendered candidates stay, a forge or proof run already started is followed). Every run of every step is recorded (inputs, the sibling's scan or run id, outputs, error) under `ARGUS_MINT_TRAINING_DIR`; a job a restart cut off reads as failed. `GET …/training` reports each step's status and the one step that may start next. Approving an identity with a `lora` is refused unless a passing training run pinned exactly it. `Identity` gains `proof_export` (pinned with `lora` and `proof_run`, all three or none), `check_metric` (`identity` or `likeness`), `min_score` and `training`, each left out of its hash while unset. Curator has no consistency measure without a face, so a `likeness` identity stops at `select`. New settings `ARGUS_MINT_CURATOR_URL`, `LENS_URL`, `FORGE_URL`, `PROOF_URL`, `TRAINING_DIR`, `TRAINING_EXPORTS_DIR` (the exports volume curator, forge and proof share) and `LORAS_DIR`; new capability `identity_training`. Thin clients in `training_clients.py`; the steps in `training.py`, behind `Protocol`s. [docs/projects.md](docs/projects.md#training-an-identity).
- **Posting, anchoring, and minting made optional (wire 1.13, #52, epic #47).** After both approvals a draft can be posted, published, both or neither.
  - **Posting.** `POST /drafts/{id}/posted {where, url, at, sha256}` records a post of an approved teaser's image, refused (409) when `sha256` isn't the draft's `image_sha256`, the draft isn't a teaser or isn't approved, or its image changed on disk. A draft can have several posts; the same post sent again is recorded once (200). Posts are kept beside the draft in `posts.json` and listed in `GET /drafts/{id}` (`posts`). Auth is a new scoped **poster token**, `ARGUS_MINT_POSTER_TOKEN` (argus-herald's), accepted by this route only; the moderator token works there too, and the server refuses to start when the two are equal. New capability `post`.
  - **The feed.** `GET /posts/ready` (open, paged, `?project=`) lists approved teaser drafts newest first, with the image URL and sha256, alt text, quote, attribution, label, `current` and the posts so far; a posted one stays listed, marked `posted`. argus-herald polls it; mint never pushes.
  - **Anchoring.** `argus-mint teasers anchor <project> --ledger --epoch [--tree]` anchors a Merkle root over the image sha256s of the project's posted teasers that no earlier anchor holds (each leaf's value is the PNG's sha256, OpenZeppelin `["bytes32"]` leaves), sharing `anchor`'s code: the epoch is checked first, the tree is written before sending, keys come from a keystore or the environment. The anchor (epoch, root, leaves, tx, tree path) is recorded under `ARGUS_MINT_ANCHORS_DIR/<project>/anchors.json`.
  - **Minting teasers.** `publish` (HTTP and CLI) takes an approved teaser too. Its metadata is a card's document with a `TeaserProvenance` (`kind: "teaser"`: each linked file's id, version and hash, the background's sha256, the frame, the unframed art, and the inpainting request for an embodied identity), described by its alt text, and its asset id is `keccak256(utf8("argus-mint/teaser/<project>/<T n>"))`. `metadata.content_hash()` stays the one hash. Card metadata, hashes and vouchers are byte-identical (`test_posting::test_card_metadata_is_byte_identical`).
  - **The tracker** fills `posted` (a draft of the teaser has a post) and `minted` (a draft of it is published).
  - **Export.** `argus-mint export <project> --out DIR` writes `T<n>.png` (the reviewed bytes) and `T<n>.json`: the linked files and hashes, background (with its seeds and checkpoint), frame, texts, seeds, checkpoint, LoRAs, inpainting input, reviews, posts, and each anchor with the image's Merkle proof.

- **Backgrounds and teaser drafts (wire 1.12, #49, epic #47).** A moderator-only job renders an approved scene's `backgrounds` through darkroom at `batch` priority: the scene's fixed prompt with the project's `style_lora` when it has one (recorded in each background's request; refused up front when darkroom's `/models` has no one-LoRA workflow for the checkpoint, `darkroom.check_render`), seeds derived from the project, scene and number, safety rejections retried with the next seed, every attempt recorded (`backgrounds.py`, `server_teasers.py`). They are stored under `ARGUS_MINT_BACKGROUNDS_DIR` (default `backgrounds`), one `manifest.json` per scene version, and the moderator approves or rejects each one, bound to its sha256. `POST /projects/{id}/teasers/{n}/draft` makes a teaser draft from the newest approved teaser links, refused unless the links, project, line, identity, scene, frame and chosen background are approved, every linked text has a fresh passing SingGuard verdict, no spoiler rule matches and the project has no problems. An embodied identity is inpainted into the scene's `character_area` through darkroom's image-to-image with a mask (`init_image.mask_base64`; its LoRA plus the project's style LoRA, at most two; `darkroom.check_inpaint` reads `/models` first); a viewpoint identity's teaser uses the background as is. Then the frame, the line's published text in `quote`, the attribution and the "generated image" label, baked to a PNG with critical chunks only (`teasers.bake_png`), byte-stable. `CardDraft` gains `kind` (`card`, the default, or `teaser`) and a `teaser` record (each linked file's id, version and hash, the background's id and sha256); `asset_id` and `consumer` become optional for teasers only, so card drafts, their hashes and provenance are unchanged. A teaser isn't edited or published as a card. `RenderRequest.init_image` records an inpainting input by sha256; `DarkroomClient.generate(req, init=...)` sends it and checks darkroom's record names the same input, mask and denoise. `render.render_requests` is the retry loop for any request builder. `GET /projects/{id}/tracker` reports each teaser's stages as mint works them out (`quote_final`, `concept_chosen`, `image_made`; `posted` and `minted` reserved, false) with its drafts' status and `awaiting`, so a UI never computes them. New capabilities `backgrounds` and `teasers`; `DraftSummary` gains `kind` and `teaser`. Example: a full-bleed teaser frame, `frames/example-teaser-v1` (`scripts/make_teaser_frame.py`), used by `projects/example-teasers`.

- **Teaser projects: files, checks and review (wire 1.11, #48, epic #47).** A project directory under `ARGUS_MINT_PROJECTS_DIR` holds `project.yaml`, `identities/`, `scenes/`, `lines/` (one quote per file, verbatim `text` plus `published`) and the teaser links, `teasers/<project>-v<n>.json` (`projects.py`, pure). Every file, the links included, is versioned and reviewed like a template (`catalogue.record_decision`, which now also approves JSON). `GET /projects`, `GET /projects/{id}` and `POST /projects/{id}/files/{kind}/{item}/{version}` (save a draft; approved and retired files never change) report cross-file problems, private spoiler-list hits (by rule number only, `ARGUS_MINT_SPOILERS`, `spoilers.py`) and SingGuard verdicts from darkroom's text pre-flight under the project's own `policy` (default `default`). The verdicts are stored in each file's `guard` block (field, text sha256, policy, outcome; not hashed, never taken from a client, `catalogue.record_guard`) and hold until the text or policy changes, so a restart keeps them. `POST /projects/{id}/files/…/review` refuses to approve while a spoiler rule matches or any text lacks a passing verdict (judging what's missing, with a darkroom), and teaser links until every line, identity and scene they name is approved. New capability `author_catalogue`. `DarkroomClient.check_text` takes a `policy`. Example: `projects/example-teasers` (neutral content). [docs/projects.md](docs/projects.md).

- **`requirements-test.txt`**: the test dependencies for a plain pip venv (`pip install -r requirements-test.txt && pytest`, no install of argus-mint needed: pytest gets `pythonpath = ["src"]`). ai-code-auditor's `validate_patch` builds its test environment from it, so fixes here are proven by pytest rather than lint only (cf. agent-composer#61). Pins match `uv.lock`; `tests/test_requirements_test.py` fails if they drift or a dependency is missing.
- **CLAUDE.md has a "Must never happen" table (#41).** Each row names the test or CI job that catches it, or says UNENFORCED with a follow-up issue (#53, hard rule 6, consumer-side). The prose that walked through modules is cut to the facts the code doesn't show (26 KB to 20 KB).
- New checks for rules that had none (`tests/test_must_never.py`): the pure core imports no network client (rule 8); no contract ABI has an ERC-20 surface, a payout-shaped function or a payable other than `Card.mint` (rule 5); no CLI option takes a key; OpenZeppelin's pinned commit and `evm_version = "cancun"` move together; compose publishes the Kubo RPC on 127.0.0.1 by default. CI's `verifier` job rebuilds `tests/fixtures/merkle.json` with `@openzeppelin/merkle-tree` and fails on any difference.

### Changed

- **A bio holds no numbers (hard rule 4).** A reply with a digit, in any script, is an unusable attempt and is retried, like one with stray braces. The name goes in after the check, so a name with digits is fine.
- argus-cortex is pinned `>=0.9,<0.10` (was `>=0.6,<0.7`), so the `server` extra has the suite's paved-road helpers (`fs`, `net`, `auth`, `limits`; ai-code-auditor#56).
- Id and value checks use `fullmatch` (argus-cortex's `fullmatch` codemod, ai-code-auditor#56), so they match the whole string: draft, sample-job and library entry ids, CIDs, template variable and frame slot names, and the SIWE domain, scheme, URI, resources, nonce and date-times. `$` also matches before a final newline, so a value followed by `\n` used to pass these checks.
- **`submit` needs `--card`** (or `$ARGUS_MINT_CARD`) and refuses a voucher whose EIP-712 domain names another contract: its pre-flight checks ran against the contract the voucher named, so a forged voucher could point them, and the payment, at any contract.
- **`publish --dry-run` signs with a throwaway key, never the real one** (and doesn't load it), so a dry run's voucher (local pins, maybe placeholder art) can't mint. `signer_is_ephemeral` is always true for a dry run.
- **Wire 1.10: slot texts are bounded.** `texts` in draft, edit, sample, preview and layout requests takes at most 16 slots, named like frame slots, each up to 2000 characters.
- `freeze --uri` takes only `ipfs://<cid>` or a bare CID, checked before connecting: a freeze can't be undone.
- Provenance `art` must be an `ipfs://` URI; a bare CID is refused. A render without variables leaves `variables` out of provenance, as with `loras`. Whole floats of 1e21 and more stay floats in hashed JSON, as JavaScript writes them.
- A frame's overlay and fonts must be paths inside its directory (relative, no `..`, no symlink out).
- A template can't offer a LoRA option it already applies in `loras`.
- `Library.thumbnail` serves widths 1 to 1024, rounded up to one of a few cached sizes.
- `ARGUS_MINT_*` settings that are set but empty take their defaults.
- `chain.connect`'s error names each RPC by scheme and host only: provider keys stay out of it.

### Fixed

- A teaser draft checks the spoiler list against its project's own frame again (its YAML's strings), as it does the linked texts, so a rule added after the frame was approved holds the teaser.
- `scripts/capture_frame.py` refuses to write a PNG that is the overlay of an approved or retired frame (a spec copied for a new version that still names the old PNG), and puts the PNG back whatever stops the capture.
- The identity check never raises on unreadable art or a proof answer whose `metrics` isn't an object: both are `error` records that hold the teaser.
- **The example's T1 figure fits the lamp room (#67).** `projects/example-teasers` painted the keeper as a head-and-shoulders portrait over the whole 448x704 centre of the lamp room, over the lamp on the sill. The lamp-room scene's `character_area` is now a standing figure's box left of centre, `{x: 96, y: 512, width: 288, height: 512}` (under half the old area, clear of the sill lamp, the wall picture and the wall lamp in each of the scene's three backgrounds, and running to the bottom edge, so the mask has no edge below the figure). The keeper's `prompt` asks for a three-quarter length figure standing in a dim room, seen from a few steps away and lit from one side by lamplight; its `negative` turns away close-ups and flat front lighting. Both files are drafts, so they are edited in place (the scene's background seeds are unchanged). darkroom thresholds the mask at 128 and pastes the result back through it, grown by 8 px, so a feathered mask edge from mint would be thrown away; no mask change here.
- `cards.write_atomic` writes a unique, fsynced temp file and removes it on failure; catalogue decisions validate the edit in a temp file and rename it over the original, so neither is left half-written.
- `bios.clean` never returns more than `max_chars`, and a bio's `max_chars` holds once the name is in.
- darkroom: a record without `guard.enforcing_policy` is an error, not a pass; a `complete` event without a record or with malformed data is an error result, not an exception; the text check turns a non-JSON or non-object answer into a `DarkroomError`; `final_prompt` matches darkroom 0.2's trigger-word rule (whole words, any case).
- `indexer.follow` pins the last block's hash before reading logs and checks it after, refuses logs from another branch, and skips `removed` logs.
- `argus-mint sample` keeps a render's art, seed and framed preview when its bio fails. `draft --library` refuses `--lora` cleanly (exit 2); `create_draft` refuses a library entry with a renderer with a `ValueError`.
- Every pin of a card is named by template, version and seed (the metadata pin was named by template only).
- Unreadable or oversized art is a `FrameError`, not a 500. Mixed-case blocklist terms match.
- `scripts/api_fixture.py` writes nothing unless its sample job finished `done`.
- verifier: a malformed drand beacon returns `{ok: false}`; `readRevealedSecret` honours `block` and skips removed logs.
- Tests that passed vacuously (no example frames, bios or demo mints found) or asserted too little (unsigned owner edits, a live publish without a signer, the CLI's `--text`/`--bio` checks) now check what they claim.

## [0.2.2] - 2026-11-16

### Added

- **The bio writer leases the GPU through the argus-iris broker (#33).** With `ARGUS_GPU_COORDINATOR=broker` (and `ARGUS_GPU_BROKER_URL`, `ARGUS_GPU_BROKER_TOKEN`, `ARGUS_GPU_TENANT_MANIFEST`, `ARGUS_GPU_BROKER_FALLBACK`), each bio reply is written under a lease on `ollama:<model>`: `interactive` for a draft, `batch` for samples (`ChatWriter.batch()`). The committed `gpu-tenant.yaml` declares the `bio` kind; a test keeps it valid and equal to `argus_mint.gpu`'s figures. Renders are unchanged: darkroom takes its own leases. A refused or timed-out lease is a `BioError`. Unset, or without argus-cortex installed, nothing is leased. The image sets `ARGUS_GPU_TENANT_MANIFEST=/app/gpu-tenant.yaml`; compose, `.env.example` and docs/deploy.md list the settings.
- **Drafts record what made them (wire 1.9, #34).** `CardDraft.made_with` is written when a draft is created: `{"argus-mint": <its version>}`, plus `"darkroom": <version>` for a draft rendered through darkroom, taken from the generation's record (`darkroom_version`). Library and supplied-art drafts leave darkroom out: this draft didn't ask it for anything. It is empty on older drafts, which still load, and stays out of provenance and the metadata. `GenResult` and `Rendered` carry the renderer's version. The API fixture is re-recorded with it.
- **A `docs/` set, one topic per file (#35)**, for argus-assay's `/docs`: [review.md](docs/review.md) (who approves what, owner sign-in, auto-moderation), [drafts.md](docs/drafts.md) (statuses, `awaiting`, attempts, publish), [catalogue.md](docs/catalogue.md) (templates, families, the darkroom check, frames, bio templates, their review), [customise.md](docs/customise.md) (owner styling: layout, fonts, tint maths), [api.md](docs/api.md) (HTTP endpoints) and [cli.md](docs/cli.md), generated from the CLI by `make cli-docs`; `tests/test_cli_docs.py` fails when it's stale.
- **Sample and library runs ask darkroom for the GPU at `batch` priority.** `DarkroomClient` takes `priority` and sends it as `X-Argus-Priority`; `DarkroomClient.batch()` is a copy at `batch` sharing the connection. `POST /samples`, `argus-mint sample` and `argus-mint library-build` use it, so on a darkroom behind the argus-iris GPU broker (darkroom#53) they wait behind a person's render. Drafts a moderator or owner is waiting on send nothing: darkroom's default, `interactive`. The 409 retry stays: a darkroom without the broker still runs one generation at a time.

### Changed

- **argus-cortex 0.6** (`argus-cortex[server,remote]>=0.6,<0.7` in the `server` extra), for its GPU broker client.
- **The portrait library covers template v3's 11 checkpoints (#6).** A v3 library (48 groups, seed 8453) now has 48 of 48 images on each checkpoint, including Flux schnell, FLUX.2 Klein 9B and SD3.5 Large: 528 images, none lost to the safety check.
- **The API fixture is re-recorded from the v3 library.** Its approved template is v3 (v4 awaits catalogue review), and its library subset has six whole groups on all 11 checkpoints. `scripts/api_fixture.py` now takes the template from the library's manifest instead of assuming v2, and draws the drafts' stand-in art from the template's default checkpoint. Record it with `--library library-v3`.

## [0.2.1] - 2026-11-14

### Added

- **Sampling per checkpoint (wire 1.8, #6).** A template's `sampling_by_model`, keyed by a checkpoint it lists, overrides the family's sampling. Flux schnell needs it: it shares darkroom's `flux` workflow with dev but takes about 4 steps, not 20. Like the per-family fields, it is left out of the template hash while empty, so existing templates keep their hash.
- **Templates are checked against darkroom's workflows (wire 1.7, #10).** `darkroom.check_template` reads darkroom's `GET /models` and reports anything that would make a render fail with a 400:
  - a checkpoint, LoRA, sampler or scheduler darkroom doesn't have
  - a checkpoint with no workflow for a LoRA count the template allows
  - a workflow given a negative prompt, `guidance` or `clip_skip` it has no slot for, or missing `guidance` it needs

  It runs in three places. `argus-mint preflight` runs it before the text check. The server serves it at `GET /templates/{id}/{version}/check`, with the `check_templates` capability. Approving a template through the API is refused (409) while it reports problems.
- **Darkroom's workflow is recorded with each attempt.** Each attempt keeps the workflow's name and sha256 (`attempts[].workflow`) in drafts, library entries and `publish` output.
- **Provenance records the render's choices (wire 1.6).** The metadata's `provenance`, which the voucher's `contentHash` covers, gains `variables`, `model` (the checkpoint) and `loras` (name and weight; a whole weight is written as an integer, so every JSON library hashes the same bytes). With the template hash and seed they rebuild the exact render request, so a card's art can be reproduced and checked from public data alone (hard rule 7). The variables come from the template's fixed lists, so no free text is added (hard rule 1). They are left out when unset: cards minted before this keep their `contentHash`, but don't say which variables, checkpoint or LoRAs made them. `Provenance.for_render` builds the block for both the CLI and the server.

- **The portrait library in the API fixture** (#14), for argus-assay's and argus-studio's demo mode. `fixtures/api/library.json` is `GET /library` for six whole groups of the pre-rendered library (every checkpoint each, ids and group numbers as in the full library), with a 640 px JPEG per entry in `fixtures/api/library/`. One recorded draft is made from a library entry.
- `scripts/api_fixture.py` takes its art and library subset from a built library (`--library`, `--groups`); `ART.png` arguments are optional. The fixture's copy of template v2 also offers LoRA options, for the picker.
- `tests/test_api_fixture.py` fails when the fixture is stale: wire version, response shapes, missing images, groups missing a checkpoint.

### Changed

- **Template v2** drops `sdxl/makeArtNotGoon_v8` (weaker output) and adds Flux dev (`flux/flux1-dev-fp8`), with its own sampling (guidance 3.5, 20 steps) and no negative prompt. It lists seven SDXL checkpoints and Flux dev.
- **Template v3 (draft)** rewords v2's prompt for the same checkpoints and variables:
  - the subject is "fully clothed in a tunic", and the negative prompt starts with nudity terms;
  - the risky roles are described (a giant "dwarfing the room", a cyborg "with metal limbs and glowing implants", a centaur "with a horse's body below the waist");
  - the prompt asks for no lettering, and colour "none" becomes "plain".

  A full library (48 groups × 8 checkpoints, seed 8453) got 384 of 384 images, against v2's 371 (13 lost to the safety check, nearly all for nudity), with 11 safety retries against v2's 46. Giants, cyborgs and Flux's stray handwriting improved. Centaurs still come out as a rider or a figure beside a horse.
- **Template v3** also adds Flux schnell (4 steps), FLUX.2 Klein 9B (`flux-klein`: 4 steps, cfg 1, no negative prompt) and SD3.5 Large (`sd35`: `euler`/`sgm_uniform`, 28 steps, cfg 4, with the negative prompt). `preflight` finds no workflow problems with the 11 checkpoints on darkroom 0.1.3. The library doesn't cover the three new checkpoints yet.
- The fixture is re-recorded at wire 1.8 (it was 1.3).

### Fixed

- **`check_template` checks a checkpoint darkroom lists without a family** against its path's family's workflows (as darkroom reads it). Before, only family-agnostic workflows matched, so a Flux workflow's missing slots went unreported.
- **`DarkroomClient.models()` waits at most 30 s**, not the 900 s a generation may take, so a stalled darkroom can't hold a template check, an approval or `preflight` for 15 minutes.
- `check_template` no longer passes every LoRA when darkroom lists no LoRA files (only a reply without a `loras` key goes unchecked), and a family-agnostic workflow listed before the family's own no longer hides that workflow's missing slots. A malformed `GET /models` reply raises `DarkroomError` instead of a 500.
- **Whole numbers in a card's style hash the same in JavaScript.** A tint `strength` or background `opacity` of exactly 0 or 1 was written as `0.0`/`1.0` in provenance, which a JS verifier rewrites as `0`/`1`, so its `contentHash` didn't verify. They are now written as integers, like LoRA weights. Styles exist since 0.2.0; no card minted so far has one.

### Documentation

- **README catches up with the code (#23).** It now lists the sample image routes (`GET /samples/{id}/{n}/art|framed`), how an owner edit is signed (`POST /drafts/{id}/challenge` with `action: "edit"`, then `/edit` with the same fields), and that a rejection closes only that image. It also covers every `serve` setting, plus `argus-mint frames`, `library list`, `schema --check` and the `serve` and `preflight` options. `argus-mint serve --help` lists every setting too.
- CLAUDE.md imports the Argus suite map (argus-cortex `SUITE.md`) and documents the `dev`/`main` branch model; a suite check runs on `dev`, `main` and tags.

## [0.2.0] - 2026-11-09

### Changed (breaking)

- `argus-mint mint` is gone. A card is now `draft` → `review` (the moderator and the owner each approve the exact image) → `publish`, and nothing is pinned or signed before both approvals. Scripts that called `mint` need the three steps; `submit` takes `publish`'s output as it took `mint`'s.

### Added

- **Image review before publishing.** `argus-mint mint` is replaced by `draft` (render and frame into a local draft), `review` (the moderator and the owner each approve or reject the exact image, bound to its sha256) and `publish` (pin, metadata, signed voucher). `cards.check_publishable` refuses a draft that lacks either approval, was rejected, or whose files changed. Nothing reaches IPFS or a voucher before both approvals.
- **Frames.** `frames` module and `[frames]` extra (Pillow): a reviewed PNG overlay with an art window and an optional name slot, composited onto the render. Provenance gains optional `frame` (id, version, hash) and `art` (the unframed render's ipfs:// URI). Both are omitted when unset, so existing cards' `contentHash` is unchanged. `argus-mint frames` validates a directory of frames; there's a placeholder `frames/example-plain-v1`.
- **Card text and bios.** Frames have named text slots (`texts:`) with fonts, wrapping, shrink-to-fit and ellipsis clipping. `bios` module: a reviewed bio template prompts a language model (`ChatWriter`, OpenAI-style `/chat`; the example uses Mistral NeMo). The model sees only fixed-list values and a `{name}` token, and the real name goes in afterwards. darkroom's text pre-flight screens each bio (`DarkroomClient.check_text`), retrying flagged replies. `draft --bio --writer --text slot=value`. Provenance gains optional `bio` (template id, version, hash, model); the bio becomes the metadata `description`. The card-green frame ships with Cinzel and Crimson Text (SIL OFL).
- **`argus-mint sample`** renders a few combinations of a draft template (optionally framed) to local files for its reviewer, through `render.render_for_review`. It never pins, signs or mints.
- **`argus-mint serve`**: the card workflow over HTTP for argus-studio and argus-assay (`server` extra, port 8108). It lists templates, frames and bios; creates, lists and shows drafts and their images; takes reviews; and publishes. The moderator authenticates with a bearer token. The owner signs an EIP-4361 challenge naming the draft, the decision and the image hash, so neither can act as the other. It uses cortex's write guard and CORS, a read-only mode, and `/health` capabilities. The wire contract `schema/mint-wire.schema.json` comes from `argus-mint schema`, and demo-mode fixtures live in `fixtures/api/`. A Docker image (`ghcr.io/smk762/argus-mint`, published on tags) and a compose profile run it. The CLI and the server share `workflow.create_draft`/`publish`.
- **Catalogue review over HTTP (wire 1.1).**
  - **Samples:** `POST /samples` runs sample cards of a draft template, frame or bio template as a background job, with `GET /samples` to fetch them.
  - **Frame previews:** `POST /frames/{id}/{v}/preview` shows a frame on a draft's or sample's art.
  - **Decisions:** `POST /{templates,frames,bios}/{id}/{v}/review` approves or retires a file. `catalogue.record_decision` writes the decision into the YAML, keeping its comments, and restores the file if it no longer validates.
  - **Listings:** they gain `file` and, for templates, `combinations`; `/health` gains the `sample` and `review_catalogue` capabilities.
- **LoRA choices and sampling per checkpoint family (wire 1.5).**
  - **LoRAs:** templates offer `lora_options` (reviewed: allowed weights, trigger words, compatible checkpoints) and `max_loras`. Renders choose from them with `--lora NAME[@WEIGHT]` or `loras` on `POST /drafts` and `/samples`.
  - **Sampling per family:** `sampling_by_family` sets sampling per checkpoint family, and `Sampling.guidance` covers Flux.
  - **Negative per family:** `negative_by_family` sets the negative prompt per checkpoint family (`""` for Flux, which has no slot for one).
  - **Hashes:** templates that use none of this keep their hash.
  - **darkroom:** LoRAs and families other than SDXL need argus-darkroom 0.1.3 or later with a workflow directory (its Docker image's default), which picks a workflow per family and LoRA count.
- **Selectable checkpoints and a pre-rendered library (wire 1.4).**
  - **Checkpoints:** templates gain `models`, a reviewed list of checkpoints a card may use. Choose one with `draft --model`, `sample --model`, or `model` on `POST /drafts` and `/samples`.
  - **Building:** `argus-mint library build` renders diverse combinations on each checkpoint, with the same variables and seeds, safety-checked and resumable.
  - **Serving:** `/library` and `/library/{id}/image` serve the library, and `POST /drafts` with `library` (or `draft --library --entry`) makes cards from it without a GPU, if the approved template renders exactly that request.
  - **Template v2** lists the eight SDXL checkpoints.
- **Owner edits and styling (wire 1.3).**
  - **Endpoint:** `POST /drafts/{id}/edit` lets the card's owner change its name, bio, display text and style, by signing a challenge that covers exactly that change. The moderator only approves or rejects.
  - **Styles** (`metadata.CardStyle`): a border tint (`frames.tint_matrix`, the same numbers Pillow and an SVG `feColorMatrix` use), plus per-slot text colour, an effect (shadow, outline or glow) and a background box. Any colours; `style_locked` frames refuse them.
  - **Browser preview:** `POST /frames/{id}/{v}/layout` and `GET /frames/{id}/{v}/fonts/…` let a browser draw the card as SVG while it is styled. The baked PNG is what's reviewed.
  - **Provenance** gains optional `style`. Create, samples and frame previews accept a style too.
  - **Redraw:** the card is redrawn on the same art, and both approvals are needed again.
  - **History:** `CardDraft.edits` records each change, and `BioRecord.edited` marks a bio a person changed.
- **Auto-moderation** (`ARGUS_MINT_AUTO_MODERATE=1`): the platform gates on safety, the owner on quality.
  - **When it approves:** when darkroom's image and text checks passed and the name and display text pass the word filter, the moderator's approval is recorded automatically.
  - **When it holds:** otherwise the draft waits for a human moderator, with the reasons in `CardDraft.auto_check`.
  - **The word filter:** `moderation.WordFilter` is better-profanity (new in the `server` extra) plus `ARGUS_MINT_BLOCKLIST`.
- `templates/example-portrait-v2.yaml` (draft): clean full-bleed portraits for framing, without the card frames, lettering and badges v1's "card art" produced.

## [0.1.0] - 2026-11-08

First public release, covering milestones M0–M5. Pre-alpha: the Python API may still change, and the contracts have not had an external review. The Base mainnet deployment is a demo, not a production deployment.

### Added

- Pre-review demo on Base mainnet: same contract addresses as testnet (deployer's first transaction), Sourcify-verified, six cards rendered fresh, pinned on a VPS node, minted and frozen by `demo/base/mint-batch.sh`.
- `scripts/kubo-vps.sh`: native Kubo as a systemd service for a public pinning node. Docker port publishing (rootless especially) left the node unable to accept incoming connections, so gateways couldn't fetch new images.
- M5 live demo on Base Sepolia: contracts deployed and Sourcify-verified, card #1 rendered through darkroom, pinned, minted and frozen, epoch 1 Merkle root anchored. Outputs and a JS verification script are in `demo/base-sepolia/`, and the README has the walkthrough.
- On-chain CLI: `submit` (voucher → `Card.mint`), `freeze` (fix tokenURI at ipfs://), `anchor` (Merkle root → Ledger, with the tree dump). Each pre-checks what the contract would refuse and decodes custom-error reverts. `keys` module: Foundry keystore signers (password file for unattended use, or a hidden prompt) alongside `$ARGUS_MINT_SIGNER_KEY`; `mint --account`. `chain.send(value=)`, `chain.explain_revert`.
- `compose.yaml` with a pinned Kubo node (`make ipfs` / `make ipfs-down`); the example template now names real darkroom models. Verified end to end: darkroom render → Kubo pin → metadata → signed voucher.
- darkroom render client (`darkroom.DarkroomClient`): guarded generation over SSE with record and image-hash checks, outcomes mapped onto the retry protocol; `argus-mint preflight` checks every template combination before approval; live `mint` (`--darkroom`, `--ipfs-api`). Templates gain `sampling` and weighted LoRAs with trigger words.
- Keyless RPC: public Base endpoints with `chain.connect()` failover; contract verification defaults to Sourcify (free), with Blockscout or Basescan as options.
- Base as the target chain: `networks` module (Base 8453, Base Sepolia 84532), `mint --network`, Foundry RPC and Basescan verification config, `make deploy`, `.env.example`, and `Web3Rpc(head="safe"|"finalized")` for following OP Stack safe/finalized heads.
- M4 verifier: ES module under `verifier/` (Merkle proofs, Ledger root/commitment/reveal reads over JSON-RPC, on-chain `verify` cross-check, drand quicknet BLS beacon verification), tested against OpenZeppelin and Python proof fixtures, real quicknet rounds, and JSON-RPC responses recorded from anvil.
- M3 clients: `render` (darklight `Protocol`, safety rejections retried with sha256-derived seeds up to `max_attempts`, every attempt recorded; non-safety errors stop at once), `pin` (`Pinner` protocol, `KuboPinner` for a self-hosted node, `LocalPinner` for tests/dry runs), `ledger` (`LedgerClient`), `indexer` (stateless confirmed-blocks follower with deep-reorg detection, `Web3Rpc` adapter), `chain` helpers, and the CLI (`templates`, `mint --dry-run`).
- M2 contracts: `Card` (ERC-721 + ERC-4906 + ERC-2981, EIP-712 voucher mint, live base URI then per-token freeze to `ipfs://`), `Deed` (ERC-721 + ERC-5192 soulbound, one deed per record id, holder may burn), `Ledger` (sha256 commit/reveal and Merkle-root anchors per epoch, write-once), `Deploy.s.sol`. Forge tests cover every revert, fuzz voucher fields and proofs, and consume Python-built fixtures; anvil-backed pytest mints a Python-signed voucher and verifies Python-built proofs on a live node.
- Committed contract ABIs in `src/argus_mint/abi/` (`make abi`), checked against the build in CI.
- M1 pure core: `templates` (registry, validation, `fill`; template hash excludes `status`), `metadata` (canonical ERC-721 JSON, `content_hash` over image + provenance), `merkle` (OpenZeppelin `StandardMerkleTree` `["bytes32"]` port with `standard-v1` dump/load), `vouchers` (EIP-712 `MintVoucher` for the `Card` contract), `siwe` (EIP-4361 build/parse/verify).
- Merkle fixtures generated by `@openzeppelin/merkle-tree@1.0.8` (`make fixtures`) for 1, 2, 3, 7 and 1,000 leaves.
- M0 scaffold: Python package from `argus-pkg-template`, Foundry project under `contracts/` with OpenZeppelin Contracts v5.4.0 and forge-std v1.17.0 as submodules, Makefile targets for both toolchains, standalone CI (Python + contracts).

"""Command-line interface (the ``cli`` extra): ``argus-mint`` or ``python -m argus_mint``.

Logs go to stderr and results to stdout: JSON, except ``version``, ``templates``, ``frames`` and
``preflight`` (plain or tab-separated lines) and ``schema`` (which writes a file). ``submit``,
``freeze`` and ``anchor`` check what the contract would refuse before asking for a password or
spending gas.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from functools import partial
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
import structlog
import typer
import typer.core
from argus_cortex.fs import PathRefused, safe_join, write_atomic
from argus_cortex.hashing import sha256_hex
from argus_cortex.peers import PeerRefused, peer_url
from argus_cortex.settings import apply as apply_suite_file
from eth_account import Account
from eth_keys.exceptions import BadSignature
from eth_utils import ValidationError as EthValidationError

import argus_mint
from argus_mint import declared, gpu, merkle, networks
from argus_mint._codec import canonical, hex0x, keccak256, to_bytes32
from argus_mint.bios import BioFailed, ChatWriter, load_bio
from argus_mint.cards import (
    ART_FILE,
    CARD_FILE,
    DRAFT_FILE,
    PUBLISHED_FILE,
    REVIEWERS,
    check_publishable,
    draft_lock,
    load_draft,
    review,
    save_draft,
)
from argus_mint.darkroom import DarkroomClient, DarkroomError
from argus_mint.frames import load_frame
from argus_mint.keys import KEY_ENV, KeyLoadError, load_signer
from argus_mint.library import Library
from argus_mint.library import build as build_library
from argus_mint.library import describe as describe_library
from argus_mint.metadata import ipfs_uri
from argus_mint.pin import KuboPinner, LocalPinner, PinError, Pinner
from argus_mint.render import GenResult, Rendered, RenderError
from argus_mint.templates import (
    LoraChoice,
    RenderRequest,
    combinations,
    fill_for_review,
    load_registry,
    load_template,
)
from argus_mint.vouchers import Domain, MintVoucher, recover
from argus_mint.workflow import RESERVED_SLOTS, create_draft, sample_card
from argus_mint.workflow import publish as publish_draft


class _Cli(typer.core.TyperGroup):
    """Ends an expected failure as one ``error:`` line and exit code 1; anything else is a bug and keeps its traceback.

    ValueError covers this package's refusals (templates, frames, drafts, anchors...) and pydantic's.
    """

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except BrokenPipeError:  # e.g. `| head`: Typer exits quietly
            raise
        except (ValueError, OSError, httpx.HTTPError, DarkroomError, KeyLoadError, PinError, RenderError) as e:
            raise _fail(str(e)) from e


app = typer.Typer(cls=_Cli, help="argus-mint: provenance tokens for game assets.", no_args_is_help=True)

DarkroomOpt = Annotated[
    str | None,
    typer.Option(
        help="argus-darkroom base URL, e.g. http://localhost:8106 "
        "(default: $ARGUS_MINT_DARKROOM_URL, else the suite-wide $ARGUS_DARKROOM_URL)",
    ),
]
PolicyOpt = Annotated[
    str, typer.Option(envvar=declared.POLICY.name, help="darkroom enforcing policy (default: the SFW policy)")
]
AccountOpt = Annotated[
    str | None,
    typer.Option(
        envvar=declared.ACCOUNT.name,
        help="Foundry keystore account (name in ~/.foundry/keystores, or a path); "
        f"password from $ARGUS_MINT_KEYSTORE_PASSWORD_FILE or a prompt. Default: ${KEY_ENV}",
    ),
]
NetworkOpt = Annotated[str, typer.Option(help="base | base-sepolia | anvil")]
RpcOpt = Annotated[
    str | None,
    typer.Option(envvar=declared.RPC_URL.name, help="JSON-RPC URL (default: the network's public endpoints)"),
]


class _Stderr:
    """Resolves sys.stderr at write time (it may be swapped, e.g. by test runners)."""

    def write(self, s: str) -> int:
        return sys.stderr.write(s)

    def flush(self) -> None:
        sys.stderr.flush()


@app.callback()
def _main() -> None:
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=_Stderr()))
    # Typer reads an option's envvar from the process environment only: give it the suite file's values for those.
    apply_suite_file([s.name for s in declared.CLI_SETTINGS if not isinstance(s, declared.EnvOnly)])


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code)


def _darkroom_url(given: str | None, *, required: bool = False) -> str | None:
    """--darkroom, else what argus-cortex's ``peers`` finds: $ARGUS_MINT_DARKROOM_URL, then the suite-wide
    $ARGUS_DARKROOM_URL, each from the environment and then the suite file. A value that is not a URL is an error."""
    if given:
        try:
            parts = urlsplit(given)
            ok = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
            ok = ok and not parts.query and not parts.fragment
        except ValueError:  # an unclosed "[", or a port that isn't one
            ok = False
        if not ok:
            raise _fail("--darkroom must be an absolute http(s) URL with a host, and no query or fragment", 2)
        return given
    try:
        url = peer_url("darkroom", declared.DARKROOM_URL.name)
    except PeerRefused as e:
        raise _fail(str(e), 2) from e
    if required and not url:
        raise _fail("--darkroom (or $ARGUS_MINT_DARKROOM_URL) is required")
    return url


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(argus_mint.__version__)


@app.command()
def templates(
    directory: Annotated[Path, typer.Argument(help="Directory of template YAML files", exists=True, file_okay=False)],
) -> None:
    """Validate every template under DIRECTORY and list id, version, status and hash."""
    for (tid, ver), t in sorted(load_registry(directory).items()):
        typer.echo(f"{tid}\tv{ver}\t{t.status}\t{hex0x(t.hash())}")


@app.command()
def preflight(
    template: Annotated[Path, typer.Argument(help="Template YAML file (any status)")],
    darkroom: DarkroomOpt = None,
    policy: PolicyOpt = "default",
    limit: Annotated[int, typer.Option(help="Refuse templates with more combinations than this")] = 256,
    text: Annotated[
        bool, typer.Option("--text/--no-text", help="Also run the text pre-flight on every combination")
    ] = True,
) -> None:
    """Check TEMPLATE against darkroom before approval: its workflows, then its prompt text.

    First, against darkroom's model list: every checkpoint exists and has a workflow for each
    LoRA count the template allows, and each workflow takes what the template sends (negative
    prompt, guidance, clip_skip). Then darkroom's text pre-flight on every variable combination.
    Exits 1 on any problem or refusal.
    """
    darkroom = _darkroom_url(darkroom, required=True)
    t = load_template(template)
    problems = DarkroomClient(darkroom, policy=policy).check_template(t)
    for problem in problems:
        typer.echo(f"PROBLEM\t{problem}")
    typer.echo(
        f"{len(problems)} problem(s) with darkroom's workflows for {len(t.allowed_models())} checkpoint(s)", err=True
    )
    if not text:
        raise typer.Exit(1 if problems else 0)
    combos = combinations(t)
    if len(combos) > limit:
        raise _fail(f"{len(combos)} combinations exceed --limit {limit}")
    client = DarkroomClient(darkroom, policy=policy)
    refused = 0
    for values in combos:
        verdict = client.preflight(fill_for_review(t, values))
        ok = verdict.get("outcome") == "ok"
        refused += not ok
        refusal = verdict.get("refusal") or {}
        detail = "" if ok else f"\t{refusal.get('rule') or refusal.get('reason') or verdict.get('outcome')}"
        typer.echo(f"{'ok' if ok else 'REFUSED'}\t{json.dumps(values, sort_keys=True)}{detail}")
    typer.echo(f"{len(combos) - refused}/{len(combos)} combinations pass pre-flight under {policy!r}", err=True)
    if refused or problems:
        raise typer.Exit(1)


class _PlaceholderRenderer:
    """Dry-run stand-in for darklight: the 'image' is the canonical render request."""

    def generate(self, req: RenderRequest) -> GenResult:
        return GenResult.ok(b"argus-mint dry-run placeholder\n" + canonical(req.model_dump(mode="json")))


def _parse_vars(pairs: list[str], flag: str = "--var", form: str = "key=value") -> dict[str, str]:
    values: dict[str, str] = {}
    for p in pairs:
        key, sep, value = p.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"expected {form}, got {p!r}", param_hint=flag)
        if key in values:
            raise typer.BadParameter(f"{key} given twice", param_hint=flag)
        values[key] = value
    return values


IpfsOpt = Annotated[
    str | None,
    typer.Option(envvar=declared.IPFS_API.name, help="Kubo RPC URL for pinning, e.g. http://127.0.0.1:5001"),
]
LoraOpt = Annotated[
    list[str], typer.Option(help="A LoRA from the template's lora_options, NAME or NAME@WEIGHT (repeat)")
]
ModelOpt = Annotated[str | None, typer.Option(help="Checkpoint: the template's default, or one of its `models`")]
BioOpt = Annotated[Path | None, typer.Option(help="Bio template YAML: a language model writes the card's bio")]
WriterOpt = Annotated[
    str | None,
    typer.Option(envvar=declared.WRITER_URL.name, help="Bio writer: an Ollama base URL (http://host:11434)"),
]
TextOpt = Annotated[
    list[str],
    typer.Option("--text", help="Display text for a frame slot, slot=text (repeat), e.g. class=Ranger"),
]


def _parse_loras(items: list[str]) -> tuple[LoraChoice, ...]:
    out = []
    for item in items:
        name, sep, weight = item.rpartition("@") if "@" in item else (item, "", "")
        try:
            out.append(LoraChoice(name=name, weight=float(weight) if sep else None))
        except ValueError as e:
            raise typer.BadParameter(f"expected NAME or NAME@WEIGHT, got {item!r}", param_hint="--lora") from e
    return tuple(out)


def _parse_texts(pairs: list[str], frame: Path | None) -> dict[str, str]:
    texts = _parse_vars(pairs, "--text", "slot=text")
    for key in RESERVED_SLOTS:
        if key in texts:
            raise typer.BadParameter(f"the {key} slot is filled by argus-mint", param_hint="--text")
    if texts and frame is None:
        raise typer.BadParameter("display text needs a --frame to draw it on", param_hint="--text")
    return texts


def _writer(writer_url: str | None, priority: str | None = None) -> ChatWriter:
    if not writer_url:
        raise _fail("--bio needs --writer (or $ARGUS_MINT_WRITER_URL)", 2)
    return ChatWriter(writer_url, api_key=declared.WRITER_KEY.get(), coordinator=gpu.coordinator(), priority=priority)


@app.command()
def frames(
    directory: Annotated[Path, typer.Argument(help="Directory of frame YAML files", exists=True, file_okay=False)],
) -> None:
    """Validate every frame under DIRECTORY and list id, version, status, size, text slots and hash."""
    files = sorted([*directory.rglob("*.yaml"), *directory.rglob("*.yml")])
    for f in files:
        lf = load_frame(f)
        w, h = lf.size
        slots = ",".join(lf.frame.texts) or "-"
        typer.echo(f"{lf.frame.id}\tv{lf.frame.version}\t{lf.frame.status}\t{w}x{h}\t{slots}\t{hex0x(lf.hash())}")


@app.command()
def sample(
    template: Annotated[Path, typer.Argument(help="Template YAML file (any status: drafts are what this is for)")],
    out: Annotated[Path, typer.Option(help="Directory for the sample images")],
    count: Annotated[int, typer.Option(min=1, max=64, help="How many combinations to render")] = 6,
    var: Annotated[list[str], typer.Option(help="Fix a variable to key=value (repeat); the rest vary")] = [],  # noqa: B006
    seed: Annotated[int, typer.Option(help="Picks the combinations, and the first render seed")] = 0,
    model: ModelOpt = None,
    lora: LoraOpt = [],  # noqa: B006
    frame: Annotated[Path | None, typer.Option(help="Frame YAML to preview (any status)")] = None,
    name: Annotated[str, typer.Option(help="Name drawn in the frame's name slot")] = "Sample",
    bio: BioOpt = None,
    writer: WriterOpt = None,
    text: TextOpt = [],  # noqa: B006
    darkroom: DarkroomOpt = None,
    policy: PolicyOpt = "default",
) -> None:
    """Render sample cards of TEMPLATE for its reviewer. Local files only: never pins, signs or mints.

    Picks COUNT combinations (deterministic for --seed) among those matching --var, renders
    each through darkroom with the usual safety check and retries, and writes the images to
    --out. With --frame it also writes framed previews; --bio adds a written bio (any status
    of template, frame or bio template may be previewed). Prints a JSON summary.
    """
    darkroom = _darkroom_url(darkroom, required=True)
    t = load_template(template)
    fixed = _parse_vars(var)
    extra = _parse_texts(text, frame)
    loras = _parse_loras(lora)
    lf = load_frame(frame) if frame else None
    bt = load_bio(bio) if bio else None
    bio_writer = _writer(writer, priority="batch") if bt else None
    unknown = fixed.keys() - t.variables.keys()
    if unknown:
        raise typer.BadParameter(f"unknown variables: {sorted(unknown)}", param_hint="--var")
    if model is not None and model not in t.allowed_models():
        raise typer.BadParameter(f"not one this template allows: {list(t.allowed_models())}", param_hint="--model")
    pool = [c for c in combinations(t) if all(c[k] == v for k, v in fixed.items())]
    if not pool:
        raise _fail("no combination matches the fixed --var values")
    picks = random.Random(seed).sample(pool, min(count, len(pool)))
    client = DarkroomClient(darkroom, policy=policy, priority="batch")
    out.mkdir(parents=True, exist_ok=True)
    results = []

    def keep_art(n: int, r: Rendered) -> None:  # it passed its checks: kept, whatever happens to the bio
        (out / f"{n:02d}-{r.seed}.png").write_bytes(r.image)

    for i, values in enumerate(picks, 1):
        s = sample_card(
            renderer=client, template=t, values=values, seed=(seed + i) % 2**32, frame=lf, bio=bt, writer=bio_writer,
            guard=client, name=name, texts=extra, model=model, loras=loras, on_render=partial(keep_art, i),
        )  # fmt: skip
        entry: dict[str, Any] = {"n": i, **s.item}
        if "bio_error" in entry:  # the framed preview is drawn without a bio
            entry["error"] = entry.pop("bio_error")
        if "error" in entry:
            typer.echo(f"{i}: {entry['error']}", err=True)
        if s.art is not None:
            entry["art"] = str(out / f"{i:02d}-{entry['seed']}.png")
        if s.framed is not None:
            framed = out / f"{i:02d}-{entry['seed']}-framed.png"
            framed.write_bytes(s.framed)
            entry["framed"] = str(framed)
        results.append(entry)
        if s.art is not None:
            typer.echo(f"{i}: {entry.get('framed', entry['art'])}", err=True)
    typer.echo(json.dumps({"template": f"{t.id} v{t.version}", "status": t.status, "samples": results}, indent=2))


@app.command()
def draft(
    template: Annotated[Path, typer.Option(help="Template YAML file (must be approved)")],
    out: Annotated[Path, typer.Option(help="Draft directory to create (art.png, card.png, draft.json)")],
    to: Annotated[str, typer.Option(help="Address the card will be minted to (the owner who reviews it)")],
    name: Annotated[str, typer.Option(help="Card name (free text: metadata and image only, never sent to a model)")],
    var: Annotated[list[str], typer.Option(help="Template variable key=value (repeat)")] = [],  # noqa: B006
    seed: Annotated[int, typer.Option(help="First render seed")] = 0,
    model: ModelOpt = None,
    lora: LoraOpt = [],  # noqa: B006
    library: Annotated[Path | None, typer.Option(help="Pre-rendered library directory (with --entry)")] = None,
    entry: Annotated[str | None, typer.Option(help="Library entry id: its art, variables and seed")] = None,
    asset_id: Annotated[str | None, typer.Option(help="0x 32-byte asset id")] = None,
    asset: Annotated[str | None, typer.Option(help="Asset key; asset id = keccak256(utf8 key)")] = None,
    description: Annotated[str, typer.Option(help="Metadata description (default: the bio, if one is written)")] = "",
    consumer: Annotated[
        str, typer.Option(envvar=declared.CONSUMER.name, help="Consumer name recorded in provenance")
    ] = "argus-mint",
    external_url: Annotated[str | None, typer.Option()] = None,
    frame: Annotated[Path | None, typer.Option(help="Frame YAML to composite on top (must be approved)")] = None,
    bio: BioOpt = None,
    writer: WriterOpt = None,
    text: TextOpt = [],  # noqa: B006
    image: Annotated[Path | None, typer.Option(help="Use this image instead of rendering")] = None,
    darkroom: DarkroomOpt = None,
    policy: PolicyOpt = "default",
    accept_review: Annotated[bool, typer.Option(help="Accept darkroom 'review' images (default: retry)")] = False,
    placeholder: Annotated[
        bool, typer.Option("--placeholder", help="Placeholder art (for dry runs; publish needs --dry-run)")
    ] = False,
) -> None:
    """Step 1 of 3: render a card, write its bio and frame it into a local draft for review.

    The art comes from darkroom (--darkroom), a file (--image) or a placeholder. With --bio, a
    language model at --writer writes the bio, screened by darkroom's text check (so --bio
    needs --darkroom too). --text fills the frame's other slots (class, stats...) with the
    consumer's display text. Nothing is pinned or signed: next the moderator and the owner
    each run `argus-mint review`, then `argus-mint publish`.
    """
    if (asset_id is None) == (asset is None):
        raise typer.BadParameter("give exactly one of --asset-id or --asset")
    try:
        aid = to_bytes32(asset_id) if asset_id is not None else keccak256(asset.encode())  # type: ignore[union-attr]
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--asset-id") from e
    if (library is None) != (entry is None):
        raise _fail("--library and --entry go together", 2)
    if sum(x for x in (image is not None, placeholder, library is not None)) > 1:
        raise _fail("give one of --image, --placeholder or --library", 2)
    darkroom = _darkroom_url(darkroom)
    if image is None and not placeholder and library is None and not darkroom:
        raise _fail("give --darkroom (render), --library/--entry, --image or --placeholder", 2)
    lib_entry, lib_image = None, None
    if library is not None and entry is not None:
        lib = Library(library)
        lib_entry, lib_image = lib.entry(entry), lib.image(entry)
        # The entry brings its variables and checkpoint: refuse others rather than ignore them.
        if var and _parse_vars(var) != lib_entry.variables:
            raise _fail(f"library entry {lib_entry.id} shows {lib_entry.variables}; leave --var out or match it", 2)
        if model not in (None, lib_entry.model):
            raise _fail(f"library entry {lib_entry.id} was rendered with {lib_entry.model}, not {model}", 2)
        if lora:
            raise _fail(f"library entry {lib_entry.id} was rendered without chosen LoRAs; leave --lora out", 2)
    if bio and not darkroom:
        raise _fail("--bio needs --darkroom: darkroom's text check screens every bio", 2)
    extra = _parse_texts(text, frame)
    if (out / DRAFT_FILE).exists():
        raise _fail(f"{out} already holds a draft; use a new directory")
    bio_writer = _writer(writer) if bio else None
    client = DarkroomClient(darkroom, policy=policy, accept_review=accept_review) if darkroom else None
    try:
        made = create_draft(
            template=load_template(template),
            values=lib_entry.variables if lib_entry else _parse_vars(var),
            seed=lib_entry.seed if lib_entry else seed,
            asset_id=aid,
            to=to,
            name=name,
            renderer=None if (image is not None or lib_entry) else (_PlaceholderRenderer() if placeholder else client),
            renderer_name="placeholder" if placeholder else "darkroom",
            image=lib_image if lib_entry else (image.read_bytes() if image is not None else None),
            image_ref=str(image) if image is not None else "",
            description=description,
            external_url=external_url,
            consumer=consumer,
            frame=load_frame(frame) if frame else None,
            bio=load_bio(bio) if bio else None,
            writer=bio_writer,
            guard=client,
            texts=extra,
            model=lib_entry.model if lib_entry else model,
            library=lib_entry,
            loras=_parse_loras(lora),
        )
    except BioFailed as e:
        for a in e.attempts:
            typer.echo(f"  bio attempt {a.outcome} {a.detail}: {a.text}", err=True)
        raise _fail(str(e)) from e
    except RenderError as e:
        for a in e.attempts:
            typer.echo(f"  attempt seed={a.seed} {a.outcome} {a.ref} {a.detail}", err=True)
        raise _fail(str(e)) from e
    d = made.draft
    save_draft(out, d, made.art, made.image)
    typer.echo(
        json.dumps(
            {
                "draft": str(out),
                "image": str(out / (CARD_FILE if d.frame else ART_FILE)),
                "image_sha256": d.image_sha256,
                "prompt": d.request.prompt,
                "seed": d.request.seed,
                "attempts": list(d.attempts),
                "bio": d.bio.text if d.bio else None,
                "status": d.status,
                "awaiting": d.awaiting(),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


@app.command("review")
def review_cmd(
    draft_dir: Annotated[Path, typer.Argument(help="Draft directory (from `argus-mint draft`)")],
    role: Annotated[str, typer.Option("--as", help="Who is reviewing: moderator | owner")],
    by: Annotated[str, typer.Option(help="Reviewer's name or id, recorded in the draft")],
    approve: Annotated[bool, typer.Option("--approve/--reject", help="The decision")] = ...,  # type: ignore[assignment]
    note: Annotated[str, typer.Option(help="Reason, especially for a rejection")] = "",
) -> None:
    """Step 2 of 3: approve or reject a draft's card image (look at it first).

    The moderator and the owner each review once. Both must approve before `publish`; a
    rejection closes that image. The decision is bound to the image's sha256.
    """
    if role not in REVIEWERS:
        raise typer.BadParameter(f"must be one of {', '.join(REVIEWERS)}", param_hint="--as")
    with draft_lock(draft_dir):  # a server may be reviewing the same draft
        d, _art, image = load_draft(draft_dir)
        if sha256_hex(image) != d.image_sha256:
            raise _fail("the card image on disk differs from the one rendered for this draft")
        d = review(d, role=role, approve=approve, by=by, note=note)  # type: ignore[arg-type]
        save_draft(draft_dir, d)
    typer.echo(json.dumps({"draft": str(draft_dir), "status": d.status, "awaiting": d.awaiting()}, indent=2))


def _check_can_resign(record: Path, chain_id: int, card: str) -> None:
    """Refuse to publish again, except to replace an expired voucher with one for the same contract.

    A contract mints an asset once, so that can't make a second card. An expired voucher may have been minted,
    though, so one for another contract could.
    """
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        domain, deadline = data["typed_data"]["domain"], int(data["voucher"]["deadline"])
        target = (int(domain["chainId"]), str(domain["verifyingContract"]))
    except (ValueError, KeyError, TypeError) as e:
        raise _fail(f"this draft is already published, but {record} can't be read: {e!r}") from e
    if (target[0], target[1].lower()) != (chain_id, card.lower()):
        raise _fail(
            f"this draft is already published, for contract {target[1]} on chain {target[0]}: {record}. "
            "If that was a mistake and its voucher was never minted, delete the file and publish again"
        )
    if deadline >= time.time():
        raise _fail(f"this draft is already published: its voucher is in {record}, valid until {deadline}")


@app.command()
def publish(
    draft_dir: Annotated[Path, typer.Argument(help="Approved draft directory")],
    card: Annotated[
        str, typer.Option(envvar=declared.CARD.name, help="Card contract address (EIP-712 verifyingContract)")
    ],
    network: Annotated[str, typer.Option(help="base | base-sepolia | anvil (sets the chain id)")] = "base-sepolia",
    chain_id: Annotated[int | None, typer.Option(help="Chain id override (default: from --network)")] = None,
    price: Annotated[int, typer.Option(help="Mint price in wei")] = 0,
    ttl: Annotated[
        int, typer.Option(min=1, envvar=declared.VOUCHER_TTL.name, help="Voucher lifetime in seconds")
    ] = 3600,
    deadline: Annotated[int | None, typer.Option(help="Voucher deadline (unix seconds); overrides --ttl")] = None,
    ipfs_api: IpfsOpt = None,
    account: AccountOpt = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Pin locally (no IPFS) and sign with a throwaway key, never the real one")
    ] = False,
) -> None:
    """Step 3 of 3: pin an approved draft, build its metadata and sign the mint voucher; print JSON.

    Refuses a draft the moderator and the owner haven't both approved, or whose files changed
    since. A live run pins via --ipfs-api and signs with --account (a Foundry keystore) or
    $ARGUS_MINT_SIGNER_KEY, once per draft: the result is kept in the draft's publish.json, as
    the server keeps it. Once that voucher expires, a new one can be signed for the same contract.
    A dry run signs with a throwaway key, so its voucher can't mint.
    Send a live result on-chain with `argus-mint submit`.
    """
    try:
        resolved_chain_id = chain_id if chain_id is not None else networks.get(network).chain_id
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--network") from e
    d, art, image = load_draft(draft_dir)
    check_publishable(d, art, image)
    record = draft_dir / PUBLISHED_FILE
    if not dry_run and record.exists():
        _check_can_resign(record, resolved_chain_id, card)
    # A dry run never touches the real key: its local pins and maybe placeholder art must not
    # come out as a voucher the Card contract would accept.
    key = None if dry_run else load_signer(account)
    if not dry_run:
        if d.renderer == "placeholder":
            raise _fail("this draft has placeholder art; only a dry run can publish it", 2)
        missing = [f for f, have in (("--ipfs-api", ipfs_api), (f"--account or ${KEY_ENV}", key)) if not have]
        if missing:
            raise _fail(f"a live publish needs {', '.join(missing)} (or use --dry-run)", 2)
    signer = key or Account.create()
    pinner: Pinner = KuboPinner(ipfs_api) if (ipfs_api and not dry_run) else LocalPinner()
    result = publish_draft(
        d, art, image, pinner=pinner, signer=signer, chain_id=resolved_chain_id, card=card,
        price=price, deadline=deadline, ttl=ttl,
    )  # fmt: skip
    if not dry_run:
        with draft_lock(draft_dir):  # pinned without it, so look again: a server may share this directory
            if load_draft(draft_dir) != (d, art, image):
                raise _fail("the draft changed while it was being published")
            if record.exists():
                _check_can_resign(record, resolved_chain_id, card)
            write_atomic(record, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    out = {"dry_run": dry_run, "draft": str(draft_dir), "signer_is_ephemeral": key is None, **result}
    typer.echo(json.dumps(out, indent=2, ensure_ascii=False))


# --- on-chain: submit a voucher, freeze metadata, anchor a Merkle root ---------------------
# Each needs the `chain` extra and a sending account (--account or $ARGUS_MINT_SIGNER_KEY).


def _chain(network: str, rpc_url: str | None) -> tuple[Any, networks.Network, Any]:
    try:
        from argus_mint import chain
    except ImportError as e:
        raise _fail(str(e)) from e
    try:
        net = networks.get(network)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--network") from e
    try:
        w3 = chain.connect(net, [rpc_url] if rpc_url else None)
    except chain.NoRpcAvailable as e:
        raise _fail(str(e)) from e
    return chain, net, w3


def _sender(account: str | None) -> Any:
    sender = load_signer(account)
    if sender is None:
        raise _fail(f"needs a sending account: --account (Foundry keystore) or ${KEY_ENV}", 2)
    return sender


def _transact(chain: Any, w3: Any, c: Any, fn: Any, sender: Any, value: int = 0) -> Any:
    from web3.exceptions import ContractLogicError, Web3Exception

    try:
        return chain.send(w3, fn, sender, value=value)
    except ContractLogicError as e:
        raise _fail(f"the contract refused: {chain.explain_revert(c, e)}") from e
    except chain.TxPending as e:
        raise _fail(f"{e}. It may still land: look it up before sending it again") from e
    except (chain.TxFailed, Web3Exception, ValueError) as e:  # e.g. insufficient funds for gas
        raise _fail(f"transaction failed: {e}") from e


def _tx(net: networks.Network, receipt: Any, sender: Any) -> dict[str, Any]:
    tx_hash = hex0x(bytes(receipt["transactionHash"]))
    return {
        "network": net.name,
        "from": sender.address,
        "tx": tx_hash,
        "block": receipt["blockNumber"],
        "gas_used": receipt["gasUsed"],
        "explorer": net.tx_url(tx_hash),
    }


def _read_input(path: Path) -> str:
    return sys.stdin.read() if str(path) == "-" else path.read_text()


@app.command()
def submit(
    mint_json: Annotated[Path, typer.Argument(help="JSON printed by `argus-mint publish` ('-' for stdin)")],
    card: Annotated[
        str,
        typer.Option(envvar=declared.CARD.name, help="The Card contract you mean to mint on; the voucher must name it"),
    ],
    network: NetworkOpt = "base-sepolia",
    rpc_url: RpcOpt = None,
    account: AccountOpt = None,
) -> None:
    """Send a signed mint voucher to its Card contract; print the new token id.

    Any account may submit a voucher (normally the player's wallet); it pays the gas and the
    voucher's price. The card goes to the voucher's `to` address, not the sender. The voucher
    names its contract, and the checks run against it, so it must be the --card you trust.
    """
    try:
        data = json.loads(_read_input(mint_json))
        voucher = MintVoucher.model_validate(data["voucher"])
        dom = data["typed_data"]["domain"]
        domain = Domain(chain_id=dom["chainId"], verifying_contract=dom["verifyingContract"])
        sig = bytes.fromhex(data["signature"].removeprefix("0x"))
        signer = recover(voucher, domain, sig)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadSignature, EthValidationError) as e:
        raise _fail(f"not a `publish` output: {e}") from e
    if data.get("dry_run"):
        raise _fail("this voucher is from a dry run (local pins, maybe placeholder art); publish it live first")
    if domain.verifying_contract.lower() != card.lower():
        raise _fail(f"the voucher is for contract {domain.verifying_contract}, not the Card {card}", 2)
    chain, net, w3 = _chain(network, rpc_url)
    if domain.chain_id != net.chain_id:
        raise _fail(f"the voucher is for chain {domain.chain_id}, but {net.name} is chain {net.chain_id}")
    card = chain.contract(w3, "Card", domain.verifying_contract)

    # Check what the contract would refuse first, so the error says why (and costs no gas).
    if not card.functions.hasRole(card.functions.SIGNER_ROLE().call(), signer).call():
        raise _fail(f"the voucher's signer {signer} does not hold SIGNER_ROLE on {card.address}")
    if existing := card.functions.tokenOfAsset(voucher.asset_id).call():
        raise _fail(f"asset {hex0x(voucher.asset_id)} is already minted as token {existing}")
    if voucher.deadline < w3.eth.get_block("latest")["timestamp"]:
        raise _fail(f"the voucher expired at {voucher.deadline}; sign a new one")

    sender = _sender(account)
    v = voucher
    fn = card.functions.mint((v.to, v.asset_id, v.content_hash, v.price, v.deadline), sig)
    receipt = _transact(chain, w3, card, fn, sender, value=v.price)

    from web3.logs import DISCARD

    minted = card.events.Minted().process_receipt(receipt, errors=DISCARD)
    token_id = minted[0]["args"]["tokenId"] if minted else None
    out = {
        **_tx(net, receipt, sender),
        "card": card.address,
        "token_id": token_id,
        "to": v.to,
        "asset_id": hex0x(v.asset_id),
        "metadata_uri": f"ipfs://{data['metadata_cid']}" if data.get("metadata_cid") else None,
        "token_url": f"{net.explorer}/nft/{card.address}/{token_id}" if net.explorer and token_id else None,
    }
    typer.echo(json.dumps(out, indent=2))


@app.command()
def freeze(
    card: Annotated[str, typer.Option(help="Card contract address")],
    token_id: Annotated[int, typer.Option(help="Token to freeze")],
    uri: Annotated[str, typer.Option(help="Final metadata: ipfs://<cid> or a bare CID")],
    network: NetworkOpt = "base-sepolia",
    rpc_url: RpcOpt = None,
    account: AccountOpt = None,
) -> None:
    """Fix a card's metadata at an IPFS URI for good (METADATA_ROLE; once per token).

    After this, tokenURI returns URI, wallets and explorers can show the card, and the
    metadata can no longer be refreshed.
    """
    try:
        uri = ipfs_uri(uri.strip().removeprefix("ipfs://"))  # a freeze is for good: refuse anything but a CID
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--uri") from e
    chain, net, w3 = _chain(network, rpc_url)
    c = chain.contract(w3, "Card", card)
    if c.functions.isFrozen(token_id).call():
        raise _fail(f"token {token_id} is already frozen at {c.functions.tokenURI(token_id).call()}")
    sender = _sender(account)
    receipt = _transact(chain, w3, c, c.functions.freeze(token_id, uri), sender)
    out = {**_tx(net, receipt, sender), "card": c.address, "token_id": token_id, "token_uri": uri}
    typer.echo(json.dumps(out, indent=2))


@app.command()
def anchor(
    leaves: Annotated[Path, typer.Argument(help="File of 32-byte 0x leaf values, one per line ('-' for stdin)")],
    ledger: Annotated[str, typer.Option(help="Ledger contract address")],
    epoch: Annotated[int, typer.Option(help="Epoch to anchor (once per epoch)", min=0, max=2**64 - 1)],
    tree_out: Annotated[
        Path | None, typer.Option("--tree", help="Write the tree (standard-v1 dump, for proofs) here")
    ] = None,
    network: NetworkOpt = "base-sepolia",
    rpc_url: RpcOpt = None,
    account: AccountOpt = None,
) -> None:
    """Build a Merkle tree over LEAVES and anchor its root in the Ledger (COMMITTER_ROLE).

    Leaves are the consumer's 32-byte record hashes; blank lines and # comments are skipped.
    Pass --tree and keep the dump: proofs for individual records come from it. Without it, only the
    same LEAVES rebuild the tree, so keep that file.
    """
    try:
        values = [
            ln.strip() for ln in _read_input(leaves).splitlines() if ln.strip() and not ln.lstrip().startswith("#")
        ]
        tree = merkle.build(values)
    except (OSError, ValueError) as e:
        raise _fail(f"bad leaves: {e}") from e
    typer.echo(json.dumps(_anchor_tree(tree, ledger, epoch, tree_out, network, rpc_url, account), indent=2))


def _holds(path: Path, tree: Any) -> bool:
    """Whether ``path`` is ``tree``'s dump; a damaged file isn't."""
    try:
        return json.loads(path.read_text()) == tree.dump()
    except ValueError:
        return False


def _check_epoch_free(c: Any, epoch: int) -> None:
    root, count, at = c.functions.root(epoch).call()
    if at:
        raise _fail(f"epoch {epoch} is already anchored (root {hex0x(bytes(root))}, {count} leaves)")


def _anchor_tree(
    tree: merkle.Tree, ledger: str, epoch: int, tree_out: Path | None, network: str, rpc_url: str | None,
    account: str | None, *, tree_taken: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Anchor ``tree``'s root for ``epoch`` (checked first), writing the tree dump before sending.

    ``tree_taken``, when set, refuses the anchor with that message once the chain's check has
    passed: ``tree_out`` must not be written over.
    """
    chain, net, w3 = _chain(network, rpc_url)
    c = chain.contract(w3, "Ledger", ledger)
    _check_epoch_free(c, epoch)
    if tree_taken:
        raise _fail(tree_taken)
    sender = _sender(account)  # before the dump: a bad account leaves no tree behind to block a retry
    # Written before sending, so a landed anchor always has its tree.
    if tree_out is not None and (not tree_out.exists() or not _holds(tree_out, tree)):
        tree_out.parent.mkdir(parents=True, exist_ok=True)
        staged = tree_out.with_name(f".{tree_out.name}.{os.getpid()}.tmp")
        try:  # staged and no-clobber linked, so a failed write or racer never overwrites tree_out
            staged.write_text(json.dumps(tree.dump(), indent=2) + "\n")
            _check_epoch_free(c, epoch)
            try:
                os.link(staged, tree_out)
            except FileExistsError as e:
                _check_epoch_free(c, epoch)
                if not _holds(tree_out, tree):
                    raise _fail(f"{tree_out} already exists; pass --tree with another path") from e
        finally:
            staged.unlink(missing_ok=True)
    _check_epoch_free(c, epoch)
    receipt = _transact(chain, w3, c, c.functions.anchor(epoch, tree.root, len(tree)), sender)
    return {
        **_tx(net, receipt, sender),
        "chain_id": net.chain_id,
        "ledger": c.address,
        "epoch": epoch,
        "root": hex0x(tree.root),
        "count": len(tree),
        "tree": str(tree_out) if tree_out else None,
    }


# --- service: the card workflow over HTTP, and its wire schema ------------------------------
# Needs the `server` extra. Configuration is ARGUS_MINT_* (see argus_mint.declared).

_REPO_WIRE_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schema" / "mint-wire.schema.json"
WIRE_SCHEMA_PATH = (
    _REPO_WIRE_SCHEMA_PATH if _REPO_WIRE_SCHEMA_PATH.is_file() else Path("schema") / "mint-wire.schema.json"
)


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address (default: localhost only)")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port")] = 8108,
    cors: Annotated[
        str | None, typer.Option(help="Comma-separated browser origins allowed to call it (overrides the env)")
    ] = None,
) -> None:
    """Serve drafts, reviews and publishing over HTTP for argus-studio and argus-assay.

    Configured by ARGUS_MINT_* variables (README: Configuration): DRAFTS_DIR, SAMPLES_DIR,
    LIBRARY_DIR, TEMPLATES_DIR, FRAMES_DIR, BIOS_DIR, DARKROOM_URL, POLICY, WRITER_URL,
    WRITER_KEY, IPFS_API, ACCOUNT (+ KEYSTORE_PASSWORD_FILE, KEYSTORE_DIR) or SIGNER_KEY,
    NETWORK, CARD, CONSUMER, VOUCHER_TTL, MODERATOR_TOKEN, POSTER_TOKEN, SIWE_DOMAIN, SIWE_URI,
    CORS_ORIGINS, TRUSTED_HOSTS, WRITE_HOSTS, READ_ONLY, AUTO_MODERATE, BLOCKLIST, PROJECTS_DIR, SPOILERS,
    CONSENT_DIR, BACKGROUNDS_DIR, TRAINING_DIR, TRAINING_EXPORTS_DIR, LORAS_DIR,
    LENS_TOKEN (else LENS_API_TOKEN, else the suite-wide ARGUS_LENS_API_TOKEN), PROOF_API_TOKEN (else the
    suite-wide ARGUS_PROOF_API_TOKEN).
    The URLs of other Argus services (DARKROOM, CURATOR, LENS, FORGE, PROOF) fall back to the suite-wide
    ARGUS_<PEER>_URL, from the environment or the suite file; curator and forge are sent ARGUS_CURATOR_API_TOKEN
    and ARGUS_FORGE_API_TOKEN when set. No token goes over plain http to a host that is neither loopback nor in
    ARGUS_PLAIN_HTTP_KEY_HOSTS.
    """
    try:
        import uvicorn

        from argus_mint.server import Settings, create_app
    except ImportError as e:
        raise _fail(f'the server needs the server extra: pip install "argus-mint[server]" ({e})') from e
    settings = Settings.from_env()
    if cors is not None:
        from dataclasses import replace

        settings = replace(settings, cors_origins=tuple(o.strip() for o in cors.split(",") if o.strip()))
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")


@app.command()
def schema(
    check: Annotated[bool, typer.Option("--check", help="Fail if the committed schema is out of date")] = False,
    path: Annotated[Path | None, typer.Option(help="Schema file (default: schema/mint-wire.schema.json)")] = None,
) -> None:
    """Write (or --check) the HTTP wire schema that argus-studio and argus-assay pin."""
    try:
        from argus_cortex.wire import render_schema

        from argus_mint.wire import WIRE_MODELS, WIRE_VERSION
    except ImportError as e:
        raise _fail(f'the schema needs the server extra: pip install "argus-mint[server]" ({e})') from e
    target = WIRE_SCHEMA_PATH if path is None else path
    text = render_schema(WIRE_MODELS, title=f"argus-mint wire {WIRE_VERSION}")
    if check:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current != text:
            raise _fail(f"{target} is out of date: run `argus-mint schema`")
        typer.echo(f"{target} is up to date", err=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    typer.echo(str(target), err=True)


# --- teasers: anchoring what was posted, exporting the record --------------------------------

teasers_app = typer.Typer(help="Teaser projects: importing poses, anchoring posted teasers.", no_args_is_help=True)
app.add_typer(teasers_app, name="teasers")

DraftsOpt = Annotated[
    Path, typer.Option(envvar=declared.DRAFTS_DIR.name, help="The server's drafts directory")
]  # fmt: skip
AnchorsOpt = Annotated[
    Path, typer.Option(envvar=declared.ANCHORS_DIR.name, help="Where each project's anchors and trees are kept")
]


@teasers_app.command("pose")
def teasers_pose(
    source: Annotated[
        Path, typer.Argument(help="An argus-puppet pose library, or a pose result (.pose.json sidecar)", exists=True)
    ],
    project_dir: Annotated[Path, typer.Argument(help="The project's directory (holding project.yaml)", exists=True)],
    pose_id: Annotated[str, typer.Option("--id", help="The new pose's id (lower-case letters, digits, hyphens)")],
    description: Annotated[str, typer.Option(help="What the pose is, for the people who review it")],
    entry: Annotated[str | None, typer.Option(help="With a library: the id of the pose to take")] = None,
    version: Annotated[int, typer.Option(help="The pose file's version", min=1)] = 1,
    strength: Annotated[float, typer.Option(help="How hard the ControlNet holds the pose", min=0.01, max=2.0)] = 0.8,
) -> None:
    """Write a draft pose file from argus-puppet's keypoints: <project>/poses/<id>-v<version>.json.

    It takes one person's 133 keypoints from SOURCE (a library entry, or a pose result's primary
    person), with their frame and where they came from. The file is a draft: review it like any
    other project file before a teaser may name it. Nothing is read but SOURCE; no image is.
    """
    from argus_mint.projects import Pose, ProjectError, load_project, pose_from_puppet

    try:
        project = load_project(project_dir / "project.yaml")
        fields = pose_from_puppet(json.loads(source.read_text(encoding="utf-8")), entry)
        pose = Pose.model_validate(
            {"id": pose_id, "version": version, "status": "draft", "project": project.id,
             "description": description, "strength": strength, **fields}
        )  # fmt: skip
    except (OSError, ValueError, ProjectError) as e:  # ValidationError and JSONDecodeError are ValueErrors
        raise _fail(f"no pose was written: {e}") from e
    try:
        out = safe_join(project_dir, f"poses/{pose.id}-v{pose.version}.json")
    except PathRefused as e:
        raise _fail(f"no pose was written: {e}") from e
    if out.exists():
        raise _fail(f"{out} exists: a pose file never changes once written; give it a new --version")
    out.parent.mkdir(exist_ok=True)
    doc = pose.model_dump(mode="json", exclude={"guard", "approved_by", "approved_at"})
    write_atomic(out, json.dumps(doc, indent=1) + "\n", mode=0o644)  # a reviewed file: others read it
    typer.echo(json.dumps({"file": str(out), "id": pose.id, "version": pose.version, "hash": "0x" + pose.hash().hex(),
                           "keypoints_sha256": pose.keypoints_sha256()}, indent=2))  # fmt: skip


@teasers_app.command("anchor")
def teasers_anchor(
    project: Annotated[str, typer.Argument(help="Project id")],
    ledger: Annotated[str, typer.Option(help="Ledger contract address")],
    epoch: Annotated[int, typer.Option(help="Epoch to anchor (once per epoch)", min=0, max=2**64 - 1)],
    tree_out: Annotated[
        Path | None,
        typer.Option("--tree", help="Write the tree here (default: <anchors>/<project>/epoch-<N>-tree.json)"),
    ] = None,
    drafts: DraftsOpt = Path("drafts"),
    anchors: AnchorsOpt = Path("anchors"),
    network: NetworkOpt = "base-sepolia",
    rpc_url: RpcOpt = None,
    account: AccountOpt = None,
) -> None:
    """Anchor the image sha256s of PROJECT's posted teasers that no earlier anchor holds (COMMITTER_ROLE).

    Each leaf's value is the 32-byte sha256 of a posted teaser's PNG (the reviewed image, byte
    for byte), hashed as any `anchor` leaf is. The tree is written before the transaction is
    sent; the anchor (epoch, root, leaves, tx, tree path) is then recorded in
    <anchors>/<project>/anchors.json.
    """
    from argus_mint.cards import DraftStore
    from argus_mint.posting import AnchorError, AnchorRecord, AnchorStore, anchor_leaves, leaf_value, teaser_drafts

    store = AnchorStore(anchors)
    done = store.load(project)
    leaves = anchor_leaves(teaser_drafts(DraftStore(drafts), project), done)
    if not leaves:
        raise _fail(f"project {project} has no posted teaser that isn't anchored already")
    tree = merkle.build([leaf_value(x) for x in leaves])
    tree_out = (tree_out or store.default_tree(project, epoch)).resolve()
    held = next((a for a in done if Path(a.tree).resolve() == tree_out), None)
    # The tree is written before the transaction, so reusing a recorded anchor's path (its epoch's
    # default, on another ledger or network) would replace the only proof of a root already landed.
    taken = held and (
        f"{tree_out} holds the tree of epoch {held.epoch}'s anchor ({held.ledger} on {held.network}, "
        f"tx {held.tx}); pass --tree to write this one elsewhere"
    )
    # An earlier run's anchor may have been sent and land without a record here: keep its tree too.
    if not taken and tree_out.exists() and not _holds(tree_out, tree):
        taken = (
            f"{tree_out} holds a different tree, from a run that recorded no anchor. If its transaction landed, or "
            "still may, keep the file and pass --tree with another path; else delete it"
        )
    out = _anchor_tree(tree, ledger, epoch, tree_out, network, rpc_url, account, tree_taken=taken)
    from datetime import UTC, datetime

    record = AnchorRecord(
        epoch=epoch, root=out["root"], count=out["count"], leaves=tuple(leaves), tree=str(tree_out),
        network=out["network"], chain_id=out["chain_id"], ledger=out["ledger"], tx=out["tx"], block=out["block"],
        sender=out["from"], anchored_at=datetime.now(UTC),
    )  # fmt: skip
    try:
        store.add(project, record)
    except (AnchorError, OSError) as e:  # the root landed: say so, and what to keep
        raise _fail(f"anchored ({out['tx']}) but the record couldn't be written: {e}; the tree is {tree_out}") from e
    typer.echo(json.dumps(out | {"project": project, "leaves": [x.model_dump() for x in leaves]}, indent=2))


@app.command("export")
def export_cmd(
    project: Annotated[str, typer.Argument(help="Project id")],
    out: Annotated[Path, typer.Option(help="Directory for T<n>.png and T<n>.json")],
    drafts: DraftsOpt = Path("drafts"),
    anchors: AnchorsOpt = Path("anchors"),
    backgrounds: Annotated[
        Path | None, typer.Option(envvar=declared.BACKGROUNDS_DIR.name, help="Backgrounds directory (adds their seeds)")
    ] = None,
) -> None:
    """Write each approved teaser of PROJECT as T<n>.png (the reviewed bytes) and T<n>.json (its record).

    The record: the draft, each linked file by id, version and hash, the background, the frame and
    texts, the render (seeds, checkpoint, LoRAs, the inpainting input), the reviews, the posts and
    the anchors holding the image (with its Merkle proof). For a number with several approved
    drafts, the newest posted one is written, else the newest.
    """
    from argus_mint.backgrounds import BackgroundStore
    from argus_mint.cards import DraftStore
    from argus_mint.posting import AnchorStore, export_teasers, teaser_drafts

    summary = export_teasers(
        teaser_drafts(DraftStore(drafts), project), AnchorStore(anchors).load(project), out,
        BackgroundStore(backgrounds) if backgrounds else None,
    )  # fmt: skip
    typer.echo(json.dumps({"project": project, "out": str(out), "teasers": summary}, indent=2))


# --- the pre-rendered library: cards without a GPU ------------------------------------------

library_app = typer.Typer(help="Pre-rendered portraits, for a demo without a GPU.", no_args_is_help=True)
app.add_typer(library_app, name="library")


@library_app.command("build")
def library_build(
    template: Annotated[Path, typer.Argument(help="Template YAML (any status)")],
    out: Annotated[Path, typer.Option(help="Library directory (resumes if it exists)")] = Path("library"),
    count: Annotated[int, typer.Option(min=1, max=512, help="Variable combinations per checkpoint")] = 48,
    seed: Annotated[int, typer.Option(help="Picks the combinations; group n renders with seed*1000+n")] = 0,
    model: Annotated[list[str], typer.Option(help="Checkpoint (repeat); default: all the template allows")] = [],  # noqa: B006
    darkroom: DarkroomOpt = None,
    policy: PolicyOpt = "default",
) -> None:
    """Render COUNT combinations of TEMPLATE on each checkpoint, same variables and seeds on each.

    Model by model, so each checkpoint loads once; interrupted builds resume. Every image goes
    through darkroom's safety check, with the usual retries.
    """
    darkroom = _darkroom_url(darkroom, required=True)
    t = load_template(template)
    try:
        lib = build_library(
            DarkroomClient(darkroom, policy=policy, priority="batch"), t, out, models=model or None, count=count, seed=seed,
            progress=lambda m: typer.echo(m, err=True),
        )  # fmt: skip
    except DarkroomError as e:
        raise _fail(f"{e} (the library so far is kept; run again to resume)") from e
    typer.echo(json.dumps(describe_library(lib), indent=2))


@library_app.command("list")
def library_list(directory: Annotated[Path, typer.Argument(help="Library directory")] = Path("library")) -> None:
    """Summarise a library: template, checkpoints, entries."""
    typer.echo(json.dumps(describe_library(Library(directory)), indent=2))

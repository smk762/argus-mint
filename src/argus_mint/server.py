"""``argus-mint serve``: the card workflow over HTTP, for argus-studio and argus-assay.

Routes: docs/api.md.

Who may do what: the moderator token (``ARGUS_MINT_MODERATOR_TOKEN``) creates drafts, reviews
as the moderator and publishes. The owner reviews by signing an EIP-4361 message with the
wallet the card is minted to; the message names the draft, the decision and the image's
sha256, and its nonce works once. Neither role can act as the other. The poster token
(``ARGUS_MINT_POSTER_TOKEN``, argus-herald's) lists teasers to post and records posts, and does nothing else.

Reads are open to the configured CORS origins, each named (``*`` is refused at startup).
Writes from any other browser origin are refused (cortex's ``WriteGuard``: CORS alone is not
a write boundary), and with ``ARGUS_MINT_READ_ONLY=1`` every write is refused. The server binds to localhost by default.

State a deployment should know: open owner challenges live in memory (single use, ten minutes),
so a restart voids them. Samples, teaser backgrounds and training steps each run one at a time on
their own background thread, and samples and backgrounds are never pinned; a job a restart left
queued or running reads as failed. Approving a catalogue file
rewrites its YAML (``catalogue``), so the served directories must be writable, and the approval
leaves a file change to commit.
"""

from __future__ import annotations

import asyncio
import http.client
import math
import os
import random
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import structlog
from argus_cortex.auth import check_bearer
from argus_cortex.fs import is_safe_name, write_atomic
from argus_cortex.hashing import sha256_hex
from argus_cortex.peers import peer_url
from argus_cortex.server import FALSY, TRUTHY, HostGuard, WriteGuard, constant_refuse, cross_site_refuse
from argus_cortex.service import install_health
from argus_cortex.settings import Setting
from argus_cortex.worker import SerialWorker
from eth_utils import to_checksum_address
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from starlette.convertors import PathConvertor, register_url_convertor

import argus_mint
from argus_mint import declared, gpu, networks, siwe
from argus_mint._codec import UINT64_MAX, UINT256_MAX, canonical, hex0x, keccak256, to_bytes32
from argus_mint.bios import BioError, BioFailed, BioTemplate, ChatWriter, load_bio
from argus_mint.cards import (
    REVIEWERS,
    CardDraft,
    DraftError,
    DraftNotFound,
    DraftStore,
    IdentityCheck,
    review,
)
from argus_mint.catalogue import CatalogueError, record_decision
from argus_mint.darkroom import DarkroomClient, DarkroomError
from argus_mint.frames import FrameError, LoadedFrame, compose, layout, load_frame, project_frame_files
from argus_mint.keys import KeyLoadError, keystore_path, load_signer
from argus_mint.library import Library, LibraryError
from argus_mint.moderation import WordFilter, auto_review
from argus_mint.pin import KuboPinner, PinError
from argus_mint.render import RenderError
from argus_mint.server_posts import add_post_routes
from argus_mint.server_projects import add_project_routes
from argus_mint.server_teasers import add_teaser_routes
from argus_mint.server_training import TrainingClients, add_training_routes
from argus_mint.spoilers import load_spoilers
from argus_mint.templates import Template, TemplateError, combinations, load_template
from argus_mint.training_clients import CuratorClient, ForgeClient, LensClient, ProofClient
from argus_mint.wire import (
    WIRE_VERSION,
    BioInfo,
    Capabilities,
    CatalogueDecision,
    CatalogueEntry,
    Challenge,
    ChallengeRequest,
    CreateDraft,
    DraftDetail,
    DraftList,
    DraftSummary,
    EditTextRequest,
    FrameInfo,
    FrameLayout,
    FramePreviewRequest,
    LayoutRequest,
    LibraryItem,
    LibraryListing,
    PublishRequest,
    PublishResult,
    Ref,
    ReviewRequest,
    SampleItem,
    SampleJob,
    SampleJobList,
    SampleRequest,
    TeaserOf,
    TemplateCheck,
    TemplateInfo,
    TextEdit,
)
from argus_mint.workflow import card_texts, check_bio, check_texts, create_draft, edit_text, publish, sample_card

__all__ = ["Settings", "create_app"]

log = structlog.get_logger(__name__)


class _FrameIdConvertor(PathConvertor):
    """A frame id in a route: one segment, or a project's frame's two (``<project>/<name>``),
    sent as is or with the slash encoded (``%2F``): the server routes on the decoded path."""

    regex = "[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*)?"


register_url_convertor("frame_id", _FrameIdConvertor())

LOCAL_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3108", "http://127.0.0.1:3108")
READ_ONLY_REFUSAL = "argus-mint is read-only: drafts, reviews and publishing are disabled"
CHALLENGE_TTL = timedelta(minutes=10)
PROBE_TIMEOUT = 2.0


@dataclass(frozen=True)
class Settings:
    """Server configuration, normally from the ``ARGUS_MINT_*`` settings (``declared.py``)."""

    drafts_dir: Path = Path("drafts")
    library_dir: Path = Path("library")  # pre-rendered portraits (argus-mint library build)
    samples_dir: Path = Path("samples")
    templates_dir: Path = Path("templates")
    frames_dir: Path = Path("frames")
    bios_dir: Path = Path("bios")
    darkroom_url: str = ""
    policy: str = "default"
    writer_url: str = ""
    writer_key: str = field(default="", repr=False)
    ipfs_api: str = ""
    account: str = ""  # Foundry keystore; its password from ARGUS_MINT_KEYSTORE_PASSWORD_FILE (no prompt)
    network: str = "base-sepolia"
    card: str = ""
    consumer: str = "argus-mint"
    voucher_ttl: int = 3600
    moderator_token: str = field(default="", repr=False)
    poster_token: str = field(default="", repr=False)  # records posts (POST /drafts/{id}/posted) and nothing else
    siwe_domain: str = ""  # the UI's host[:port], as the owner's wallet shows it
    siwe_uri: str = ""  # default https://<siwe_domain>
    cors_origins: tuple[str, ...] = LOCAL_ORIGINS
    trusted_hosts: tuple[str, ...] = ()  # names (no port) mint is reached by, besides an IP and localhost
    write_hosts: tuple[str, ...] = ()  # names (no port) whose served pages may write; separate from trusted_hosts
    read_only: bool = False
    auto_moderate: bool = False  # the platform's checks stand in for the moderator when they all pass
    blocklist: Path | None = None  # extra word-filter terms, one per line
    projects_dir: Path = Path("projects")  # teaser projects, one directory each
    spoilers: Path | None = None  # the private spoiler list (outside any repository; chmod 600)
    consent_dir: Path | None = None  # consent records by release sha256 (private: they name people; never served)
    backgrounds_dir: Path = Path("backgrounds")  # rendered scene backgrounds, one directory per scene version
    curator_url: str = ""  # argus-curator: selects an identity's training images
    lens_url: str = ""  # argus-lens: captions them
    forge_url: str = ""  # argus-forge: trains the LoRA (on the trusted GPU host only)
    proof_url: str = ""  # argus-proof: evaluates it against the held-out references
    training_dir: Path = Path("training")  # training records and candidates, one directory per identity version
    training_exports_dir: Path | None = None  # the exports volume curator, forge and proof share, as mint sees it
    loras_dir: Path | None = None  # the LoRA directory darkroom and proof load from, as mint sees it

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        """The settings from the environment and the suite file, or with ``env`` from that mapping alone."""

        def get(setting: Setting) -> str:
            # Set but empty (compose's ${VAR:-}) counts as unset: the default applies.
            return declared.read(setting, env)

        def flag(setting: Setting) -> bool:
            # As argus_cortex.server.env_flag: a typo stops startup rather than leaving read-only off.
            value = get(setting).lower()
            if value not in TRUTHY | FALSY:
                raise ValueError(f"{setting.name} is {value!r}: use 1 or 0 (true/false, yes/no, on/off)")
            return value in TRUTHY

        def peer(name: str) -> str:
            # Another Argus service: mint's own ARGUS_MINT_<PEER>_URL, then the suite-wide ARGUS_<PEER>_URL, each
            # from the process environment and then the suite file (argus_cortex.peers). "off" leaves it unset; a
            # value that is not an http(s) URL raises PeerRefused, so a typo stops startup. A mapping passed in is
            # read as given: only its own variable.
            setting = getattr(declared, f"{name.upper()}_URL")
            return (peer_url(name, setting.name) or "") if env is None else get(setting)

        # Each field is read from the setting of its name, by its type; one with no value keeps the default above.
        read: dict[Any, Callable[[Setting], Any]] = {
            "str": get,
            "int": lambda setting: int(get(setting)),
            "bool": flag,
            "Path": lambda setting: Path(get(setting)),
            "Path | None": lambda setting: Path(get(setting)),
            "tuple[str, ...]": lambda setting: tuple(o.strip() for o in get(setting).split(",") if o.strip()),
        }
        own = {f: getattr(declared, f.name.upper()) for f in fields(cls)}
        given = {f.name: read[f.type](setting) for f, setting in own.items() if get(setting)}
        given = {name: value for name, value in given.items() if value != ()}  # a list of nothing (",") is unset too
        peers = {f"{name}_url": peer(name) for name in ("darkroom", "curator", "lens", "forge", "proof")}
        return cls(**given | peers)


def probe(url: str) -> bool:
    """Whether something answers at ``url``. Any HTTP answer counts (a 404 is a server that is up)."""
    if not url:
        return False
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=PROBE_TIMEOUT):
            pass
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError, http.client.HTTPException):  # the last: it answers, but not in HTTP
        return False
    return True


@dataclass
class _Challenges:
    """Owner challenges issued and not yet used: nonce -> (draft id, purpose, image sha256, expiry).

    The purpose is ``approve``, ``reject`` or ``edit:<sha256 of the canonical edit>``.
    """

    issued: dict[str, tuple[str, str, str, datetime]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, nonce: str, entry: tuple[str, str, str, datetime]) -> None:
        draft_id = entry[0]
        with self.lock:
            now = datetime.now(UTC)
            self.issued = {n: e for n, e in self.issued.items() if e[3] > now}
            if sum(1 for e in self.issued.values() if e[0] == draft_id) >= 64:
                raise HTTPException(429, "too many open challenges for this draft; wait for one to expire")
            if len(self.issued) >= 4096:
                raise HTTPException(429, "too many open challenges; try again shortly")
            self.issued[nonce] = entry

    def take(self, nonce: str) -> tuple[str, str, str, datetime] | None:
        with self.lock:
            return self.issued.pop(nonce, None)


def _statement(draft_id: str, purpose: str) -> str:
    if purpose.startswith("edit:"):
        return f"Change the card text of argus-mint draft {draft_id}."
    return (
        f"{'Approve' if purpose == 'approve' else 'Reject'} the card image of argus-mint draft {draft_id} for minting."
    )


def _resources(draft_id: str, image_sha256: str, purpose: str) -> tuple[str, ...]:
    out = (f"urn:argus-mint:draft:{draft_id}", f"urn:sha256:{image_sha256}")
    return (*out, f"urn:sha256:{purpose[5:]}") if purpose.startswith("edit:") else out


def _edit_hash(edit: TextEdit) -> str:
    """What an owner's signature on a text edit commits to: exactly these changes."""
    return sha256_hex(canonical(edit.model_dump(mode="json")))


def create_app(
    settings: Settings | None = None,
    *,
    darkroom: Any = None,
    writer: Any = None,
    pinner: Any = None,
    signer: Any = None,
    probe_fn: Any = probe,
    training: TrainingClients | None = None,
) -> FastAPI:
    """The app. Clients can be injected (tests); otherwise they are built from ``settings``."""
    cfg = settings or Settings.from_env()
    if cfg.poster_token and secrets.compare_digest(cfg.poster_token.encode(), cfg.moderator_token.encode()):
        raise ValueError("the poster token must differ from the moderator token: it only records posts")
    if "*" in cfg.cors_origins:
        raise ValueError("ARGUS_MINT_CORS_ORIGINS may not be '*': name each origin the server serves")
    if cfg.voucher_ttl <= 0:
        raise ValueError("ARGUS_MINT_VOUCHER_TTL must be positive: a voucher would be signed already expired")
    net = networks.get(cfg.network)
    siwe_uri = cfg.siwe_uri or f"https://{cfg.siwe_domain}"
    if cfg.siwe_domain:  # fail at start, not on every owner challenge
        try:
            siwe.create_message(
                domain=cfg.siwe_domain, uri=siwe_uri, address="0x" + "00" * 20, chain_id=net.chain_id,
                nonce=siwe.make_nonce(), issued_at=datetime.now(UTC),
            )  # fmt: skip
        except ValueError as e:
            raise ValueError(f"ARGUS_MINT_SIWE_DOMAIN or ARGUS_MINT_SIWE_URI can't be used: {e}") from e
    store = DraftStore(cfg.drafts_dir)
    lock = threading.Lock()  # one writer at a time over the drafts directory
    publishing: set[str] = set()  # drafts being pinned, which happens outside the lock; read and added to under it
    challenges = _Challenges()
    darkroom = darkroom or (DarkroomClient(cfg.darkroom_url, policy=cfg.policy) if cfg.darkroom_url else None)
    writer = writer or (
        ChatWriter(cfg.writer_url, api_key=cfg.writer_key or None, coordinator=gpu.coordinator())
        if cfg.writer_url
        else None
    )
    pinner = pinner or (KuboPinner(cfg.ipfs_api) if cfg.ipfs_api else None)
    signer_box: dict[str, Any] = {"signer": signer}
    spoiler_list = load_spoilers(cfg.spoilers)  # fail at start, not on the first save, if it can't be read
    training = training or TrainingClients(
        curator=CuratorClient(cfg.curator_url) if cfg.curator_url else None,
        lens=LensClient(cfg.lens_url) if cfg.lens_url else None,
        forge=ForgeClient(cfg.forge_url) if cfg.forge_url else None,
        proof=ProofClient(cfg.proof_url) if cfg.proof_url else None,
        exports_dir=cfg.training_exports_dir,
        loras_dir=cfg.loras_dir,
    )

    def get_signer() -> Any:
        if signer_box["signer"] is None:
            try:
                signer_box["signer"] = load_signer(cfg.account or None, prompt=_no_prompt)
            except KeyLoadError as e:
                raise HTTPException(503, f"no signer: {e}") from e
        return signer_box["signer"]

    # Teasers are always word-filtered (auto-moderation on or off), and their routes are always
    # mounted: fail at start, not on the first draft, if the list can't load.
    words = WordFilter.from_file(cfg.blocklist)

    def signer_configured() -> bool:
        if signer is not None:
            return True
        if not cfg.account:
            return bool(declared.read(declared.SIGNER_KEY))
        try:
            return keystore_path(cfg.account).is_file()
        except (OSError, RuntimeError):  # a directory it can't search, or an unknown ~user: no signer
            return False

    writable = not cfg.read_only
    has_token = bool(cfg.moderator_token)
    has_poster = bool(cfg.poster_token)

    def capabilities() -> Capabilities:
        return Capabilities(
            create_drafts=writable and has_token and (darkroom is not None or bool(library_entries())),
            library=bool(library_entries()),
            write_bios=writable and has_token and darkroom is not None and writer is not None,
            moderate=writable and has_token,
            owner_review=writable and bool(cfg.siwe_domain),
            publish=writable and has_token and pinner is not None and signer_configured() and bool(cfg.card),
            sample=writable and has_token and darkroom is not None,
            edit_text=writable and bool(cfg.siwe_domain),
            auto_moderate=cfg.auto_moderate,
            check_templates=hasattr(darkroom, "check_template"),
            review_catalogue=writable
            and has_token
            and all(d.is_dir() and os.access(d, os.W_OK) for d in (cfg.templates_dir, cfg.frames_dir, cfg.bios_dir)),
            author_catalogue=writable
            and has_token
            and cfg.projects_dir.is_dir()
            and os.access(cfg.projects_dir, os.W_OK),
            backgrounds=writable and has_token and darkroom is not None,
            teasers=writable and has_token,
            post=writable and (has_token or has_poster),
            identity_training=writable and has_token and darkroom is not None and not training.missing(),
            identity_check=writable and training.proof is not None,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # The bio writer's coordinator registers argus-mint with the GPU broker at startup rather than at the first
        # bio. Nothing without a writer or a broker URL; startup never waits on the broker.
        async with gpu.keep_registered(getattr(writer, "coordinator", None)):
            yield

    app = FastAPI(title="argus-mint", version=argus_mint.__version__, lifespan=lifespan)
    named = list(cfg.cors_origins)
    app.add_middleware(WriteGuard, refuse=cross_site_refuse(named, cfg.write_hosts))
    if cfg.read_only:
        app.add_middleware(WriteGuard, refuse=constant_refuse(READ_ONLY_REFUSAL))
    # Reads too: a page on a DNS name rebound to this machine could otherwise read drafts that aren't released yet.
    app.add_middleware(HostGuard, trusted_hosts=cfg.trusted_hosts)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=named,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # -- helpers ---------------------------------------------------------------------------------

    def require_token(authorization: str | None) -> None:
        if not has_token:
            raise HTTPException(403, "no moderator token is configured on this server")
        if not check_bearer(authorization, cfg.moderator_token):
            raise HTTPException(401, "a valid moderator token is required", headers={"WWW-Authenticate": "Bearer"})

    def require_poster(authorization: str | None) -> Literal["poster", "moderator"]:
        """The poster token or the moderator token; which one it was. Only the posting route asks."""
        if not (has_token or has_poster):
            raise HTTPException(403, "no poster or moderator token is configured on this server")
        if check_bearer(authorization, cfg.moderator_token):
            return "moderator"
        if check_bearer(authorization, cfg.poster_token):
            return "poster"
        raise HTTPException(
            401, "a valid poster or moderator token is required", headers={"WWW-Authenticate": "Bearer"}
        )

    def yaml_files(root: Path) -> list[Path]:
        return sorted([*root.rglob("*.yaml"), *root.rglob("*.yml")]) if root.is_dir() else []

    kinds: dict[str, tuple[Path, Any, type[Exception]]] = {
        "template": (cfg.templates_dir, load_template, TemplateError),
        "frame": (cfg.frames_dir, load_frame, FrameError),
        "bio": (cfg.bios_dir, load_bio, BioError),
    }

    def kind_files(kind: str) -> list[Path]:
        """A kind's files: frames include each project's own (``<project>/frames/``, ids ``<project>/<name>``)."""
        files = yaml_files(kinds[kind][0])
        return files + project_frame_files(cfg.projects_dir) if kind == "frame" else files

    def load_kind(kind: str) -> dict[tuple[str, int], tuple[Any, Path]]:
        """Every file of one kind (any status), keyed by (id, version), with its path."""
        _root, loader, error = kinds[kind]
        out: dict[tuple[str, int], tuple[Any, Path]] = {}
        for f in kind_files(kind):
            try:
                obj = loader(f)
            except error as e:
                raise HTTPException(500, f"{kind} directory is invalid: {e}") from e
            meta = obj.frame if kind == "frame" else obj
            key = (meta.id, meta.version)
            if key in out:
                raise HTTPException(500, f"duplicate {kind} {key[0]} v{key[1]}: {out[key][1]} and {f}")
            out[key] = (obj, f)
        return out

    def templates() -> dict[tuple[str, int], Template]:
        return {k: v[0] for k, v in load_kind("template").items()}

    def frames() -> dict[tuple[str, int], LoadedFrame]:
        return {k: v[0] for k, v in load_kind("frame").items()}

    def bios() -> dict[tuple[str, int], BioTemplate]:
        return {k: v[0] for k, v in load_kind("bio").items()}

    def rel(kind: str, path: Path) -> str:
        """The file's path in its served directory: a project's frame's is from the projects
        directory (``<project>/frames/<file>``)."""
        root = kinds[kind][0]
        if kind == "frame" and not path.is_relative_to(root):
            return path.relative_to(cfg.projects_dir).as_posix()
        return path.relative_to(root).as_posix()

    def pick(table: dict[tuple[str, int], Any], item_id: str, version: int, kind: str) -> Any:
        try:
            return table[(item_id, version)]
        except KeyError:
            raise HTTPException(404, f"no {kind} {item_id} v{version}") from None

    def status_of(draft_id: str, d: CardDraft) -> str:
        return "published" if store.published(draft_id) else d.status

    def load_draft(draft_id: str) -> tuple[CardDraft, bytes, bytes]:
        try:
            return store.load(draft_id)
        except DraftNotFound as e:
            raise HTTPException(404, str(e)) from e
        except DraftError as e:
            raise HTTPException(400 if "not a draft id" in str(e) else 500, str(e)) from e

    def detail(draft_id: str) -> DraftDetail:
        d, _art, _image = load_draft(draft_id)
        try:
            pub = store.published(draft_id)
            posts = list(store.posts(draft_id))
        except DraftError as e:
            raise HTTPException(500, str(e)) from e
        return DraftDetail(
            id=draft_id,
            status="published" if pub else d.status,  # type: ignore[arg-type]
            awaiting=d.awaiting(),
            draft=d,
            published=PublishResult.model_validate(pub) if pub else None,
            posts=posts,
        )

    lib_cache: dict[str, Any] = {"mtime": None, "lib": None}

    def library() -> Library | None:
        """The served library, reloaded when its manifest changes (a build may still be adding to it)."""
        manifest = cfg.library_dir / "manifest.json"
        mtime = manifest.stat().st_mtime if manifest.is_file() else None
        if mtime != lib_cache["mtime"]:
            try:
                lib_cache["lib"] = Library(cfg.library_dir) if mtime is not None else None
            except LibraryError as e:
                log.warning("library_unreadable", error=str(e))
                lib_cache["lib"], mtime = None, None  # not a reading of this manifest: the next request tries again
            lib_cache["mtime"] = mtime
        return lib_cache["lib"]

    def library_entries() -> list[Any]:
        lib = library()
        return lib.entries if lib else []

    # -- reads -----------------------------------------------------------------------------------

    # GET /health is argus-cortex's ServiceHealth (service, version, status, started_at, wire, checks, build, peer)
    # with mint's own fields beside it: the body is wire.Health. Always 200: mint has no loading phase, and a
    # configured backend that doesn't answer makes it `degraded`, not unready.
    backend_urls = {
        # Another Argus service is probed without its own dependency checks, so two services can't wait on each other.
        "darkroom": f"{cfg.darkroom_url.rstrip('/')}/health?checks=0" if cfg.darkroom_url else "",
        "writer": f"{cfg.writer_url.rstrip('/')}/api/version" if cfg.writer_url else "",  # an Ollama
        "ipfs": f"{cfg.ipfs_api.rstrip('/')}/api/v0/version" if cfg.ipfs_api else "",
    }

    async def health_fields() -> dict[str, Any]:
        # `backends` is probed on every request, as it always was, off the event loop.
        answers = await asyncio.gather(
            *(asyncio.to_thread(probe_fn, url) if url else asyncio.sleep(0, False) for url in backend_urls.values())
        )
        return {
            "wire_version": WIRE_VERSION,
            "network": net.name,
            "chain_id": net.chain_id,
            "card": cfg.card or None,
            "consumer": cfg.consumer,
            "reviewers": list(REVIEWERS),
            "siwe_domain": cfg.siwe_domain or None,
            "backends": dict(zip(backend_urls, (bool(a) for a in answers), strict=True)),
        }

    install_health(
        app,
        service="argus-mint",
        version=argus_mint.__version__,
        wire={"wire_version": WIRE_VERSION},
        capabilities=lambda: capabilities().model_dump(),
        # Only the backends this server was given: one that is not configured is a capability that is off, not a fault.
        checks={name: (lambda url=url: bool(probe_fn(url))) for name, url in backend_urls.items() if url},
        read_only=cfg.read_only,
        extra=health_fields,
    )

    @app.get("/templates")
    def list_templates() -> list[TemplateInfo]:
        return [
            TemplateInfo(
                hash=hex0x(t.hash()),
                file=rel("template", path),
                combinations=math.prod(len(v) for v in t.variables.values()),
                template=t,
            )
            for _k, (t, path) in sorted(load_kind("template").items())
        ]

    def template_problems(t: Any) -> list[str]:
        """What would make darkroom refuse ``t`` (from its model list). 503 without a darkroom."""
        check = getattr(darkroom, "check_template", None)
        if check is None:
            raise HTTPException(503, "no darkroom is configured (ARGUS_MINT_DARKROOM_URL) to check against")
        try:
            return check(t)
        except DarkroomError as e:
            raise HTTPException(502, str(e)) from e

    @app.get("/templates/{item_id}/{version}/check")
    def check_template(item_id: str, version: int) -> TemplateCheck:
        t, _path = pick(load_kind("template"), item_id, version, "template")
        problems = template_problems(t)
        return TemplateCheck(template=Ref(id=t.id, version=t.version), ok=not problems, problems=problems)

    @app.get("/frames")
    def list_frames() -> list[FrameInfo]:
        return [
            FrameInfo(
                hash=hex0x(f.hash()),
                file=rel("frame", path),
                width=f.size[0],
                height=f.size[1],
                project=f.frame.project,
                frame=f.frame,
            )  # fmt: skip
            for _k, (f, path) in sorted(load_kind("frame").items())
        ]

    @app.get("/frames/{frame_id:frame_id}/{version:int}/overlay")
    def frame_overlay(frame_id: str, version: int) -> Response:
        f = pick(frames(), frame_id, version, "frame")
        return Response(f.overlay, media_type="image/png")

    @app.get("/bios")
    def list_bios() -> list[BioInfo]:
        return [
            BioInfo(hash=hex0x(b.hash()), file=rel("bio", path), bio=b)
            for _k, (b, path) in sorted(load_kind("bio").items())
        ]

    @app.get("/library")
    def get_library() -> LibraryListing:
        lib = library()
        if lib is None:
            raise HTTPException(404, "no pre-rendered library is served here")
        m = lib.manifest
        return LibraryListing(
            template=Ref(id=m.template, version=m.template_version),
            models=m.models,
            count=m.count,
            items=[
                LibraryItem(id=e.id, group=e.group, model=e.model, variables=e.variables, seed=e.seed, sha256=e.sha256)
                for e in lib.entries
            ],
        )

    @app.get("/library/{entry_id}/image")
    def library_image(entry_id: str, thumb: Annotated[int, Query(ge=0, le=1024)] = 0) -> Response:
        """The entry's PNG, or with ``thumb=<width>`` a JPEG preview at least that wide (``Library.thumbnail``)."""
        lib = library()
        if lib is None:
            raise HTTPException(404, "no pre-rendered library is served here")
        try:
            if thumb:
                return Response(
                    lib.thumbnail(entry_id, thumb), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=86400"},
                )  # fmt: skip
            return Response(lib.image(entry_id), media_type="image/png")
        except LibraryError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/drafts")
    def list_drafts(
        status: Annotated[str | None, Query(pattern="^(pending|approved|rejected|published)$")] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> DraftList:
        items = []
        for draft_id in store.ids():
            try:
                d, _a, _i = store.load(draft_id)
                s = status_of(draft_id, d)
            except DraftError:
                log.warning("draft_unreadable", draft=draft_id)  # not the error: it can quote the draft's text
                continue
            if status and s != status:
                continue
            items.append(
                DraftSummary(
                    id=draft_id,
                    kind=d.kind,
                    name=d.name,
                    to=d.to,
                    status=s,  # type: ignore[arg-type]
                    awaiting=d.awaiting(),
                    created_at=d.created_at,
                    template=Ref(id=d.request.template_id, version=d.request.template_version),
                    frame=Ref(id=d.frame.id, version=d.frame.version) if d.frame else None,
                    image_sha256=d.image_sha256,
                    teaser=TeaserOf(project=d.teaser.project.id, number=d.teaser.number) if d.teaser else None,
                )
            )
        items.sort(key=lambda s: (s.created_at, s.id), reverse=True)  # newest first, whenever it was last reviewed
        return DraftList(items=items[offset : offset + limit], total=len(items))

    @app.get("/drafts/{draft_id}")
    def get_draft(draft_id: str) -> DraftDetail:
        return detail(draft_id)

    def png(draft_id: str, which: str) -> Response:
        _d, art, image = load_draft(draft_id)
        return Response(image if which == "image" else art, media_type="image/png")

    @app.get("/drafts/{draft_id}/image")
    def draft_image(draft_id: str) -> Response:
        return png(draft_id, "image")

    @app.get("/drafts/{draft_id}/art")
    def draft_art(draft_id: str) -> Response:
        return png(draft_id, "art")

    # -- writes ----------------------------------------------------------------------------------

    # The handlers that render, composite, pin or take the lock are plain `def`s: FastAPI runs
    # those in its threadpool, so none of that work (or a wait for the lock) stalls the event loop.

    @app.post("/drafts", status_code=201)
    def post_draft(body: CreateDraft, authorization: Annotated[str | None, Header()] = None) -> DraftDetail:
        require_token(authorization)
        entry, entry_image = None, None
        if body.library is not None:
            lib = library()
            if lib is None:
                raise HTTPException(503, "no pre-rendered library is served here (ARGUS_MINT_LIBRARY_DIR)")
            try:
                entry, entry_image = lib.entry(body.library), lib.image(body.library)
            except LibraryError as e:
                raise HTTPException(404, str(e)) from e
            if body.variables and body.variables != entry.variables:
                raise HTTPException(422, "a library entry brings its own variables; leave them out or match them")
            if body.model not in (None, entry.model):
                raise HTTPException(422, f"library entry {entry.id} was rendered with {entry.model}")
            # seed is ignored: the entry's seed applies
        elif darkroom is None:
            raise HTTPException(503, "no darkroom is configured (ARGUS_MINT_DARKROOM_URL); pick a library entry")
        if (body.asset is None) == (body.asset_id is None):
            raise HTTPException(422, "give exactly one of asset or asset_id")
        try:
            aid = to_bytes32(body.asset_id) if body.asset_id is not None else keccak256(body.asset.encode())  # type: ignore[union-attr]
            to = to_checksum_address(body.to)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        t = pick(templates(), body.template.id, body.template.version, "template")
        lf = pick(frames(), body.frame.id, body.frame.version, "frame") if body.frame else None
        bt = pick(bios(), body.bio.id, body.bio.version, "bio template") if body.bio else None
        if bt is not None:
            if writer is None:
                raise HTTPException(503, "no bio writer is configured (ARGUS_MINT_WRITER_URL)")
            if darkroom is None:
                raise HTTPException(503, "a bio needs darkroom's text check: set ARGUS_MINT_DARKROOM_URL")
            try:
                check_bio(bt, entry.variables if entry else body.variables, t)  # the request's fault
            except BioError as e:
                raise HTTPException(422, str(e)) from e
        # BioError (and so BioFailed) is a ValueError: the specific handlers come before the 422 catch-all.
        try:
            made = create_draft(
                template=t, values=entry.variables if entry else body.variables,
                seed=entry.seed if entry else body.seed, asset_id=aid, to=to, name=body.name,
                renderer=None if entry else darkroom, image=entry_image, library=entry,
                model=entry.model if entry else body.model, loras=() if entry else tuple(body.loras), description=body.description,
                external_url=body.external_url, consumer=cfg.consumer, frame=lf, bio=bt,
                writer=writer if bt else None, guard=darkroom if bt else None, texts=body.texts, style=body.style,
            )  # fmt: skip
        except RenderError as e:
            raise HTTPException(
                422, {"error": str(e), "attempts": [a.__dict__ | {"outcome": str(a.outcome)} for a in e.attempts]}
            ) from e
        except BioFailed as e:
            raise HTTPException(422, {"error": str(e), "bio_attempts": [a.__dict__ for a in e.attempts]}) from e
        except (DarkroomError, BioError) as e:
            raise HTTPException(502, str(e)) from e
        except (TemplateError, FrameError, LibraryError, ValueError) as e:
            raise HTTPException(422, str(e)) from e
        with lock:
            draft_id = store.new_id()
            store.save(draft_id, moderate_automatically(made.draft, made.image), made.art, made.image)
        return detail(draft_id)

    def _origin_authority(origin: str) -> str:
        """The host[:port] of an Origin header (lowercased, default port stripped), or '' if malformed."""
        try:
            u = urllib.parse.urlsplit(origin)
        except ValueError:
            return ""
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return ""
        host = u.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        port = u.port
        if port is None or (u.scheme == "http" and port == 80) or (u.scheme == "https" and port == 443):
            return host
        return f"{host}:{port}"

    @app.post("/drafts/{draft_id}/challenge")
    def post_challenge(
        draft_id: str, body: ChallengeRequest, origin: Annotated[str | None, Header()] = None
    ) -> Challenge:
        if not cfg.siwe_domain:
            raise HTTPException(503, "owner review is off: no SIWE domain is configured (ARGUS_MINT_SIWE_DOMAIN)")
        if origin is not None and _origin_authority(origin) != cfg.siwe_domain.lower():
            raise HTTPException(403, "owner challenge origin must match ARGUS_MINT_SIWE_DOMAIN")
        d = detail(draft_id)
        if body.action == "edit":
            if body.edit is None:
                raise HTTPException(422, "an edit challenge needs the edit it is for")
            if d.status == "published":
                raise HTTPException(409, "a published card can't be edited")
            if d.draft.kind == "teaser":
                raise HTTPException(409, "a teaser's text is its reviewed line and project: it isn't edited")
            purpose = f"edit:{_edit_hash(body.edit)}"
        else:
            if d.status != "pending" or "owner" not in d.awaiting:
                raise HTTPException(409, f"the owner can't review this draft now (status {d.status})")
            purpose = "approve" if body.approve else "reject"
        now = datetime.now(UTC)
        nonce = siwe.make_nonce()
        msg = siwe.create_message(
            domain=cfg.siwe_domain,
            address=d.draft.to,
            uri=siwe_uri,
            chain_id=net.chain_id,
            nonce=nonce,
            issued_at=now,
            ttl=CHALLENGE_TTL,
            statement=_statement(draft_id, purpose),
            resources=_resources(draft_id, d.draft.image_sha256, purpose),
        )
        challenges.add(nonce, (draft_id, purpose, d.draft.image_sha256, now + CHALLENGE_TTL))
        return Challenge(message=msg.text(), nonce=nonce, expires_at=now + CHALLENGE_TTL)

    def moderate_automatically(d: CardDraft, image: bytes, identity: IdentityCheck | None = None) -> CardDraft:
        """Auto-moderation's checks. A card is checked only with it on; a teaser always is, so its
        identity check is on record and holds it, but only with it on can they approve."""
        if d.kind == "teaser":
            return auto_review(d, image, words, identity=identity, approve=cfg.auto_moderate)
        return auto_review(d, image, words) if cfg.auto_moderate else d

    def not_publishing(draft_id: str) -> None:
        """Refuse a change to a draft whose images are being pinned (the caller holds the lock)."""
        if draft_id in publishing:
            raise DraftError("this draft is being published")

    def same_image(d: CardDraft, seen: str | None) -> None:
        """Refuse a decision about another image than the draft's now (the caller holds the lock)."""
        if seen is not None and seen != d.image_sha256:
            raise DraftError("the card was redrawn since that image was shown: look at the new one and decide again")

    @app.post("/drafts/{draft_id}/edit")
    def post_edit(draft_id: str, body: EditTextRequest) -> DraftDetail:
        """The owner changes the card's text or style; it is redrawn and reviewed again."""
        edit = TextEdit(name=body.name, bio=body.bio, texts=body.texts, style=body.style)
        by, signed_image = _verify_owner(draft_id, body.message, body.signature, f"edit:{_edit_hash(edit)}")
        with lock, store.locked(draft_id):
            try:
                d, art, _image = load_draft(draft_id)
                if store.published(draft_id):
                    raise DraftError("a published card can't be edited")
                not_publishing(draft_id)
                same_image(d, signed_image)
                if d.frame is None:
                    raise DraftError("only a framed card has text to edit")
                lf = frames().get((d.frame.id, d.frame.version))
                if lf is None:
                    raise DraftError(f"frame {d.frame.id} v{d.frame.version} is no longer served here")
                d, image = edit_text(
                    d, art, lf, role="owner", by=by, name=edit.name, bio=edit.bio, texts=edit.texts, style=edit.style
                )
                d = moderate_automatically(d, image)
                store.save(draft_id, d, image=image)
            except (DraftError, FrameError) as e:
                raise HTTPException(409, str(e)) from e
        return detail(draft_id)

    @app.post("/drafts/{draft_id}/review")
    def post_review(
        draft_id: str, body: ReviewRequest, authorization: Annotated[str | None, Header()] = None
    ) -> DraftDetail:
        if body.role == "moderator":
            require_token(authorization)
            if not body.by:
                raise HTTPException(422, "the moderator's review needs `by` (their name or id)")
            by, signed_image = body.by, None
        else:
            by, signed_image = _verify_owner(
                draft_id, body.message, body.signature, "approve" if body.approve else "reject"
            )
        with lock, store.locked(draft_id):
            try:
                d, _art, image = load_draft(draft_id)
                if store.published(draft_id):
                    raise DraftError("this draft is already published")
                not_publishing(draft_id)
                same_image(d, signed_image)
                same_image(d, body.image_sha256)
                if sha256_hex(image) != d.image_sha256:
                    raise DraftError("the card image on disk differs from the one rendered for this draft")
                d = review(d, role=body.role, approve=body.approve, by=by, note=body.note)
                store.save(draft_id, d)
            except DraftError as e:
                raise HTTPException(409, str(e)) from e
        return detail(draft_id)

    def _verify_owner(draft_id: str, message: str | None, signature: str | None, purpose: str) -> tuple[str, str]:
        """Check a signed owner challenge for ``purpose`` on this draft's current image; return the address
        and the image's sha256. This runs outside the lock: the caller checks the image again inside it."""
        if not cfg.siwe_domain:
            raise HTTPException(503, "owner actions are off: no SIWE domain is configured")
        if not message or not signature:
            raise HTTPException(422, "the owner needs the signed challenge: message and signature")
        try:
            parsed = siwe.parse(message)
        except siwe.SiweError as e:
            raise HTTPException(401, f"not a valid sign-in message: {e}") from e
        entry = challenges.take(parsed.nonce)
        if entry is None:
            raise HTTPException(401, "unknown or already used challenge; ask for a new one")
        issued_for, issued_purpose, image_sha, exp = entry
        d = detail(draft_id).draft
        if issued_for != draft_id or issued_purpose != purpose or image_sha != d.image_sha256:
            raise HTTPException(401, "the challenge was issued for another draft, action or image")
        if datetime.now(UTC) >= exp:
            raise HTTPException(401, "the challenge has expired; ask for a new one")
        try:
            sig = bytes.fromhex(signature.removeprefix("0x"))
            msg = siwe.verify(
                message, sig, domain=cfg.siwe_domain, nonce=parsed.nonce, now=datetime.now(UTC),
                chain_id=net.chain_id,
            )  # fmt: skip
        except (ValueError, siwe.SiweError) as e:
            raise HTTPException(401, f"signature check failed: {e}") from e
        if msg.statement != _statement(draft_id, purpose) or msg.resources != _resources(
            draft_id, d.image_sha256, purpose
        ):
            raise HTTPException(401, "the signed message is not the challenge that was issued")
        if to_checksum_address(msg.address) != to_checksum_address(d.to):
            raise HTTPException(403, "only the wallet the card is minted to can act as the owner")
        return msg.address, image_sha

    @app.post("/drafts/{draft_id}/publish")
    def post_publish(
        draft_id: str, body: PublishRequest, authorization: Annotated[str | None, Header()] = None
    ) -> DraftDetail:
        require_token(authorization)
        if pinner is None or not cfg.card:
            raise HTTPException(503, "publishing needs ARGUS_MINT_IPFS_API and ARGUS_MINT_CARD")
        if body.deadline is not None and body.deadline <= time.time():
            # a draft publishes once: an already expired voucher would close it for good
            raise HTTPException(422, "deadline is in the past: the voucher would already be expired")
        if body.price > UINT256_MAX or (body.deadline or 0) > UINT64_MAX:
            raise HTTPException(422, "price or deadline is more than a voucher can hold")
        signer_now = get_signer()
        try:
            with lock, store.locked(draft_id):
                d, art, image = load_draft(draft_id)
                if store.published(draft_id):
                    raise DraftError("this draft is already published")
                not_publishing(draft_id)
                if d.renderer == "placeholder":
                    raise DraftError("this draft has placeholder art and can't be published")
                publishing.add(draft_id)
            # Pinned outside the lock, so a slow IPFS node holds up this draft alone.
            try:
                result = publish(
                    d, art, image, pinner=pinner, signer=signer_now, chain_id=net.chain_id, card=cfg.card,
                    price=body.price, deadline=body.deadline, ttl=cfg.voucher_ttl,
                )  # fmt: skip
                with lock, store.locked(draft_id):
                    if load_draft(draft_id) != (d, art, image):  # changed on disk, by something but this server
                        raise DraftError("the draft changed while it was being published")
                    if store.published(draft_id):  # by the CLI, meanwhile
                        raise DraftError("this draft is already published")
                    store.save_published(draft_id, result)
            finally:
                publishing.discard(draft_id)
        except DraftError as e:  # NotApproved included
            raise HTTPException(409, str(e)) from e
        except PinError as e:
            raise HTTPException(502, str(e)) from e
        return detail(draft_id)

    # -- reviewing the catalogue: samples, frame previews, approve / retire -----------------------

    samples = _SampleRunner(cfg.samples_dir)

    def catalogue_entry(kind: str, obj: Any, path: Path) -> CatalogueEntry:
        meta = obj.frame if kind == "frame" else obj
        return CatalogueEntry(
            kind=kind,  # type: ignore[arg-type]
            id=meta.id,
            version=meta.version,
            status=meta.status,
            hash=hex0x(obj.hash()),
            file=rel(kind, path),
        )

    def decision_handler(kind: str) -> Any:
        def decide(
            item_id: str, version: int, body: CatalogueDecision, authorization: Annotated[str | None, Header()] = None
        ) -> CatalogueEntry:
            require_token(authorization)
            obj, path = pick(load_kind(kind), item_id, version, kind)
            if not os.access(path, os.W_OK):
                raise HTTPException(503, f"{rel(kind, path)} is not writable on this server")
            if body.hash is not None and hex0x(obj.hash()) != body.hash:
                raise HTTPException(409, f"{kind} {item_id} v{version} changed since it was shown; review it again")
            _root, loader, error = kinds[kind]
            text = path.read_text(encoding="utf-8", errors="replace")
            # A project's frame is held while a spoiler rule matches its file: any string or comment in it.
            if kind == "frame" and body.decision == "approve" and obj.frame.project is not None:
                hits = spoiler_list.hits(text)
                if hits:
                    raise HTTPException(409, "held by spoiler rule " + ", ".join(map(str, hits)))
            # A template darkroom can't render isn't approved; with no darkroom here, nothing to check.
            if kind == "template" and body.decision == "approve" and hasattr(darkroom, "check_template"):
                problems = template_problems(obj)
                if problems:
                    raise HTTPException(409, "darkroom can't render this template: " + "; ".join(problems))
            with lock:
                try:
                    # Decide only on what was checked: the hash (a frame's overlay too), and the text with its comments.
                    now = loader(path)
                    if body.hash is not None and hex0x(now.hash()) != body.hash:
                        raise CatalogueError(f"{kind} {item_id} v{version} changed since it was shown; review it again")
                    if now.hash() != obj.hash() or path.read_text(encoding="utf-8", errors="replace") != text:
                        raise CatalogueError("the file changed while it was checked; review it again")
                    record_decision(path, body.decision, by=body.by, today=datetime.now(UTC).date(), validate=loader)
                except (CatalogueError, error) as e:
                    raise HTTPException(409, str(e)) from e
            return catalogue_entry(kind, loader(path), path)

        return decide

    for kind, prefix in (("template", "templates"), ("frame", "frames"), ("bio", "bios")):
        # a project's frame is <project>/<name>; the version is digits, so the two parse one way only
        item = "{item_id:frame_id}/{version:int}" if kind == "frame" else "{item_id}/{version}"
        app.post(f"/{prefix}/{item}/review", name=f"review_{kind}")(decision_handler(kind))

    @app.post("/samples", status_code=202)
    def post_samples(body: SampleRequest, authorization: Annotated[str | None, Header()] = None) -> SampleJob:
        require_token(authorization)
        if darkroom is None:
            raise HTTPException(503, "no darkroom is configured (ARGUS_MINT_DARKROOM_URL)")
        t = pick(templates(), body.template.id, body.template.version, "template")
        lf = pick(frames(), body.frame.id, body.frame.version, "frame") if body.frame else None
        bt = pick(bios(), body.bio.id, body.bio.version, "bio template") if body.bio else None
        if bt is not None and writer is None:
            raise HTTPException(503, "no bio writer is configured (ARGUS_MINT_WRITER_URL)")
        try:
            check_texts(body.texts, lf)
        except FrameError as e:
            raise HTTPException(422, str(e)) from e
        unknown = sorted(body.variables.keys() - t.variables.keys())
        bad = sorted(k for k, v in body.variables.items() if k in t.variables and v not in t.variables[k])
        if unknown or bad:
            raise HTTPException(422, f"unknown variables {unknown}, or values not in the template's lists {bad}")
        if body.model is not None and body.model not in t.allowed_models():
            raise HTTPException(422, f"checkpoint {body.model!r} is not one this template allows")
        pool = [c for c in combinations(t) if all(c[k] == v for k, v in body.variables.items())]
        picks = random.Random(body.seed).sample(pool, min(body.count, len(pool)))
        # Samples are background work: darkroom (and the bio writer) lease the GPU at batch priority, behind a person.
        renderer = darkroom.batch() if hasattr(darkroom, "batch") else darkroom
        sample_writer = writer.batch() if hasattr(writer, "batch") else writer

        def run_one(n: int, values: dict[str, str]) -> Any:
            return sample_card(
                renderer=renderer, template=t, values=values, seed=(body.seed + n) % (2**32), frame=lf, bio=bt,
                writer=sample_writer if bt else None, guard=darkroom if bt else None, name=body.name, texts=body.texts,
                style=body.style, model=body.model, loras=tuple(body.loras),
            )  # fmt: skip

        return samples.submit(body, picks, run_one)

    @app.get("/samples")
    def list_samples(
        limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0
    ) -> SampleJobList:
        jobs = samples.all()
        return SampleJobList(items=jobs[offset : offset + limit], total=len(jobs))

    @app.get("/samples/{job_id}")
    def get_sample(job_id: str) -> SampleJob:
        return samples.get(job_id)

    @app.get("/samples/{job_id}/{n}/{which}")
    def sample_image(job_id: str, n: int, which: str) -> Response:
        if which not in ("art", "framed"):
            raise HTTPException(404, "art or framed")
        return Response(samples.image(job_id, n, which), media_type="image/png")

    @app.post("/frames/{frame_id:frame_id}/{version:int}/preview")
    def frame_preview(frame_id: str, version: int, body: FramePreviewRequest) -> Response:
        lf = pick(frames(), frame_id, version, "frame")
        src = body.art
        if (src.draft is None) == (src.sample is None):
            raise HTTPException(422, "give art.draft, or art.sample with art.n")
        if src.draft is not None:
            _d, art, _image = load_draft(src.draft)
        else:
            art = samples.image(src.sample or "", src.n or 0, "art")
        try:
            check_texts(body.texts, lf)
            png = compose(lf, art, card_texts(lf, body.name, body.bio, body.texts), body.style)
        except FrameError as e:
            raise HTTPException(422, str(e)) from e
        return Response(png, media_type="image/png")

    @app.post("/frames/{frame_id:frame_id}/{version:int}/layout")
    def frame_layout(frame_id: str, version: int, body: LayoutRequest) -> FrameLayout:
        """Where Pillow puts each line, so a browser can draw the same card as SVG while it is styled."""
        lf = pick(frames(), frame_id, version, "frame")
        unknown = sorted(body.texts.keys() - lf.frame.texts.keys())
        if unknown:
            raise HTTPException(422, f"frame {frame_id} v{version} has no text slot {unknown}")
        return FrameLayout(width=lf.size[0], height=lf.size[1], slots=layout(lf, body.texts))  # type: ignore[arg-type]

    @app.get("/frames/{frame_id:frame_id}/{version:int}/fonts/{font:path}")
    def frame_font(frame_id: str, version: int, font: str) -> Response:
        """A font the frame names (its path as the frame YAML gives it), for the browser preview."""
        lf = pick(frames(), frame_id, version, "frame")
        if font not in lf.fonts:
            raise HTTPException(404, f"frame {frame_id} v{version} names no font {font!r}")
        media = "font/otf" if font.lower().endswith(".otf") else "font/ttf"
        return Response(lf.fonts[font], media_type=media, headers={"Cache-Control": "public, max-age=86400"})

    vouch_box: dict[str, Any] = {}
    save_project_file = add_project_routes(
        app,
        projects_dir=cfg.projects_dir,
        spoilers=spoiler_list,
        darkroom=darkroom,
        require_token=require_token,
        lock=lock,
        frame_keys=lambda: set(frames()),
        approved_frames=lambda: {k for k, f in frames().items() if f.frame.status == "approved"},
        consent_dir=cfg.consent_dir,
        vouch=lambda pid, identity: vouch_box["vouch"](pid, identity),
    )
    _runner, vouch_box["vouch"] = add_training_routes(
        app,
        projects_dir=cfg.projects_dir,
        training_dir=cfg.training_dir,
        clients=training,
        spoilers=spoiler_list,
        darkroom=darkroom,
        require_token=require_token,
        save_file=save_project_file,
        consent_dir=cfg.consent_dir,
    )
    add_teaser_routes(
        app,
        projects_dir=cfg.projects_dir,
        backgrounds_dir=cfg.backgrounds_dir,
        spoilers=spoiler_list,
        darkroom=darkroom,
        require_token=require_token,
        lock=lock,
        frames=frames,
        drafts=store,
        moderate=moderate_automatically,
        proof=training.proof,
        detail=detail,
        consent_dir=cfg.consent_dir,
    )
    add_post_routes(
        app,
        drafts=store,
        projects_dir=cfg.projects_dir,
        spoilers=lambda: load_spoilers(cfg.spoilers),
        frames=frames,
        require_poster=require_poster,
        lock=lock,
    )
    return app


def _no_prompt(_prompt: str) -> str:
    raise KeyLoadError("the server can't prompt for a keystore password: set ARGUS_MINT_KEYSTORE_PASSWORD_FILE")


class _SampleRunner:
    """Sample jobs, run one at a time on a background thread (darkroom renders one at a time).

    Each job is a directory under ``root``: ``job.json`` plus ``<n>-art.png`` and
    ``<n>-framed.png``. Nothing here is pinned, signed or minted. A job that was queued or
    running when the server stopped is marked failed when next listed.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self.worker = SerialWorker(
            "argus-mint-samples", on_crash=lambda job, e: log.warning("sample_job_crashed", job=job, error=str(e))
        )

    def _dir(self, job_id: str) -> Path:
        if not is_safe_name(job_id, pattern=_JOB_ID):
            raise HTTPException(400, f"not a sample job id: {job_id!r}")
        return self.root / job_id

    def _save(self, job: SampleJob) -> None:
        d = self._dir(job.id)
        d.mkdir(parents=True, exist_ok=True)
        write_atomic(d / "job.json", job.model_dump_json(indent=2) + "\n")  # GET /samples reads it mid-job

    def get(self, job_id: str) -> SampleJob:
        f = self._dir(job_id) / "job.json"
        if not f.is_file():
            raise HTTPException(404, f"no sample job {job_id}")
        # Ask before reading: a job that finishes between the two (its last save, then leaving
        # `live`) would otherwise be read as running, found not live, and reported as interrupted.
        live = job_id in self.worker.live()
        try:
            job = SampleJob.model_validate_json(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise HTTPException(500, f"sample job {job_id} can't be read: its job.json is damaged") from e
        if job.status in ("queued", "running") and not live:
            job = job.model_copy(update={"status": "failed", "error": "interrupted: the server stopped"})
        return job

    def all(self) -> list[SampleJob]:
        if not self.root.is_dir():
            return []
        found = []
        for p in self.root.iterdir():
            if is_safe_name(p.name, pattern=_JOB_ID):
                try:
                    found.append(((p / "job.json").stat().st_mtime, p))
                except (FileNotFoundError, NotADirectoryError):  # no job, or cleared away since iterdir() listed it
                    continue
                except OSError as e:  # e.g. another user's directory
                    log.warning("sample_job_unreadable", job=p.name, error=e.strerror)
        jobs = []
        for _, p in sorted(found, key=lambda x: x[0], reverse=True):
            try:
                jobs.append(self.get(p.name))
            except HTTPException as e:
                log.warning("sample_job_unreadable", job=p.name, error=e.detail)
        return jobs

    def image(self, job_id: str, n: int, which: str) -> bytes:
        f = self._dir(job_id) / f"{int(n)}-{which}.png"
        if not f.is_file():
            raise HTTPException(404, f"sample {job_id} #{n} has no {which} image")
        return f.read_bytes()

    def submit(self, request: SampleRequest, picks: list[dict[str, str]], run_one: Any) -> SampleJob:
        job = SampleJob(id=secrets.token_hex(8), status="queued", created_at=datetime.now(UTC), request=request)
        self.worker.submit(job.id, lambda: self._run(job.id, picks, run_one), record=lambda: self._save(job))
        return job

    def _run(self, job_id: str, picks: list[dict[str, str]], run_one: Any) -> None:
        job = self.get(job_id).model_copy(update={"status": "running"})
        self._save(job)
        items: list[SampleItem] = []
        try:
            for n, values in enumerate(picks, 1):
                sample = run_one(n, values)
                d = self._dir(job_id)
                if sample.art is not None:
                    write_atomic(d / f"{n}-art.png", sample.art)
                if sample.framed is not None:
                    write_atomic(d / f"{n}-framed.png", sample.framed)
                items.append(
                    SampleItem(n=n, art=sample.art is not None, framed=sample.framed is not None, **sample.item)
                )
                job = job.model_copy(update={"items": list(items)})
                self._save(job)
        except Exception as e:  # a backend failure ends the job; it is reported, not raised
            log.warning("sample_job_failed", job=job_id, error=str(e))
            self._save(job.model_copy(update={"status": "failed", "error": str(e), "finished_at": datetime.now(UTC)}))
            return
        self._save(job.model_copy(update={"status": "done", "finished_at": datetime.now(UTC)}))


_JOB_ID = re.compile(r"[0-9a-f]{16}")  # a sample job id

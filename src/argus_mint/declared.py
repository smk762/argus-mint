"""Every variable argus-mint reads, declared once (cortex ADR-0010). ``.env.example`` is generated from
:data:`SETTINGS`, and CI fails when the two differ::

    python -m argus_cortex.settings --env-example argus_mint.declared:SETTINGS   # or: make env-example

Mint's own variables are ``ARGUS_MINT_<NAME>``, and each one's attribute here is its ``<NAME>``. A value comes from the
process environment, else the Argus suite file; blank is unset. What picks the signing key (:class:`EnvOnly`) comes from
the environment alone. The last two sections are suite-wide names that
argus-cortex reads for mint (``peers``, ``gpu``, ``net``).

Not here: what ``make deploy`` gives Foundry (``deploy.env.example``), compose's own variables (compose.yaml), and
``ARGUS_BUILD`` and ``ARGUS_PEER``, which describe one container and are read by cortex's ``install_health``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from argus_cortex.peers import peer_env, peer_token_env
from argus_cortex.settings import Setting, service_env

_ACCESS = "Access (argus-mint serve)"
_SIGNING = "Signing and sending"
_CHAIN = "Chain and metadata"
_BACKENDS = "Backends"
_FILES = "Files"
_MODERATION = "Moderation"
_TRAINING = "Training an identity's LoRA (docs/projects.md#training-an-identity)"
_SUITE = "Other Argus services (suite-wide: they can live once in the suite file)"
_GPU = "GPU leases for the bio writer (suite-wide)"


class EnvOnly(Setting):
    """A setting read from mint's own environment, never the suite file.

    Every Argus container on the host can read that file, so a signing key must not live there. An account in it
    would also win over the signer key in mint's environment, and mint would sign with a key nobody chose for it.
    """

    def get(self) -> str | None:
        return os.environ.get(self.name, "").strip() or self.default

    def source(self) -> str | None:
        if os.environ.get(self.name, "").strip():
            return f"env:{self.name}"
        return "default" if self.default is not None else None


def _mint(name: str, help: str, cls: type[Setting] = Setting, **kw: Any) -> Setting:  # noqa: A002 - Setting's own field name
    return cls(service_env("mint", name), help, **kw)


# ── Access ───────────────────────────────────────────────────────────
MODERATOR_TOKEN = _mint(
    "MODERATOR_TOKEN",
    "The moderator's bearer token, a long random string: creates drafts, moderates, publishes.\n"
    "Unset: every route that needs it answers 403.",
    secret=True,
    section=_ACCESS,
)
POSTER_TOKEN = _mint(
    "POSTER_TOKEN",
    "argus-herald's token: records posts of approved teasers and nothing else. It must differ from the moderator's.",
    secret=True,
    section=_ACCESS,
)
SIWE_DOMAIN = _mint(
    "SIWE_DOMAIN",
    "The UI's host[:port], as wallets show it: owners sign in there to review. Unset: owner review is off.",
    example="localhost:3108",
    section=_ACCESS,
)
SIWE_URI = _mint(
    "SIWE_URI",
    "The URI in the sign-in message. Unset: https://<the SIWE domain>.",
    example="http://localhost:3108",
    section=_ACCESS,
)
CORS_ORIGINS = _mint(
    "CORS_ORIGINS",
    "Browser origins that may call the API, comma-separated; '*' is refused. `serve --cors` overrides it.",
    default="http://localhost:3000,http://127.0.0.1:3000,http://localhost:3108,http://127.0.0.1:3108",
    section=_ACCESS,
)
TRUSTED_HOSTS = _mint(
    "TRUSTED_HOSTS",
    "Host names (no port) this server is reached by, comma-separated. A request under any other name is a 403, reads\n"
    "included (DNS-rebinding guard). An IP, localhost, mint and argus-mint need no entry.",
    example="mint.example.org",
    section=_ACCESS,
)
WRITE_HOSTS = _mint(
    "WRITE_HOSTS",
    "Host names (no port) whose served pages may perform unsafe writes, comma-separated. Separate from\n"
    "ARGUS_MINT_TRUSTED_HOSTS so a rebound host cannot write.",
    section=_ACCESS,
)
READ_ONLY = _mint(
    "READ_ONLY",
    "1 refuses every write. 1/0, true/false, yes/no or on/off; anything else stops startup.",
    default="0",
    section=_ACCESS,
)

# ── Signing ──────────────────────────────────────────────────────────
ACCOUNT = _mint(
    "ACCOUNT",
    "The Foundry keystore that signs vouchers and sends transactions: a name in the keystore directory, or a path.\n"
    "It wins over the raw signer key. Read from mint's own environment only, never the suite file.",
    cls=EnvOnly,
    example="deployer",
    section=_SIGNING,
)
KEYSTORE_PASSWORD_FILE = _mint(
    "KEYSTORE_PASSWORD_FILE",
    "For unattended use: the path of a file holding the keystore's password (mode 600). Unset: the CLI asks for it.\n"
    "Read from mint's own environment only, never the suite file.",
    cls=EnvOnly,
    section=_SIGNING,
)
KEYSTORE_DIR = _mint(
    "KEYSTORE_DIR",
    "Where keystores are looked up. Read from mint's own environment only, never the suite file.",
    cls=EnvOnly,
    default="~/.foundry/keystores",
    section=_SIGNING,
)
SIGNER_KEY = _mint(
    "SIGNER_KEY",
    "A raw 0x private key, for hosts whose secret store hands out environment variables. Prefer a keystore.\n"
    "Read from mint's own environment only: every Argus container on the host can read the suite file.",
    cls=EnvOnly,
    secret=True,
    section=_SIGNING,
)
RPC_URL = _mint(
    "RPC_URL",
    "The CLI's JSON-RPC URL. Unset: the network's public endpoints. A provider's URL often carries an API key.",
    secret=True,
    section=_SIGNING,
)

# ── Chain and metadata ───────────────────────────────────────────────
NETWORK = _mint("NETWORK", "The server's network: base, base-sepolia or anvil.", default="base-sepolia", section=_CHAIN)
CARD = _mint("CARD", "Address (0x...) of the Card contract the vouchers are for.", section=_CHAIN)
CONSUMER = _mint("CONSUMER", "The consumer named in card metadata.", default="argus-mint", section=_CHAIN)
VOUCHER_TTL = _mint("VOUCHER_TTL", "Seconds a signed voucher stays valid.", default="3600", section=_CHAIN)

# ── Backends ─────────────────────────────────────────────────────────
DARKROOM_URL = _mint(
    "DARKROOM_URL",
    "argus-darkroom, which renders. Read before the suite-wide ARGUS_DARKROOM_URL; `off` leaves it unconfigured.\n"
    "In compose's container 127.0.0.1 is the container itself: leave this out there to reach darkroom on the host.",
    example="http://127.0.0.1:8106",
    section=_BACKENDS,
)
POLICY = _mint("POLICY", "darkroom's enforcing policy; `default` is the SFW one.", default="default", section=_BACKENDS)
WRITER_URL = _mint(
    "WRITER_URL",
    "The bio writer: an Ollama. A GPU lease's node replaces it.",
    example="https://<GPU_HOST>:11434",
    section=_BACKENDS,
)
WRITER_KEY = _mint(
    "WRITER_KEY",
    "The bio writer's bearer token, sent only to the writer's URL, and only over https, to loopback, or to a host in\n"
    "ARGUS_PLAIN_HTTP_KEY_HOSTS.",
    secret=True,
    section=_BACKENDS,
)
IPFS_API = _mint(
    "IPFS_API",
    "The Kubo RPC that pins images and metadata (`make ipfs` starts one). It is an admin API: keep it on loopback.\n"
    "Leave this out under compose, which finds Kubo by its service name.",
    example="http://127.0.0.1:5001",
    section=_BACKENDS,
)

# ── Files ────────────────────────────────────────────────────────────
DRAFTS_DIR = _mint(
    "DRAFTS_DIR",
    "Drafts and their published vouchers. The image sets this, the samples, backgrounds, anchors and training\n"
    "directories under /data, and the reviewed files' under /app: leave them out of the .env compose reads.",
    default="drafts",
    section=_FILES,
)
SAMPLES_DIR = _mint("SAMPLES_DIR", "Sample jobs.", default="samples", section=_FILES)
LIBRARY_DIR = _mint(
    "LIBRARY_DIR", "Pre-rendered portraits (`argus-mint library build`).", default="library", section=_FILES
)
TEMPLATES_DIR = _mint("TEMPLATES_DIR", "Reviewed templates.", default="templates", section=_FILES)
FRAMES_DIR = _mint("FRAMES_DIR", "Reviewed frames.", default="frames", section=_FILES)
BIOS_DIR = _mint("BIOS_DIR", "Reviewed bio templates.", default="bios", section=_FILES)
PROJECTS_DIR = _mint("PROJECTS_DIR", "Teaser projects (docs/projects.md).", default="projects", section=_FILES)
BACKGROUNDS_DIR = _mint(
    "BACKGROUNDS_DIR",
    "Rendered scene backgrounds and their reviews. Keep it outside the repository.",
    default="backgrounds",
    section=_FILES,
)
ANCHORS_DIR = _mint(
    "ANCHORS_DIR",
    "Each project's anchors of posted teasers, and their trees. Keep it outside the repository, and back it up.",
    default="anchors",
    section=_FILES,
)

# ── Moderation ───────────────────────────────────────────────────────
AUTO_MODERATE = _mint(
    "AUTO_MODERATE",
    "1: the platform's checks approve as the moderator when all pass; the owner still reviews. Values as READ_ONLY's.",
    default="0",
    section=_MODERATION,
)
BLOCKLIST = _mint("BLOCKLIST", "A file of extra word-filter terms, one per line.", section=_MODERATION)
SPOILERS = _mint(
    "SPOILERS",
    "The private spoiler list, outside any repository (mode 600). Hits are reported by rule number only.",
    section=_MODERATION,
)
CONSENT_DIR = _mint(
    "CONSENT_DIR",
    "Consent records (<release_sha256>.json) for references of real people. Private: never served.\n"
    "Unset: a reference showing a real person is refused.",
    section=_MODERATION,
)

# ── Training ─────────────────────────────────────────────────────────
CURATOR_URL = _mint(
    "CURATOR_URL",
    "argus-curator, which selects the images. All the URLs and directories in this section, darkroom and the moderator\n"
    "token turn on capabilities.identity_training. Each URL falls back to the suite-wide ARGUS_<PEER>_URL.",
    example="http://localhost:8101",
    section=_TRAINING,
)
LENS_URL = _mint("LENS_URL", "argus-lens, which captions them.", example="http://localhost:8100", section=_TRAINING)
FORGE_URL = _mint(
    "FORGE_URL",
    "argus-forge, which trains, and only where training is enabled (the trusted GPU host).",
    example="http://localhost:8103",
    section=_TRAINING,
)
PROOF_URL = _mint(
    "PROOF_URL",
    "argus-proof, which evaluates the LoRA; it also scores each embodied teaser (capabilities.identity_check).",
    example="http://localhost:8104",
    section=_TRAINING,
)
LENS_TOKEN = _mint(
    "LENS_TOKEN", "Mint's own name for lens's API token, ahead of the suite-wide one.", secret=True, section=_TRAINING
)
PROOF_API_TOKEN = _mint(
    "PROOF_API_TOKEN",
    "Mint's own name for proof's API token, ahead of the suite-wide one.",
    secret=True,
    section=_TRAINING,
)
TRAINING_DIR = _mint(
    "TRAINING_DIR",
    "Training records and candidates. Keep it outside the repository.",
    default="training",
    section=_TRAINING,
)
TRAINING_EXPORTS_DIR = _mint(
    "TRAINING_EXPORTS_DIR",
    "The exports volume, as mint sees it: curator's export root, forge's export root and proof's exports directory.",
    section=_TRAINING,
)
LORAS_DIR = _mint(
    "LORAS_DIR",
    "The loras/ directory darkroom (ComfyUI) and proof load from, as mint sees it.",
    section=_TRAINING,
)

# ── Suite-wide: read by argus-cortex's peers ─────────────────────────
_PEERS = ("darkroom", "curator", "lens", "forge", "proof")
SUITE_URLS = tuple(
    Setting(
        peer_env(peer),
        f"argus-{peer}'s URL, for every service on this host. `off` leaves it unconfigured; a value that is not an\n"
        "http(s) URL stops startup.",
        section=_SUITE,
    )
    for peer in _PEERS
)
LENS_API_TOKEN = Setting(
    peer_token_env("lens"),
    "lens's API token, sent to lens only. The old name is read ahead of this one.",
    aliases=("LENS_API_TOKEN",),
    secret=True,
    section=_SUITE,
)
SUITE_SETTINGS = (
    *SUITE_URLS,
    LENS_API_TOKEN,
    *(
        Setting(peer_token_env(peer), f"{peer}'s API token, sent to {peer} only.", secret=True, section=_SUITE)
        for peer in ("curator", "forge", "proof")
    ),
    Setting(
        "ARGUS_PLAIN_HTTP_KEY_HOSTS",
        "Hosts (host or host:port, comma-separated) that may be sent a token or key over plain http, besides loopback.\n"
        "Prefer https; list only a host on a private network you trust.",
        section=_SUITE,
    ),
)

# ── Suite-wide: read by argus-cortex's gpu ───────────────────────────
GPU_SETTINGS = (
    Setting(
        "ARGUS_GPU_BROKER_URL",
        "The vramstoker GPU broker. The URL alone switches leases on (unset: none); the tenant comes from\n"
        "gpu-tenant.yaml. Mint leases only for the bio writer's model; darkroom takes its own for renders.",
        example="https://<BROKER_HOST>:8120",
        section=_GPU,
    ),
    Setting(
        "ARGUS_GPU_BROKER_TOKEN",
        "The broker's shared caller token, sent only over https, to loopback, or to a host in ARGUS_PLAIN_HTTP_KEY_HOSTS.",
        secret=True,
        section=_GPU,
    ),
    Setting(
        "ARGUS_GPU_BROKER_FALLBACK",
        "What to use when the broker can't be reached: none, or lease (a local lock). Unset: lease; compose sets none.",
        example="none",
        section=_GPU,
    ),
    Setting(
        "ARGUS_GPU_COORDINATOR", "none turns leases off, even with a broker URL set.", example="none", section=_GPU
    ),
)

OWN_SETTINGS = tuple(v for v in list(globals().values()) if isinstance(v, Setting) and v is not LENS_API_TOKEN)
"""Mint's own variables: every ``ARGUS_MINT_*`` above, in order."""

SETTINGS = (*OWN_SETTINGS, *SUITE_SETTINGS, *GPU_SETTINGS)
"""Every setting above, in the order of the generated file."""

CLI_SETTINGS = (
    POLICY, ACCOUNT, RPC_URL, IPFS_API, WRITER_URL, CONSUMER, CARD, VOUCHER_TTL, DRAFTS_DIR, ANCHORS_DIR, BACKGROUNDS_DIR,
)  # fmt: skip
"""The settings that are also the ``envvar`` of a CLI option, which Typer reads from the process environment itself."""


def read(setting: Setting, env: Mapping[str, str] | None = None) -> str:
    """*setting*'s value, ``""`` when it is unset and has no default. With *env*, from that mapping alone."""
    value = setting.get() if env is None else env.get(setting.name, "").strip() or setting.default
    return value or ""

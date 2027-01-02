"""``argus-mint serve``: the draft → review → publish flow over HTTP, and who may do what."""

from __future__ import annotations

import io
import json
import os
import socket
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
import structlog
import yaml
from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi.testclient import TestClient
from PIL import Image

import argus_mint
from argus_mint import wire
from argus_mint.cards import CardDraft, DraftError, DraftStore
from argus_mint.pin import LocalPinner
from argus_mint.render import GenResult
from argus_mint.server import Settings, create_app, probe

from .conftest import shown_image
from .test_frames import ART, _frame

TOKEN = "s3cret-moderator"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SIGNER = Account.from_key("0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")
CARD = "0x5FbDB2315678afecb367f032d93F642f64180aa3"


class FakeDarkroom:
    def generate(self, req):
        return GenResult.ok(ART, ref="rec1", version="0.1.3")

    def check_text(self, text):
        return True, ""


def _schema_defs():
    return json.loads((Path(__file__).resolve().parents[1] / "schema" / "mint-wire.schema.json").read_text())["$defs"]


class FakeWriter:
    def write(self, *, model, system, prompt, temperature, max_tokens):
        return "{name} polishes a lyrical lute."


@pytest.fixture
def owner():
    return Account.create()


@pytest.fixture
def setup(tmp_path, template_doc):
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "t.yaml").write_text(yaml.safe_dump(template_doc))
    fdir = tmp_path / "frames"
    fdir.mkdir()
    _frame(fdir)
    (tmp_path / "bios").mkdir()
    (tmp_path / "projects").mkdir()
    (tmp_path / "bios" / "b.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "test-bio",
                "version": 1,
                "status": "approved",
                "approved_by": "r",
                "approved_at": "2026-11-09",
                "model": "mistral-nemo",
                "system": "Lyrical.",
                "prompt": "About {{name}}, a {role}.",
            }
        )  # fmt: skip
    )

    def make(darkroom=None, **over):
        cfg = Settings(
            drafts_dir=tmp_path / "drafts", samples_dir=tmp_path / "samples", library_dir=tmp_path / "library", templates_dir=tmp_path / "templates", frames_dir=fdir,
            bios_dir=tmp_path / "bios", projects_dir=tmp_path / "projects", darkroom_url="http://darkroom", writer_url="http://writer",
            ipfs_api="http://ipfs", network="base-sepolia", card=CARD, moderator_token=TOKEN,
            siwe_domain="assay.example", **over,
        )  # fmt: skip
        app = create_app(
            cfg, darkroom=darkroom or FakeDarkroom(), writer=FakeWriter(), pinner=LocalPinner(), signer=SIGNER,
            probe_fn=lambda url: True,
        )  # fmt: skip
        return TestClient(app)

    return make


def _create(c, owner, headers=AUTH, **over):
    body = {
        "template": {"id": "test-portrait", "version": 1},
        "variables": {"role": "ranger", "colour": "none", "pose": "standing"},
        "seed": 7, "asset": "unit-17", "to": owner.address, "name": "Hana",
        "frame": {"id": "test-frame", "version": 1}, "bio": {"id": "test-bio", "version": 1},
    } | over  # fmt: skip
    return c.post("/drafts", json=body, headers=headers)


def _owner_review(c, draft_id, wallet, approve=True):
    ch = c.post(f"/drafts/{draft_id}/challenge", json={"approve": approve}).json()
    sig = wallet.sign_message(encode_defunct(text=ch["message"])).signature.hex()
    return c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "owner", "approve": approve, "message": ch["message"], "signature": sig},
    )


def test_health_and_catalogue(setup):
    c = setup()
    h = c.get("/health").json()
    assert c.get("/templates").json()[0]["combinations"] == 8 and c.get("/templates").json()[0]["file"] == "t.yaml"
    assert all(
        v
        for k, v in h["capabilities"].items()
        if k not in ("auto_moderate", "library", "check_templates", "identity_training", "identity_check")
    )
    assert h["capabilities"]["identity_training"] is False  # no curator, lens, forge or proof here
    assert [t["template"]["id"] for t in c.get("/templates").json()] == ["test-portrait"]
    frames = c.get("/frames").json()
    assert frames[0]["width"] == 300 and set(frames[0]["frame"]["texts"]) == {"name", "bio"}
    assert c.get("/frames/test-frame/1/overlay").headers["content-type"] == "image/png"
    assert c.get("/bios").json()[0]["bio"]["id"] == "test-bio"


def test_health_is_a_service_health_with_every_old_field(setup):
    from argus_cortex.service import ServiceHealth

    from argus_mint.wire import WIRE_VERSION, Capabilities, Health

    c = setup()
    r = c.get("/health")
    body = r.json()
    assert r.status_code == 200
    # what the UIs read today: the same names and values
    assert body["service"] == "argus-mint" and body["version"] == argus_mint.__version__
    assert body["wire_version"] == WIRE_VERSION and body["read_only"] is False
    assert body["network"] == "base_sepolia" and body["chain_id"] == 84532 and body["card"] == CARD
    assert body["reviewers"] == ["moderator", "owner"]
    assert body["backends"] == {"darkroom": True, "writer": True, "ipfs": True}
    # capabilities: every name of wire.Capabilities, in its order, each a boolean
    caps = body["capabilities"]
    assert list(caps) == list(Capabilities.model_fields) and all(type(v) is bool for v in caps.values())
    # the suite's contract, and mint's own wire model, both accept the body as it is
    health = ServiceHealth.model_validate(body)
    assert health.status == "ok" and health.wire == {"wire_version": WIRE_VERSION}
    assert set(health.capability_names) == {name for name, on in caps.items() if on}
    assert set(health.checks) == {"darkroom", "writer", "ipfs"} and all(ch.ok for ch in health.checks.values())
    assert Health.model_validate(body).status == "ok"
    # a probe from another service skips the dependency checks, and still gets mint's own fields
    shallow = c.get("/health?checks=0").json()
    assert shallow["checks"] == {} and shallow["status"] == "ok" and shallow["backends"] == body["backends"]


def test_health_stays_200_and_says_degraded_when_a_configured_backend_is_down(tmp_path):
    cfg = Settings(
        drafts_dir=tmp_path / "d", darkroom_url="http://darkroom.test:1", ipfs_api="", writer_url="",
        templates_dir=tmp_path / "t", frames_dir=tmp_path / "f", bios_dir=tmp_path / "b",
    )  # fmt: skip
    seen = []
    c = TestClient(create_app(cfg, probe_fn=lambda url: seen.append(url) or False))
    r = c.get("/health")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "degraded"
    assert body["backends"] == {"darkroom": False, "writer": False, "ipfs": False}
    assert set(body["checks"]) == {"darkroom"} and body["checks"]["darkroom"]["ok"] is False  # only what is configured
    assert set(seen) == {"http://darkroom.test:1/health?checks=0"}  # a sibling is asked without its own checks
    assert c.get("/health", params={"checks": "0"}).json()["status"] == "ok"
    ro = TestClient(create_app(Settings(drafts_dir=tmp_path / "d", read_only=True), probe_fn=lambda url: False))
    assert ro.get("/health").json()["read_only"] is True and ro.get("/health").json()["status"] == "ok"


def test_health_is_not_in_the_openapi_document(setup):
    # install_health registers the route outside it. Clients take Health from schema/mint-wire.schema.json.
    assert "/health" not in setup().get("/openapi.json").json()["paths"]


def test_full_flow(setup, owner, monkeypatch):
    c = setup()
    monkeypatch.setattr(argus_mint, "__version__", "0.0.1-created")
    r = _create(c, owner)
    assert r.status_code == 201, r.text
    d = r.json()
    draft_id = d["id"]
    assert d["status"] == "pending" and d["awaiting"] == ["moderator", "owner"]
    assert d["draft"]["bio"]["text"] == "Hana polishes a lyrical lute."
    # which argus-mint (and darkroom) made it, read from the draft, not the server running now (#34)
    monkeypatch.setattr(argus_mint, "__version__", "9.9.9-running")
    assert d["draft"]["made_with"] == {"argus-mint": "0.0.1-created", "darkroom": "0.1.3"}
    assert c.get(f"/drafts/{draft_id}").json()["draft"]["made_with"] == {
        "argus-mint": "0.0.1-created",
        "darkroom": "0.1.3",
    }
    assert c.get(f"/drafts/{draft_id}/image").content[:8] == b"\x89PNG\r\n\x1a\n"
    assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 409  # not reviewed

    r = c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "mod", "image_sha256": shown_image(c, draft_id)},
        headers=AUTH,
    )
    assert r.json()["awaiting"] == ["owner"]
    r = _owner_review(c, draft_id, owner)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert r.json()["draft"]["reviews"][1]["by"] == owner.address

    r = c.post(f"/drafts/{draft_id}/publish", json={"deadline": 1900000000}, headers=AUTH)
    assert r.status_code == 200, r.text
    pub = r.json()
    assert pub["status"] == "published" and pub["published"]["signer"] == SIGNER.address
    assert pub["published"]["metadata"]["provenance"]["bio"]["id"] == "test-bio"
    assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 409  # once
    listing = c.get("/drafts", params={"status": "published"}).json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == draft_id


def test_a_framed_cards_provenance_needs_its_unframed_art(setup, owner):
    r = _create(setup(), owner)
    assert r.status_code == 201, r.text
    draft = CardDraft.model_validate(r.json()["draft"])
    assert draft.frame is not None
    for missing in (None, ""):
        with pytest.raises(DraftError, match="unframed art"):
            draft.provenance(missing)
    cid = "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
    assert draft.provenance(cid).art == f"ipfs://{cid}"


def test_settings_repr_hides_tokens_and_keys():
    cfg = Settings(writer_key="writer-secret", moderator_token="mod-secret", poster_token="post-secret")
    text = repr(cfg)
    assert "writer-secret" not in text and "mod-secret" not in text and "post-secret" not in text


def test_an_expired_challenge_is_refused_even_when_the_signed_message_omits_expiry(setup, owner, monkeypatch):
    from datetime import timedelta

    from argus_mint import server as server_mod

    c = setup()
    draft_id = _create(c, owner).json()["id"]
    ch = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).json()
    stripped = "\n".join(line for line in ch["message"].split("\n") if not line.startswith("Expiration Time:"))
    later = server_mod.datetime.now(UTC) + timedelta(minutes=11)

    class Later(server_mod.datetime):
        @classmethod
        def now(cls, tz=None):
            return later if tz is None else later.astimezone(tz)

    monkeypatch.setattr(server_mod, "datetime", Later)
    sig = owner.sign_message(encode_defunct(text=stripped)).signature.hex()
    r = c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "owner", "approve": True, "message": stripped, "signature": sig},
    )
    assert r.status_code == 401 and "expired" in r.json()["detail"]


def test_owner_must_sign_with_the_cards_wallet(setup, owner):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    stranger = Account.create()
    assert _owner_review(c, draft_id, stranger).status_code == 401  # the challenge names the card's wallet

    ch = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).json()
    sig = owner.sign_message(encode_defunct(text=ch["message"])).signature.hex()
    as_reject = {"role": "owner", "approve": False, "message": ch["message"], "signature": sig}
    assert c.post(f"/drafts/{draft_id}/review", json=as_reject).status_code == 401  # signed "approve"
    as_approve = as_reject | {"approve": True}
    assert c.post(f"/drafts/{draft_id}/review", json=as_approve).status_code == 401  # nonce already used
    assert _owner_review(c, draft_id, owner).status_code == 200


def _signed_review(c, draft_id, wallet, message):
    sig = wallet.sign_message(encode_defunct(text=message)).signature.hex()
    body = {"role": "owner", "approve": True, "message": message, "signature": sig}
    return c.post(f"/drafts/{draft_id}/review", json=body)


@pytest.mark.parametrize("changed", ["domain", "chain", "statement", "image"])
def test_the_owner_must_sign_the_very_challenge_that_was_issued(setup, owner, changed):
    """The owner's own wallet and a live nonce, on a message a page altered before it was signed."""
    c = setup()
    d = _create(c, owner).json()
    message = c.post(f"/drafts/{d['id']}/challenge", json={"approve": True}).json()["message"]
    old, new = {
        "domain": ("assay.example wants", "evil.example wants"),
        "chain": ("Chain ID: 84532", "Chain ID: 1"),
        "statement": ("Approve the card", "Reject the card"),
        "image": (d["draft"]["image_sha256"], "0" * 64),
    }[changed]
    assert old in message
    assert _signed_review(c, d["id"], owner, message.replace(old, new)).status_code == 401
    assert c.get(f"/drafts/{d['id']}").json()["draft"]["reviews"] == []


def test_a_stranger_cant_put_their_own_wallet_in_the_challenge(setup, owner):
    c = setup()
    draft_id, stranger = _create(c, owner).json()["id"], Account.create()
    message = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).json()["message"]
    r = _signed_review(c, draft_id, stranger, message.replace(owner.address, stranger.address))
    assert r.status_code == 403 and c.get(f"/drafts/{draft_id}").json()["draft"]["reviews"] == []


def test_a_challenge_for_an_image_since_redrawn_is_refused(setup, owner):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    message = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).json()["message"]
    assert _edit_as_owner(c, draft_id, owner, {"name": "Someone else"}).status_code == 200
    assert _signed_review(c, draft_id, owner, message).status_code == 401


def test_a_challenge_refuses_a_cors_allowed_origin_that_does_not_match_siwe_domain(setup, owner):
    c = setup(cors_origins=("https://assay.example", "https://assay.example:443", "https://other.example"))
    draft_id = _create(c, owner).json()["id"]
    # Another CORS-allowed browser origin cannot request a challenge for assay.example.
    other = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}, headers={"Origin": "https://other.example"})
    assert other.status_code == 403 and "ARGUS_MINT_SIWE_DOMAIN" in other.json()["detail"]
    # The configured SIWE domain origin (and server-to-server calls without Origin) still succeed.
    same = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}, headers={"Origin": "https://assay.example"})
    assert same.status_code == 200
    same_default_port = c.post(
        f"/drafts/{draft_id}/challenge", json={"approve": True}, headers={"Origin": "https://assay.example:443"}
    )
    assert same_default_port.status_code == 200
    no_origin = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True})
    assert no_origin.status_code == 200


def test_tokens_and_roles(setup, owner):
    c = setup()
    assert _create(c, owner).status_code == 201
    assert _create(c, owner, headers={"Authorization": "Bearer wrong"}).status_code == 401
    draft_id = c.get("/drafts").json()["items"][0]["id"]
    no_token = c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "x", "image_sha256": shown_image(c, draft_id)},
    )
    assert no_token.status_code == 401
    owner_without_signature = c.post(f"/drafts/{draft_id}/review", json={"role": "owner", "approve": True})
    assert owner_without_signature.status_code == 422


def test_a_cli_review_and_a_served_one_at_the_same_moment_are_both_kept(setup, owner, tmp_path, monkeypatch):
    """Both read the draft before either writes, unless each holds it: the second write would drop the first."""
    from typer.testing import CliRunner

    from argus_mint import cli

    c = setup()
    draft_id = _create(c, owner).json()["id"]
    read, review = threading.Event(), cli.review
    served = {}

    def slow_review(*args, **kw):  # the CLI has read the draft and not yet written it
        read.set()
        http.join(timeout=1)
        return review(*args, **kw)

    def over_http():
        assert read.wait(10)
        body = {"role": "moderator", "approve": True, "by": "mod-1", "image_sha256": seen}
        served["status"] = c.post(f"/drafts/{draft_id}/review", json=body, headers=AUTH).status_code

    seen = shown_image(c, draft_id)
    monkeypatch.setattr(cli, "review", slow_review)
    http = threading.Thread(target=over_http)
    http.start()
    args = ["review", str(tmp_path / "drafts" / draft_id), "--as", "owner", "--by", owner.address, "--approve"]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    http.join(timeout=10)
    assert served["status"] == 200
    d = c.get(f"/drafts/{draft_id}").json()
    assert {r["role"] for r in d["draft"]["reviews"]} == {"moderator", "owner"} and d["status"] == "approved"


def test_a_draft_the_cli_published_while_the_server_pinned_it_is_not_published_twice(
    setup, owner, tmp_path, monkeypatch
):
    from argus_mint import server

    c = setup()
    draft_id = _create(c, owner).json()["id"]
    c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "m", "image_sha256": shown_image(c, draft_id)},
        headers=AUTH,
    )
    assert _owner_review(c, draft_id, owner).json()["status"] == "approved"
    publish = server.publish

    def meanwhile(*args, **kw):
        store.save_published(draft_id, {"signer": "the CLI"})
        return publish(*args, **kw)

    store = DraftStore(tmp_path / "drafts")
    monkeypatch.setattr(server, "publish", meanwhile)
    r = c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH)
    assert r.status_code == 409 and "already published" in r.json()["detail"]
    assert store.published(draft_id) == {"signer": "the CLI"}


def test_rejection_and_bad_requests(setup, owner):
    c = setup()
    assert _create(c, owner, template={"id": "nope", "version": 1}).status_code == 404
    assert _create(c, owner, texts={"stats": "3/2"}).status_code == 422  # the test frame has no stats slot
    assert _create(c, owner, variables={"role": "wizard", "colour": "none", "pose": "standing"}).status_code == 422
    bad = "/drafts/NOT-A-DRAFT-ID"
    assert c.get(bad).status_code == c.post(f"{bad}/publish", json={}, headers=AUTH).status_code == 400
    assert _moderate(c, "NOT-A-DRAFT-ID", image_sha256="0" * 64).status_code == 400
    assert c.post("/drafts/no-such-draft/publish", json={}, headers=AUTH).status_code == 404
    draft_id = _create(c, owner).json()["id"]
    r = c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": False, "by": "m", "note": "no", "image_sha256": shown_image(c, draft_id)},
        headers=AUTH,
    )
    assert r.json()["status"] == "rejected"
    assert c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).status_code == 409


def test_cross_site_writes_and_read_only(setup, owner):
    c = setup()
    evil = c.post("/drafts", json={}, headers=AUTH | {"Origin": "https://evil.example"})
    assert evil.status_code == 403
    ro = setup(read_only=True)
    assert ro.get("/health").json()["capabilities"] == {
        "create_drafts": False, "write_bios": False, "moderate": False, "owner_review": False, "publish": False,
        "sample": False, "review_catalogue": False, "edit_text": False, "auto_moderate": False, "library": False,
        "check_templates": False, "author_catalogue": False, "backgrounds": False, "teasers": False, "post": False,
        "identity_training": False, "identity_check": False,
    }  # fmt: skip
    assert _create(ro, owner).status_code == 403


def test_settings_from_env():
    s = Settings.from_env({"ARGUS_MINT_CORS_ORIGINS": "https://a, https://b", "ARGUS_MINT_READ_ONLY": "1"})
    assert s.cors_origins == ("https://a", "https://b") and s.read_only is True


@pytest.mark.parametrize("name", ["READ_ONLY", "AUTO_MODERATE"])
def test_a_flag_is_on_or_off_and_a_typo_stops_startup(name):
    def read(value):
        return getattr(Settings.from_env({f"ARGUS_MINT_{name}": value}), name.lower())

    assert all(read(v) for v in ("1", "true", "YES", "on"))
    assert not any(read(v) for v in ("0", "false", "no", "OFF", ""))
    with pytest.raises(ValueError, match=f"ARGUS_MINT_{name}"):
        read("enabled")


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"cors_origins": ("https://a", "*")}, "CORS_ORIGINS may not be"),
        ({"voucher_ttl": 0}, "VOUCHER_TTL"),
        ({"siwe_domain": "https://ui.example"}, "SIWE_DOMAIN"),
        ({"siwe_domain": "ui.example", "siwe_uri": "ui.example"}, "SIWE_URI"),
    ],
)
def test_a_setting_that_cant_work_stops_startup(tmp_path, over, message):
    with pytest.raises(ValueError, match=message):
        create_app(Settings(drafts_dir=tmp_path, **over))


def test_publish_is_offered_only_with_a_signer_that_is_there(tmp_path, monkeypatch):
    def offered(**over):
        cfg = Settings(drafts_dir=tmp_path, moderator_token=TOKEN, card=CARD, **over)
        app = create_app(cfg, pinner=LocalPinner(), probe_fn=lambda url: True)
        return TestClient(app).get("/health").json()["capabilities"]["publish"]

    monkeypatch.setenv("ARGUS_MINT_KEYSTORE_DIR", str(tmp_path))
    monkeypatch.setenv("ARGUS_MINT_SIGNER_KEY", " ")
    assert offered() is False
    monkeypatch.setenv("ARGUS_MINT_SIGNER_KEY", SIGNER.key.hex())
    assert offered() is True
    assert offered(account="deployer") is False  # the account comes first, and there is no such keystore
    (tmp_path / "deployer").write_text("{}")
    assert offered(account="deployer") is True
    # A path that can't even be checked is no signer; the other capabilities are still served.
    assert offered(account="~no-such-user-here/key") is False
    assert offered(account="x" * 300) is False


def test_a_port_that_does_not_speak_http_is_a_backend_that_is_down():
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def answer():
            conn, _peer = listener.accept()
            with conn:
                conn.recv(1024)
                conn.sendall(b"SSH-2.0-x\r\n")

        t = threading.Thread(target=answer, daemon=True)
        t.start()
        assert probe(f"http://127.0.0.1:{listener.getsockname()[1]}/") is False
        t.join(timeout=5)


PEERS = ("darkroom", "curator", "lens", "forge", "proof")


@pytest.mark.parametrize("peer", PEERS)
def test_a_peer_url_is_mints_own_variable_then_the_suite_wide_one(peer, monkeypatch):
    own, suite = f"ARGUS_MINT_{peer.upper()}_URL", f"ARGUS_{peer.upper()}_URL"
    assert getattr(Settings.from_env(), f"{peer}_url") == ""  # neither set: not configured
    monkeypatch.setenv(suite, "http://suite.test:1/")
    assert getattr(Settings.from_env(), f"{peer}_url") == "http://suite.test:1"
    monkeypatch.setenv(own, "http://own.test:2")
    assert getattr(Settings.from_env(), f"{peer}_url") == "http://own.test:2"  # mint's own variable wins
    monkeypatch.setenv(own, "")  # compose's ${VAR:-}: blank falls through
    assert getattr(Settings.from_env(), f"{peer}_url") == "http://suite.test:1"
    monkeypatch.setenv(own, "off")  # opts mint out, whatever the suite says
    assert getattr(Settings.from_env(), f"{peer}_url") == ""


def test_a_peer_url_is_read_from_the_suite_file(tmp_path, monkeypatch):
    suite = tmp_path / "suite.env"
    suite.write_text("ARGUS_DARKROOM_URL=http://file.test:3\n")
    suite.chmod(0o600)
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    assert Settings.from_env().darkroom_url == "http://file.test:3"
    monkeypatch.setenv("ARGUS_DARKROOM_URL", "http://env.test:4")  # the environment wins over the file
    assert Settings.from_env().darkroom_url == "http://env.test:4"


@pytest.mark.parametrize("var", ["ARGUS_MINT_PROOF_URL", "ARGUS_PROOF_URL"])
def test_a_malformed_peer_url_stops_startup_and_is_not_echoed(var, monkeypatch):
    from argus_cortex.peers import PeerRefused

    monkeypatch.setenv(var, "/api/made-up-prefix")  # e.g. a browser path prefix under the same name
    with pytest.raises(PeerRefused) as refused:
        Settings.from_env()
    assert var in str(refused.value) and "made-up-prefix" not in str(refused.value)


def test_lens_token_is_mints_own_then_lenss_name_then_the_suite_wide_one(tmp_path, monkeypatch):
    """cortex ADR-0012: ARGUS_MINT_LENS_TOKEN, then LENS_API_TOKEN, then ARGUS_LENS_API_TOKEN, each from the
    environment and then the suite file. The token stays out of the settings and the client's repr."""
    from argus_mint.training_clients import LensClient

    def sent() -> str | None:
        return LensClient("https://lens.test")._auth.get("Authorization")

    suite = tmp_path / "suite.env"
    suite.write_text("ARGUS_LENS_API_TOKEN=suite-wide\n")
    suite.chmod(0o600)
    monkeypatch.setenv("ARGUS_ENV_FILE", str(suite))
    assert sent() == "Bearer suite-wide"
    suite.write_text("ARGUS_LENS_API_TOKEN=suite-wide\nLENS_API_TOKEN=from-file\n")
    assert sent() == "Bearer from-file"
    monkeypatch.setenv("LENS_API_TOKEN", "from-env")
    assert sent() == "Bearer from-env"
    monkeypatch.setenv("ARGUS_MINT_LENS_TOKEN", "mints-own")
    assert sent() == "Bearer mints-own"
    monkeypatch.setenv("ARGUS_MINT_LENS_TOKEN", "")  # compose's ${VAR:-}: blank falls through
    assert sent() == "Bearer from-env"
    cfg = Settings.from_env()
    assert "from-env" not in repr(cfg) and "from-env" not in repr(LensClient("https://lens.test"))


def test_a_mapping_passed_to_from_env_is_read_as_given(monkeypatch):
    monkeypatch.setenv("ARGUS_LENS_URL", "http://suite.test:1")
    s = Settings.from_env({"ARGUS_MINT_CURATOR_URL": "http://own.test:2"})
    assert s.curator_url == "http://own.test:2" and s.lens_url == ""


def test_mints_public_url_is_not_a_peer_variable(monkeypatch):
    # ARGUS_MINT_URL is where others (argus-herald, peer `mint`) find mint. Mint reads none of its peers from it.
    monkeypatch.setenv("ARGUS_MINT_URL", "http://mint.test:8108")
    assert Settings.from_env() == Settings.from_env({})


@pytest.mark.parametrize("blank", ["", " ", "\t"], ids=["empty", "space", "tab"])
def test_settings_treat_empty_variables_as_unset(blank):
    # compose's ${VAR:-} sets a variable to "" (and an .env line can leave whitespace): the defaults still apply.
    names = ("DRAFTS_DIR", "SAMPLES_DIR", "VOUCHER_TTL", "POLICY", "NETWORK", "CONSUMER")
    s = Settings.from_env({f"ARGUS_MINT_{n}": blank for n in names})
    assert s == Settings.from_env({})
    assert s.drafts_dir == Path("drafts") and s.voucher_ttl == 3600 and s.policy == "default"


def test_wire_schema_is_committed():
    from argus_cortex.wire import render_schema

    from argus_mint.wire import WIRE_MODELS, WIRE_VERSION

    committed = (Path(__file__).resolve().parents[1] / "schema" / "mint-wire.schema.json").read_text()
    assert committed == render_schema(WIRE_MODELS, title=f"argus-mint wire {WIRE_VERSION}")


def test_wire_schema_constrains_url_schemes():
    defs = _schema_defs()
    ext = defs["CreateDraft"]["properties"]["external_url"]["anyOf"][0]
    post = defs["PostRequest"]["properties"]["url"]["anyOf"][0]
    assert ext["pattern"] == r"^(https?://|ipfs://)"
    assert post["pattern"] == r"^https?://"


def test_wire_schema_constrains_auto_check_and_identity_check():
    defs = _schema_defs()
    ac = defs["AutoCheck"]
    assert ac["if"] == {"properties": {"passed": {"const": True}}, "required": ["passed"]}
    assert ac["then"] == {"properties": {"held": {"maxItems": 0}, "checks": {"minItems": 1}}}
    ic = defs["IdentityCheck"]
    rules = ic["allOf"]
    assert any(
        r["if"]["properties"]["outcome"].get("enum") == ["passed", "below"]
        and r["then"]["required"] == ["score", "min_score"]
        and r["then"]["properties"]["score"] == {"type": "number"}
        and r["then"]["properties"]["min_score"] == {"type": "number"}
        for r in rules
    )
    assert any(
        r["if"]["properties"]["outcome"].get("const") == "uncalibrated"
        and r["then"]["properties"]["score"] == {"type": "number"}
        and r["then"]["properties"]["min_score"] == {"type": "null"}
        for r in rules
    )
    assert any(
        r["if"]["properties"]["outcome"].get("enum") == ["skipped", "unavailable", "error"]
        and r["then"]["properties"]["score"] == {"type": "null"}
        for r in rules
    )


def test_get_drafts_skips_stray_file_matching_draft_id(setup, owner, tmp_path):
    c = setup()
    r = _create(c, owner)
    assert r.status_code == 201, r.text
    draft_id = r.json()["id"]
    (tmp_path / "drafts" / "a1b2c3d4e5f6a7b8").write_text("stray file", encoding="utf-8")
    listed = c.get("/drafts")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [draft_id]


def test_frame_font_rejects_traversal_and_is_documented(setup, tmp_path):
    c = setup()
    repo_root = Path(__file__).resolve().parents[1]
    font_bytes = (repo_root / "frames" / "fonts" / "CrimsonText-Regular.ttf").read_bytes()
    font_dir = tmp_path / "frames" / "fonts"
    font_dir.mkdir(exist_ok=True)
    (font_dir / "CrimsonText-Regular.ttf").write_bytes(font_bytes)
    frame_yaml = tmp_path / "frames" / "f.yaml"
    doc = yaml.safe_load(frame_yaml.read_text(encoding="utf-8"))
    doc["texts"]["name"]["font"] = "fonts/CrimsonText-Regular.ttf"
    frame_yaml.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")

    ok = c.get("/frames/test-frame/1/fonts/fonts/CrimsonText-Regular.ttf")
    assert ok.status_code == 200 and ok.content == font_bytes
    for raw, decoded in (("%2e%2e%2ff.yaml", "../f.yaml"), ("fonts/%2e%2e/%2e%2e/f.yaml", "fonts/../../f.yaml")):
        r = c.get(f"/frames/test-frame/1/fonts/{raw}")
        assert r.status_code == 404
        assert r.json()["detail"] == f"frame test-frame v1 names no font {decoded!r}"
    api_doc = (repo_root / "docs" / "api.md").read_text(encoding="utf-8")
    assert "GET /frames/{id}/{version}/fonts/{font}" in api_doc
    assert "loaded font map rather than the filesystem" in api_doc


def test_wire_schema_types_every_model():
    # A model_serializer (wrap) on a model turns it into a bare object in the schema, so clients
    # (argus-assay, argus-studio) lose its fields: wire 1.19's pose did that to RenderRequest and
    # TeaserRecord. Leave a field out with Field(exclude_if=...) instead.
    from argus_cortex.wire import render_schema

    from argus_mint.wire import WIRE_MODELS, WIRE_VERSION

    live = json.loads(render_schema(WIRE_MODELS, title=f"argus-mint wire {WIRE_VERSION}"))
    defs = live["$defs"]
    untyped = [name for name, d in defs.items() if d.get("type") == "object" and "properties" not in d]
    assert untyped == []


def _wait(c, job_id):
    import time

    for _ in range(200):
        job = c.get(f"/samples/{job_id}").json()
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.02)
    raise AssertionError("sample job did not finish")


def test_samples_render_drafts_to_local_jobs(setup, tmp_path):
    c = setup()
    t = tmp_path / "templates" / "t.yaml"
    t.write_text(t.read_text().replace("status: approved", "status: draft"))  # samples are for drafts
    body = {
        "template": {"id": "test-portrait", "version": 1}, "frame": {"id": "test-frame", "version": 1},
        "bio": {"id": "test-bio", "version": 1}, "count": 3, "variables": {"role": "ranger"}, "name": "Hana",
    }  # fmt: skip
    assert c.post("/samples", json=body).status_code == 401
    r = c.post("/samples", json=body, headers=AUTH)
    assert r.status_code == 202, r.text
    job = _wait(c, r.json()["id"])
    assert job["status"] == "done" and len(job["items"]) == 3
    assert all(i["variables"]["role"] == "ranger" and i["framed"] and i["bio"].startswith("Hana") for i in job["items"])
    assert c.get(f"/samples/{job['id']}/1/framed").content[:4] == b"\x89PNG"
    assert c.get("/samples").json()["total"] == 1
    assert c.post("/samples", json=body | {"variables": {"role": "wizard"}}, headers=AUTH).status_code == 422
    assert c.post("/samples", json=body | {"model": "not-allowed"}, headers=AUTH).status_code == 422  # not a job
    assert c.get("/samples/not-an-id").status_code == 400

    preview = {"art": {"sample": job["id"], "n": 1}, "name": "Hana", "bio": "A lyrical line."}
    r = c.post("/frames/test-frame/1/preview", json=preview)
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert c.post("/frames/test-frame/1/preview", json=preview | {"texts": {"stats": "1"}}).status_code == 422


def test_catalogue_decisions_edit_the_file(setup, tmp_path):
    c = setup()
    t = tmp_path / "templates" / "t.yaml"
    t.write_text(
        "# reviewed by a human\n"
        + t.read_text()
        .replace("status: approved", "status: draft  # draft | approved | retired")
        .replace("approved_by: reviewer\n", "")
        .replace("approved_at: '2026-11-08'\n", "")
    )
    url = "/templates/test-portrait/1/review"
    assert c.post(url, json={"decision": "approve", "by": "mod"}).status_code == 401
    assert c.post(url, json={"decision": "retire", "by": "mod"}, headers=AUTH).status_code == 409  # still a draft
    r = c.post(url, json={"decision": "approve", "by": "dragonhound_dev"}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    text = t.read_text()
    assert text.startswith("# reviewed by a human") and "# draft | approved | retired" in text  # comments kept
    assert 'approved_by: "dragonhound_dev"' in text and "approved_at: " in text
    approved_hash = r.json()["hash"]
    r = c.post(url, json={"decision": "retire", "by": "mod"}, headers=AUTH)
    assert r.json()["status"] == "retired" and r.json()["hash"] == approved_hash  # retiring keeps the hash
    assert (
        c.post("/frames/test-frame/1/review", json={"decision": "retire", "by": "m"}, headers=AUTH).json()["status"]
        == "retired"
    )
    assert c.post("/bios/nope/1/review", json={"decision": "approve", "by": "m"}, headers=AUTH).status_code == 404


def test_templates_are_checked_against_darkroom_before_approval(setup, tmp_path):
    assert setup().get("/templates/test-portrait/1/check").status_code == 503  # no check to ask for
    dark = FakeDarkroom()
    dark.problems = ["flux/f: takes no negative prompt"]
    dark.check_template = lambda t: dark.problems
    c = setup(darkroom=dark)
    assert c.get("/health").json()["capabilities"]["check_templates"] is True
    r = c.get("/templates/test-portrait/1/check").json()
    assert r == {"template": {"id": "test-portrait", "version": 1}, "ok": False, "problems": dark.problems}
    assert c.get("/templates/nope/1/check").status_code == 404
    t = tmp_path / "templates" / "t.yaml"
    t.write_text(
        t.read_text().replace("status: approved", "status: draft").replace("approved_by: reviewer\n", "")
        .replace("approved_at: '2026-11-08'\n", "")
    )  # fmt: skip
    url = "/templates/test-portrait/1/review"
    r = c.post(url, json={"decision": "approve", "by": "mod"}, headers=AUTH)
    assert r.status_code == 409 and "takes no negative prompt" in r.text and "status: draft" in t.read_text()
    dark.problems = []
    assert c.post(url, json={"decision": "approve", "by": "mod"}, headers=AUTH).json()["status"] == "approved"


@pytest.mark.parametrize("change", [("portrait of", "painting of"), ("id: test-portrait", "# note\nid: test-portrait")])
def test_an_approval_covers_only_the_file_that_was_checked(setup, tmp_path, change):
    """A template whose content or comments change while darkroom checks it stays a draft."""
    t = tmp_path / "templates" / "t.yaml"
    draft = t.read_text().replace("status: approved", "status: draft").replace("approved_by: reviewer\n", "")
    t.write_text(draft.replace("approved_at: '2026-11-08'\n", ""))
    dark = FakeDarkroom()
    dark.check_template = lambda _t: t.write_text(t.read_text().replace(*change)) and []
    r = setup(darkroom=dark).post(
        "/templates/test-portrait/1/review", json={"decision": "approve", "by": "mod"}, headers=AUTH
    )
    assert r.status_code == 409 and "changed while it was checked" in r.json()["detail"]
    assert "status: draft" in t.read_text()


def _edit_as_owner(c, draft_id, wallet, edit):
    ch = c.post(f"/drafts/{draft_id}/challenge", json={"action": "edit", "edit": edit}).json()
    sig = wallet.sign_message(encode_defunct(text=ch["message"])).signature.hex()
    return c.post(f"/drafts/{draft_id}/edit", json=edit | {"message": ch["message"], "signature": sig})


def test_free_text_never_reaches_a_model(setup, owner, tmp_path, monkeypatch):
    """A card's name, its display text and an owner's edits (name, bio, text) are drawn on the card and kept in
    its metadata; none reaches darkroom (a render or a text check) or the bio writer, on any path a card takes."""
    slot = {"x": 10, "y": 280, "width": 280, "height": 18, "size": 12}
    texts = {
        "name": {"x": 10, "y": 300, "width": 280, "height": 60, "size": 40, "colour": "#102030"},
        "bio": {"x": 10, "y": 362, "width": 280, "height": 50, "size": 20, "min_size": 10, "wrap": True},
        "class": slot,
    }
    _frame(tmp_path / "frames", texts=texts)
    renders: list[str] = []
    checks: list[str] = []
    bios: list[str] = []

    class Recording(FakeDarkroom):
        def generate(self, req):
            renders.append(req.model_dump_json())
            return super().generate(req)

        def check_text(self, text):
            checks.append(text)
            return super().check_text(text)

    def write(self, *, model, system, prompt, temperature, max_tokens):
        bios.append(json.dumps([model, system, prompt]))
        return "{name} polishes a lyrical lute."

    monkeypatch.setattr(FakeWriter, "write", write)
    c = setup(darkroom=Recording())
    free = ["Zorvathine", "Quillmarch", "Thessaly Vane", "Brannock Ushwell", "Ilvetra"]
    r = _create(c, owner, name=free[0], texts={"class": free[1]})
    assert r.status_code == 201, r.text
    draft_id = r.json()["id"]
    edit = {"name": free[2], "bio": f"{free[3]} keeps the light.", "texts": {"class": free[4]}}
    assert _edit_as_owner(c, draft_id, owner, edit).status_code == 200
    assert checks
    assert any("ranger" in x for x in renders) and any("ranger" in x for x in bios)  # a render and a bio did go out
    leaked = sorted({w for w in free for x in renders + checks + bios if w in x})
    assert not leaked, f"free text reached a model: {leaked}"
    drawn = c.get(f"/drafts/{draft_id}").json()["draft"]
    assert drawn["name"] == free[2] and drawn["texts"] == {"class": free[4]}  # it went on the card instead


def test_an_edit_that_changes_no_pixel_needs_new_approvals(setup, owner):
    """The end of a bio too long for its slot is cut off on the card but published whole."""
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    long = "A quiet line by the sea and the long road home. " * 30

    def shown():
        with Image.open(io.BytesIO(c.get(f"/drafts/{draft_id}/image").content)) as im:
            return im.convert("RGBA").tobytes()

    def moderate(image):
        body = {"role": "moderator", "approve": True, "by": "mod", "image_sha256": image}
        return c.post(f"/drafts/{draft_id}/review", json=body, headers=AUTH)

    first = _edit_as_owner(c, draft_id, owner, {"bio": long + "END."}).json()["draft"]["image_sha256"]
    pixels = shown()
    assert moderate(first).json()["awaiting"] == ["owner"]
    stale = c.post(f"/drafts/{draft_id}/challenge", json={"approve": True}).json()["message"]

    for text in ("UNSEEN.", "END."):  # new text, then the text that was approved
        edited = _edit_as_owner(c, draft_id, owner, {"bio": long + text}).json()
        assert shown() == pixels and edited["draft"]["image_sha256"] != first
        assert edited["status"] == "pending" and edited["awaiting"] == ["moderator", "owner"]
        assert moderate(first).status_code == 409  # still looking at the card as it was
    assert _signed_review(c, draft_id, owner, stale).status_code == 401
    assert _owner_review(c, draft_id, owner).json()["awaiting"] == ["moderator"]
    assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 409


def test_publish_refuses_a_pre_release_edited_draft_until_re_edited_and_approved(setup, owner, tmp_path):
    """A pre-release edited draft has edits recorded but no edit stamp in card.png; the server refuses to publish
    it even with both approvals on the old hash, until it is re-edited (stamped) and approved again."""
    c = setup()
    created = _create(c, owner).json()
    draft_id, sha = created["id"], created["draft"]["image_sha256"]
    c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "mod", "image_sha256": sha},
        headers=AUTH,
    )
    assert _owner_review(c, draft_id, owner).json()["status"] == "approved"

    # Simulate a pre-release edit to unseen text: same unstamped card.png and hash, edit recorded in draft.json.
    draft_path = tmp_path / "drafts" / draft_id / "draft.json"
    doc = json.loads(draft_path.read_text(encoding="utf-8"))
    doc["edits"] = [
        {
            "role": "owner",
            "by": owner.address,
            "at": datetime.now(UTC).isoformat(),
            "fields": ["bio"],
            "image_sha256": sha,
        }
    ]
    draft_path.write_text(json.dumps(doc), encoding="utf-8")

    refused = c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH)
    assert refused.status_code == 409 and "edit stamp" in refused.json()["detail"]

    # Re-editing stamps the new PNG and forces both approvals again, after which publish succeeds.
    edited = _edit_as_owner(c, draft_id, owner, {"name": "Hana Re-edited"})
    assert edited.status_code == 200, edited.text
    new_sha = edited.json()["draft"]["image_sha256"]
    assert new_sha != sha and edited.json()["awaiting"] == ["moderator", "owner"]
    c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "mod", "image_sha256": new_sha},
        headers=AUTH,
    )
    assert _owner_review(c, draft_id, owner).json()["status"] == "approved"
    assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 200


def test_editing_text_redraws_and_needs_new_approvals(setup, owner):
    c = setup()
    d = _create(c, owner).json()
    draft_id, first_image = d["id"], d["draft"]["image_sha256"]
    c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "mod", "image_sha256": shown_image(c, draft_id)},
        headers=AUTH,
    )
    assert _owner_review(c, draft_id, owner).json()["status"] == "approved"

    r = _edit_as_owner(c, draft_id, owner, {"name": "Hana of the Strait", "bio": "A quieter line, by hand."})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["status"] == "pending" and e["awaiting"] == ["moderator", "owner"]  # a new image: both again
    assert e["draft"]["image_sha256"] != first_image and e["draft"]["name"] == "Hana of the Strait"
    assert e["draft"]["bio"]["edited"] is True and e["draft"]["description"] == "A quieter line, by hand."
    assert e["draft"]["edits"][0]["fields"] == ["name", "bio"] and e["draft"]["edits"][0]["by"] == owner.address
    assert len(e["draft"]["reviews"]) == 2  # history kept
    assert c.get(f"/drafts/{draft_id}/image").content[:4] == b"\x89PNG"

    # an owner signature covers exactly the edit it was issued for
    ch = c.post(f"/drafts/{draft_id}/challenge", json={"action": "edit", "edit": {"name": "A"}}).json()
    sig = owner.sign_message(encode_defunct(text=ch["message"])).signature.hex()
    swapped = {"name": "B", "message": ch["message"], "signature": sig}
    assert c.post(f"/drafts/{draft_id}/edit", json=swapped).status_code == 401

    # the moderator approves or rejects; only the owner changes the card, even with the token
    as_moderator = {"name": "x", "role": "moderator", "by": "mod"}
    assert c.post(f"/drafts/{draft_id}/edit", json=as_moderator, headers=AUTH).status_code == 422
    assert _edit_as_owner(c, draft_id, owner, {"name": "Hana of the Strait"}).status_code == 409  # nothing changed


def test_owner_restyles_the_card(setup, owner, tmp_path):
    c = setup()
    d = _create(c, owner).json()
    draft_id, before = d["id"], d["draft"]["image_sha256"]
    style = {
        "tint": {"colour": "#7a3cc8", "strength": 0.8},
        "slots": {"name": {"colour": "#000000", "effect": "outline", "effect_colour": "#000000",
                           "background": {"colour": "#000000", "opacity": 1}}},  # black on black: so be it
    }  # fmt: skip
    r = _edit_as_owner(c, draft_id, owner, {"style": style})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["draft"]["image_sha256"] != before and e["draft"]["edits"][-1]["fields"] == ["style"]
    assert e["draft"]["style"]["tint"]["colour"] == "#7a3cc8"
    assert _edit_as_owner(c, draft_id, owner, {"style": {"slots": {"stats": {}}}}).status_code == 409  # no such slot
    assert _edit_as_owner(c, draft_id, owner, {"style": {}}).json()["draft"]["style"] is None  # cleared

    unchanged = c.get(f"/drafts/{draft_id}").json()["draft"]
    for unsigned in ({}, {"style": style}, {"name": "Mallory"}):
        assert c.post(f"/drafts/{draft_id}/edit", json=unsigned).status_code in (401, 403, 422)  # needs a signature
        assert c.post(f"/drafts/{draft_id}/edit", json=unsigned, headers=AUTH).status_code in (401, 403, 422)
    assert c.get(f"/drafts/{draft_id}").json()["draft"] == unchanged
    _edit_as_owner(c, draft_id, owner, {"style": style})
    c.post(
        f"/drafts/{draft_id}/review",
        json={"role": "moderator", "approve": True, "by": "m", "image_sha256": shown_image(c, draft_id)},
        headers=AUTH,
    )
    _owner_review(c, draft_id, owner)
    pub = c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).json()
    assert pub["published"]["metadata"]["provenance"]["style"]["tint"]["strength"] == 0.8  # redrawable exactly


def test_layout_and_fonts_for_the_browser_preview(setup, tmp_path):
    from argus_mint.frames import layout, load_frame

    c = setup()
    r = c.post("/frames/test-frame/1/layout", json={"texts": {"name": "Hana", "bio": "word " * 60}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["width"] == 300 and set(body["slots"]) == {"name", "bio"}
    assert len(body["slots"]["bio"]["lines"]) > 1 and body["slots"]["bio"]["lines"][-1]["text"].endswith("…")
    same = layout(load_frame(tmp_path / "frames" / "f.yaml"), {"name": "Hana", "bio": "word " * 60})
    assert body["slots"]["name"]["lines"] == same["name"]["lines"]  # exactly what compose draws
    assert c.post("/frames/test-frame/1/layout", json={"texts": {"stats": "1"}}).status_code == 422
    assert c.get("/frames/test-frame/1/fonts/nope.ttf").status_code == 404


def test_an_unreadable_blocklist_fails_at_start_even_with_auto_moderation_off(setup, tmp_path):
    # teasers are word-filtered whatever auto-moderation is set to: a bad list must not wait for one
    with pytest.raises(FileNotFoundError):
        setup(auto_moderate=False, blocklist=tmp_path / "missing.txt")


def test_auto_moderation_approves_clean_drafts_and_holds_the_rest(setup, owner, tmp_path):
    blocklist = tmp_path / "blocklist.txt"
    blocklist.write_text("# house rules\nzorblax\n")
    c = setup(auto_moderate=True, blocklist=blocklist)
    assert c.get("/health").json()["capabilities"]["auto_moderate"] is True

    d = _create(c, owner).json()
    assert d["awaiting"] == ["owner"]  # the platform approved for the moderator
    auto = d["draft"]["reviews"][0]
    assert auto["by"] == "auto: platform checks" and auto["role"] == "moderator"
    assert d["draft"]["auto_check"]["passed"] is True

    held = _create(c, owner, name="Zorblax the Bold", asset="unit-18").json()
    assert held["awaiting"] == ["moderator", "owner"]
    assert "name" in held["draft"]["auto_check"]["held"][0]

    # a hand-edited bio reached no model, so it goes through the word filter
    e = _edit_as_owner(c, d["id"], owner, {"bio": "Sh1t happens."}).json()
    assert e["awaiting"] == ["moderator", "owner"] and "bio" in e["draft"]["auto_check"]["held"][0]


class PriorityDarkroom(FakeDarkroom):
    """Records the GPU priority each render was asked at (DarkroomClient.batch)."""

    def __init__(self, seen=None, priority=None):
        self.seen = [] if seen is None else seen
        self.priority = priority

    def batch(self):
        return PriorityDarkroom(self.seen, "batch")

    def generate(self, req):
        self.seen.append(self.priority)
        return super().generate(req)


def test_samples_render_at_batch_priority(setup, tmp_path):
    dark = PriorityDarkroom()
    c = setup(darkroom=dark)
    t = tmp_path / "templates" / "t.yaml"
    t.write_text(t.read_text().replace("status: approved", "status: draft"))
    body = {"template": {"id": "test-portrait", "version": 1}, "count": 2}
    r = c.post("/samples", json=body, headers=AUTH)
    assert r.status_code == 202, r.text
    assert _wait(c, r.json()["id"])["status"] == "done"
    assert dark.seen == ["batch", "batch"]


def test_a_draft_id_with_a_trailing_newline_is_refused(tmp_path):
    # `$` also matches before a final newline; the id check matches the whole string, before any path is built.
    store = DraftStore(tmp_path)
    draft_id = store.new_id()
    assert store.path(draft_id) == tmp_path / draft_id
    with pytest.raises(DraftError):
        store.path(draft_id + "\n")


def test_slot_texts_are_bounded():
    from pydantic import ValidationError

    from argus_mint.wire import MAX_SLOTS, EditTextRequest, TextEdit

    assert TextEdit.model_validate({"texts": {"class": "Ranger"}}).texts == {"class": "Ranger"}
    for texts in (
        {f"s{i}": "x" for i in range(MAX_SLOTS + 1)},  # too many slots
        {"class": "x" * 2001},  # too long
        {"Not A Slot": "x"},  # not a slot name
    ):
        with pytest.raises(ValidationError):
            TextEdit.model_validate({"texts": texts})
        with pytest.raises(ValidationError):
            EditTextRequest.model_validate({"texts": texts, "message": "m", "signature": "s"})


def test_a_damaged_draft_is_the_servers_fault_on_every_read(setup, owner, tmp_path):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    (tmp_path / "drafts" / draft_id / "draft.json").write_text("{}", encoding="utf-8")
    for path in ("", "/image", "/art"):
        assert c.get(f"/drafts/{draft_id}{path}").status_code == 500
    preview = {"art": {"draft": draft_id}, "name": "Hana"}
    assert c.post("/frames/test-frame/1/preview", json=preview).status_code == 500
    assert c.post("/frames/test-frame/0/preview", json=preview).status_code == 404  # no such version


def test_a_damaged_draft_or_sample_job_is_logged_and_left_out_of_its_list(setup, owner, tmp_path):
    c = setup()
    draft_id = _create(c, owner, name="Zorvathine").json()["id"]
    good = _create(c, owner, asset="unit-18").json()["id"]
    f = tmp_path / "drafts" / draft_id / "draft.json"
    f.write_text(f.read_text().replace('"seed"', '"sead"'), encoding="utf-8")
    body = {"template": {"id": "test-portrait", "version": 1}, "count": 1}
    job = _wait(c, c.post("/samples", json=body, headers=AUTH).json()["id"])["id"]
    damaged = tmp_path / "samples" / ("ab" * 8)
    damaged.mkdir()
    (damaged / "job.json").write_text("{}")
    with structlog.testing.capture_logs() as logs:
        assert [d["id"] for d in c.get("/drafts").json()["items"]] == [good]
        assert [j["id"] for j in c.get("/samples").json()["items"]] == [job]
    assert [(e["event"], e.get("draft") or e.get("job")) for e in logs] == [
        ("draft_unreadable", draft_id),
        ("sample_job_unreadable", damaged.name),
    ]
    assert "Zorvathine" not in str(logs)
    assert c.get(f"/samples/{damaged.name}").status_code == 500


def _sample_job(c) -> str:
    body = {"template": {"id": "test-portrait", "version": 1}, "count": 1}
    return _wait(c, c.post("/samples", json=body, headers=AUTH).json()["id"])["id"]


def test_a_sample_job_cleared_away_mid_listing_is_left_out(setup, tmp_path, monkeypatch):
    c = setup()
    kept, gone = _sample_job(c), _sample_job(c)
    real = Path.is_file

    def cleared_after_the_check(self, **kw):
        found = real(self, **kw)
        if self == tmp_path / "samples" / gone / "job.json":
            self.unlink(missing_ok=True)
        return found

    monkeypatch.setattr(Path, "is_file", cleared_after_the_check)
    r = c.get("/samples")
    assert r.status_code == 200 and [j["id"] for j in r.json()["items"]] == [kept]


def test_a_sample_job_cleared_away_as_it_is_listed_is_left_out(setup, tmp_path, monkeypatch):
    c = setup()
    kept, gone = _sample_job(c), _sample_job(c)
    real = Path.iterdir

    def cleared_once_listed(self):
        names = list(real(self))
        if self == tmp_path / "samples":
            (self / gone / "job.json").unlink(missing_ok=True)
        return iter(names)

    monkeypatch.setattr(Path, "iterdir", cleared_once_listed)
    with structlog.testing.capture_logs() as logs:
        r = c.get("/samples")
    assert r.status_code == 200 and [j["id"] for j in r.json()["items"]] == [kept] and logs == []


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_a_sample_job_that_may_not_be_read_is_logged_and_left_out(setup, tmp_path):
    c = setup()
    kept = _sample_job(c)
    closed = tmp_path / "samples" / ("ab" * 8)  # made by hand: a job just done may still be syncing its directory
    closed.mkdir()
    (closed / "job.json").write_text("{}")
    closed.chmod(0)
    try:
        with structlog.testing.capture_logs() as logs:
            assert [j["id"] for j in c.get("/samples").json()["items"]] == [kept]
    finally:
        closed.chmod(0o700)
    assert [(e["event"], e["job"]) for e in logs] == [("sample_job_unreadable", closed.name)]


def test_a_sample_image_is_never_served_half_written(setup, monkeypatch):
    real = Path.write_bytes

    def half_then_enospc(self, data):
        if self.name.endswith("-art.png"):
            real(self, data[: len(data) // 2])
            raise OSError(28, "ENOSPC")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", half_then_enospc)
    c = setup()
    r = c.get(f"/samples/{_sample_job(c)}/1/art")
    assert r.status_code == 404 or r.content.endswith(b"IEND\xaeB`\x82")


def test_a_review_is_refused_when_the_image_on_disk_was_changed(setup, owner, tmp_path):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    (tmp_path / "drafts" / draft_id / "card.png").write_bytes(b"x")
    r = _moderate(c, draft_id)
    assert r.status_code == 409 and "on disk differs" in r.json()["detail"]


@pytest.mark.parametrize("body", [{"price": 2**256}, {"deadline": 2**64}])
def test_a_voucher_value_out_of_range_is_refused_before_anything_is_pinned(setup, owner, monkeypatch, body):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    _moderate(c, draft_id)
    _owner_review(c, draft_id, owner)
    pins = []
    monkeypatch.setattr(LocalPinner, "pin_bytes", lambda *a: pins.append(a))
    assert c.post(f"/drafts/{draft_id}/publish", json=body, headers=AUTH).status_code == 422
    assert pins == []


def test_corrupt_publish_json_returns_handled_error(setup, owner, tmp_path):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    (tmp_path / "drafts" / draft_id / "publish.json").write_text("{corrupt", encoding="utf-8")
    r = c.get(f"/drafts/{draft_id}")
    assert r.status_code == 500 and "publish.json" in r.json()["detail"]


def test_wire_schema_texts_forbid_additional_properties():
    defs = _schema_defs()
    found = []

    def walk(obj, path=""):
        if isinstance(obj, dict):
            if "patternProperties" in obj:
                found.append((path, obj.get("additionalProperties")))
            for k, v in obj.items():
                walk(v, f"{path}.{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]")

    walk(defs)
    assert len(found) == 6
    assert all(ap is False for _, ap in found), found


def test_create_draft_rejects_invalid_recipient_addresses(setup, owner):
    defs = _schema_defs()
    assert defs["CreateDraft"]["properties"]["to"]["pattern"] == r"^0x[0-9a-fA-F]{40}$"
    assert defs["CreateTeaserDraft"]["properties"]["to"]["pattern"] == r"^0x[0-9a-fA-F]{40}$"

    c = setup()
    # Flip case of an alphabetic hex char to break the EIP-55 checksum.
    bad_checksum = owner.address[:2] + "".join(
        ch.lower() if ch.isupper() else ch.upper() if ch.islower() else ch for ch in owner.address[2:]
    )
    for bad in ("not-an-address", "0x" + "00" * 20, bad_checksum):
        assert _create(c, owner, to=bad).status_code == 422
    assert _create(c, owner, to="0x" + owner.address[2:].upper()).status_code == 201
    assert _create(c, owner, to="0x" + owner.address[2:].lower()).status_code == 201
    # The field type already requires 0x + 40 hex; the recipient check itself must refuse anything else.
    from argus_mint.wire import _validate_recipient

    for bad in ("0x" + "11" * 32, "11" * 20, " 0x" + "11" * 20, "0x" + "11_" + "11" * 19):
        with pytest.raises(ValueError, match="40 hex digits"):
            _validate_recipient(bad)


def test_create_draft_rejects_a_malformed_asset_id(setup, owner):
    from pydantic import ValidationError

    from argus_mint.wire import CreateDraft

    defs = _schema_defs()
    asset_id = defs["CreateDraft"]["properties"]["asset_id"]
    assert {"pattern": r"^0x[0-9a-fA-F]{64}$", "type": "string"} in asset_id["anyOf"]
    c = setup()
    for bad in ("not-hex", "0x1234", "11" * 32, "0x" + "gg" * 32):
        assert _create(c, owner, asset=None, asset_id=bad).status_code == 422
        with pytest.raises(ValidationError):
            CreateDraft.model_validate(
                {"template": {"id": "t", "version": 1}, "to": owner.address, "name": "n", "asset_id": bad}
            )
    good = "0x" + "11" * 32
    assert (
        CreateDraft.model_validate(
            {"template": {"id": "t", "version": 1}, "to": owner.address, "name": "n", "asset_id": good}
        ).asset_id
        == good
    )


def test_art_source_requires_exactly_one_source():
    from pydantic import ValidationError

    from argus_mint.wire import ArtSource

    assert ArtSource.model_validate({"draft": "d1"}).draft == "d1"
    assert ArtSource.model_validate({"sample": "s1", "n": 0}).n == 0
    for bad in ({}, {"draft": "d1", "sample": "s1", "n": 0}, {"sample": "s1"}, {"draft": "d1", "n": 0}):
        with pytest.raises(ValidationError):
            ArtSource.model_validate(bad)
    defs = _schema_defs()
    assert len(defs["ArtSource"]["oneOf"]) == 2


def test_challenge_request_requires_edit_for_edit_action():
    from pydantic import ValidationError

    from argus_mint.wire import ChallengeRequest

    assert ChallengeRequest.model_validate({"action": "review"}).action == "review"
    assert ChallengeRequest.model_validate({"action": "edit", "edit": {"name": "A"}}).edit is not None
    for bad in ({"action": "edit"}, {"action": "edit", "edit": None}):
        with pytest.raises(ValidationError):
            ChallengeRequest.model_validate(bad)
    defs = _schema_defs()
    assert defs["ChallengeRequest"]["if"]["properties"]["action"]["const"] == "edit"
    assert "edit" in defs["ChallengeRequest"]["then"]["required"]


def test_review_request_requires_owner_signature():
    from pydantic import ValidationError

    from argus_mint.wire import ReviewRequest

    moderator = {"role": "moderator", "approve": True, "by": "m", "image_sha256": "ab" * 32}
    assert ReviewRequest.model_validate(moderator).role == "moderator"
    assert (
        ReviewRequest.model_validate({"role": "owner", "approve": True, "message": "m", "signature": "0x1"}).role
        == "owner"
    )
    for bad in (
        {"role": "owner", "approve": True},
        {"role": "owner", "approve": True, "message": "m"},
        {"role": "owner", "approve": True, "signature": "0x1"},
        {k: v for k, v in moderator.items() if k != "by"},
        {k: v for k, v in moderator.items() if k != "image_sha256"},
    ):
        with pytest.raises(ValidationError):
            ReviewRequest.model_validate(bad)
    defs = _schema_defs()
    assert defs["ReviewRequest"]["if"]["properties"]["role"]["const"] == "owner"
    assert set(defs["ReviewRequest"]["then"]["required"]) == {"message", "signature"}
    assert defs["ReviewRequest"]["else"]["required"] == ["by", "image_sha256"]
    assert defs["ReviewRequest"]["else"]["properties"]["by"]["minLength"] == 1
    save = defs["SaveProjectFile"]["properties"]["doc"]
    refused = {tuple(clause["required"]) for clause in save["not"]["anyOf"]}
    assert refused == {("status",), ("approved_by",), ("approved_at",), ("guard",)}
    from argus_mint.wire import CreateDraft, SaveProjectFile

    # The route still refuses these keys with its own 422; the schema now says so too.
    assert SaveProjectFile.model_validate({"doc": {"title": "x"}}).doc["title"] == "x"
    for key in ("status", "approved_by", "approved_at", "guard"):
        with pytest.raises(ValidationError):
            SaveProjectFile.model_validate({"doc": {key: "approved" if key == "status" else "x"}})
    pose = defs["PoseUse"]["properties"]["area"]["prefixItems"]
    assert [p.get("minimum") for p in pose] == [0, 0, 1, 1]
    for name, field in (("Tint", "strength"), ("SlotBackground", "opacity")):
        spec = defs[name]["properties"][field]
        bounds = spec if "minimum" in spec else next(s for s in spec.get("anyOf", []) if "minimum" in s)
        assert bounds["minimum"] == 0 and bounds["maximum"] == 1
    assert defs["CreateDraft"]["then"]["properties"]["loras"]["maxItems"] == 0
    with pytest.raises(ValidationError):
        CreateDraft.model_validate(
            {
                "template": {"id": "t", "version": 1},
                "library": "e1",
                "loras": [{"name": "x"}],
                "to": "0x" + "11" * 20,
                "name": "n",
                "asset": "a",
            }
        )


def test_wire_schema_constrains_file_like_names():
    from pydantic import ValidationError

    from argus_mint.frames import Frame, Rect, TextSlot
    from argus_mint.templates import LoraChoice, LoraOption, LoraRef
    from argus_mint.training import Pinned
    from argus_mint.wire import SlotLayout

    win = Rect(x=0, y=0, width=10, height=10)
    assert LoraRef.model_validate({"name": "mint/foo.safetensors"}).name == "mint/foo.safetensors"
    assert TextSlot.model_validate({"x": 0, "y": 0, "width": 10, "height": 10, "font": "fonts/Cinzel.ttf"}).font

    for bad in ("../etc/passwd", "/abs/path.ttf", "a\\b.png", "sub/../x.png"):
        with pytest.raises(ValidationError):
            LoraRef.model_validate({"name": bad})
        with pytest.raises(ValidationError):
            LoraOption.model_validate({"name": bad})
        with pytest.raises(ValidationError):
            LoraChoice.model_validate({"name": bad})
        with pytest.raises(ValidationError):
            Pinned.model_validate(
                {"identity_version": 1, "lora": bad, "sha256": "0" * 64, "proof_run": "r", "proof_export": "e"}
            )
        with pytest.raises(ValidationError):
            TextSlot.model_validate({"x": 0, "y": 0, "width": 10, "height": 10, "font": bad})
        with pytest.raises(ValidationError):
            SlotLayout.model_validate({"font": bad, "size": 12, "ascent": 10, "descent": 2, "effects": {}, "lines": []})
        with pytest.raises(ValidationError):
            Frame.model_validate({"id": "f", "version": 1, "status": "draft", "overlay": bad, "window": win})

    defs = _schema_defs()
    for model, field in (
        ("LoraRef", "name"),
        ("LoraOption", "name"),
        ("LoraChoice", "name"),
        ("Pinned", "lora"),
        ("Frame", "overlay"),
    ):
        assert "pattern" in defs[model]["properties"][field], (model, field)
    for model, field in (("TextSlot", "font"), ("SlotLayout", "font")):
        assert "pattern" in defs[model]["properties"][field]["anyOf"][0], (model, field)
    assert "font" in defs["SlotLayout"]["required"]


def test_render_request_dimensions_are_bounded():
    from pydantic import ValidationError

    from argus_mint.templates import RenderRequest

    base = {
        "template_id": "t",
        "template_version": 1,
        "template_hash": "0x" + "00" * 32,
        "model": "sdxl/base.safetensors",
        "loras": (),
        "sampling": None,
        "width": 512,
        "height": 512,
        "prompt": "p",
        "negative": "",
        "variables": {},
        "seed": 1,
    }
    assert RenderRequest.model_validate(base).width == 512
    for field in ("width", "height"):
        for bad in (0, -1, 8193):
            with pytest.raises(ValidationError):
                RenderRequest.model_validate({**base, field: bad})


def test_post_recorded_at_requires_timezone():
    from datetime import UTC, datetime

    from pydantic import ValidationError

    from argus_mint.cards import Post

    now = datetime.now(UTC)
    base = {"where": "bluesky", "at": now, "sha256": "0" * 64, "recorded_at": now, "by": "poster"}
    assert Post.model_validate(base).recorded_at.tzinfo is not None
    with pytest.raises(ValidationError):
        Post.model_validate({**base, "recorded_at": now.replace(tzinfo=None)})


def test_wire_schema_path_is_anchored_not_relative_to_cwd():
    from argus_mint.cli import WIRE_SCHEMA_PATH

    assert WIRE_SCHEMA_PATH.is_absolute()
    assert WIRE_SCHEMA_PATH.is_file()


def test_challenges_store_caps_open_challenges_per_draft():
    from datetime import UTC, datetime, timedelta

    from fastapi import HTTPException

    from argus_mint.server import _Challenges

    store = _Challenges()
    exp = datetime.now(UTC) + timedelta(minutes=10)
    for i in range(64):
        store.add(f"n-{i}", ("draft-1", "approve", "0" * 64, exp))
    with pytest.raises(HTTPException) as exc:
        store.add("n-overflow", ("draft-1", "approve", "0" * 64, exp))
    assert exc.value.status_code == 429
    # Another draft still gets a challenge
    store.add("n-other", ("draft-2", "approve", "0" * 64, exp))


def test_lora_choice_weight_matches_lora_ref_bounds():
    from pydantic import ValidationError

    from argus_mint.templates import LoraChoice

    assert LoraChoice.model_validate({"name": "a.safetensors", "weight": 4.0}).weight == 4.0
    for bad in (-4.1, 4.1, 100.0):
        with pytest.raises(ValidationError):
            LoraChoice.model_validate({"name": "a.safetensors", "weight": bad})
    defs = _schema_defs()
    weight_schema = defs["LoraChoice"]["properties"]["weight"]["anyOf"][0]
    assert weight_schema["minimum"] == -4 and weight_schema["maximum"] == 4


def test_card_draft_schema_encodes_kind_invariants():
    defs = _schema_defs()
    rules = defs["CardDraft"]["allOf"]
    assert len(rules) == 2
    assert rules[0]["if"]["properties"]["kind"]["const"] == "teaser"
    assert {"teaser", "frame"} <= set(rules[0]["then"]["required"])
    assert rules[0]["then"]["properties"]["asset_id"] == {"type": "null"}
    assert {"asset_id", "consumer"} <= set(rules[1]["then"]["required"])
    assert rules[1]["then"]["properties"]["teaser"] == {"type": "null"}


def _moderate(c, draft_id, **over):
    body = {"role": "moderator", "approve": True, "by": "mod"} | over
    if "image_sha256" not in body:
        body["image_sha256"] = shown_image(c, draft_id)
    return c.post(f"/drafts/{draft_id}/review", json=body, headers=AUTH)


def test_a_moderators_decision_on_an_image_since_redrawn_is_refused(setup, owner):
    """Must never: a decision counts for an image its reviewer wasn't shown."""
    c = setup()
    d = _create(c, owner).json()
    draft_id, seen = d["id"], d["draft"]["image_sha256"]
    assert _edit_as_owner(c, draft_id, owner, {"name": "Someone else"}).status_code == 200
    r = _moderate(c, draft_id, image_sha256=seen)
    assert r.status_code == 409 and "redrawn" in r.json()["detail"]
    now = c.get(f"/drafts/{draft_id}").json()
    assert now["draft"]["reviews"] == [] and now["awaiting"] == ["moderator", "owner"]
    assert _moderate(c, draft_id, image_sha256=now["draft"]["image_sha256"]).json()["awaiting"] == ["owner"]
    assert _moderate(c, draft_id, image_sha256="not-a-hash").status_code == 422


@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize("over", [{}, {"image_sha256": None}])
def test_a_moderators_decision_that_names_no_image_is_refused(setup, owner, approve, over):
    """Must never: a moderator's decision counts for whatever image the draft happens to have."""
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    body = {"role": "moderator", "approve": approve, "by": "mod"} | over
    r = c.post(f"/drafts/{draft_id}/review", json=body, headers=AUTH)
    assert r.status_code == 422 and "image_sha256" in r.text
    assert c.get(f"/drafts/{draft_id}").json()["draft"]["reviews"] == []


@pytest.mark.parametrize("action", ["review", "edit"])
def test_an_owners_signature_never_moves_to_an_image_drawn_while_it_was_checked(setup, owner, monkeypatch, action):
    """Must never: a signed owner decision or edit lands on another image than the one signed for."""
    from argus_mint import server

    c = setup()
    draft_id = _create(c, owner).json()["id"]
    real, redrawn = server.siwe.verify, []

    def verify(*a, **kw):
        if not redrawn:  # another edit lands between this request's check and its lock
            redrawn.append(None)
            redrawn[0] = _edit_as_owner(c, draft_id, owner, {"name": "Drawn in between"})
        return real(*a, **kw)

    monkeypatch.setattr(server.siwe, "verify", verify)
    if action == "review":
        r = _owner_review(c, draft_id, owner)
    else:
        r = _edit_as_owner(c, draft_id, owner, {"name": "Signed for the first image"})
    assert redrawn[0].status_code == 200, redrawn[0].text
    assert r.status_code == 409 and "redrawn" in r.json()["detail"]
    d = c.get(f"/drafts/{draft_id}").json()["draft"]
    assert d["name"] == "Drawn in between" and d["reviews"] == []


def test_a_slow_pin_holds_up_only_its_own_draft(setup, owner, monkeypatch):
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    _moderate(c, draft_id)
    assert _owner_review(c, draft_id, owner).json()["status"] == "approved"
    during: dict[str, int] = {}
    pin = LocalPinner.pin_bytes

    def others():
        during["create"] = _create(c, owner, asset="unit-18").status_code
        during["publish"] = c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code
        during["edit"] = _edit_as_owner(c, draft_id, owner, {"name": "Too late"}).status_code
        during["review"] = _moderate(c, draft_id, approve=False).status_code

    def slow(self, data, name):
        if not during:
            during["started"] = 1
            t = threading.Thread(target=others, daemon=True)
            t.start()
            t.join(timeout=10)  # they would wait for this pin if it held the drafts lock
            during["waited"] = t.is_alive()
        return pin(self, data, name)

    monkeypatch.setattr(LocalPinner, "pin_bytes", slow)
    r = c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH)
    assert r.status_code == 200 and r.json()["status"] == "published", r.text
    assert during == {"started": 1, "create": 201, "publish": 409, "edit": 409, "review": 409, "waited": False}


def test_a_failed_pin_leaves_the_draft_open_to_publish_again(setup, owner, monkeypatch):
    from argus_mint.pin import PinError

    c = setup()
    draft_id = _create(c, owner).json()["id"]
    _moderate(c, draft_id)
    _owner_review(c, draft_id, owner)
    with monkeypatch.context() as m:
        m.setattr(LocalPinner, "pin_bytes", lambda *a: (_ for _ in ()).throw(PinError("node down")))
        assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 502
    assert c.post(f"/drafts/{draft_id}/publish", json={}, headers=AUTH).status_code == 200


def test_wire_schema_keeps_the_saved_file_an_object_and_a_name_non_empty(setup, owner):
    doc = wire.SaveProjectFile.model_json_schema()["properties"]["doc"]
    assert doc["type"] == "object" and doc["title"] == "Doc"
    assert {"required": ["guard"]} in doc["not"]["anyOf"]
    for model in (wire.TextEdit, wire.EditTextRequest):
        assert model.model_json_schema()["properties"]["name"]["anyOf"][0]["minLength"] == 1
    c = setup()
    draft_id = _create(c, owner).json()["id"]
    body = {"action": "edit", "edit": {"name": ""}}
    assert c.post(f"/drafts/{draft_id}/challenge", json=body).status_code == 422


def test_drafts_are_listed_newest_first_whichever_was_reviewed_last(setup, owner):
    c = setup()
    first, second = (_create(c, owner, asset=a).json()["id"] for a in ("unit-1", "unit-2"))
    assert (
        c.post(
            f"/drafts/{first}/review",
            json={"role": "moderator", "approve": True, "by": "mod", "image_sha256": shown_image(c, first)},
            headers=AUTH,
        ).status_code
        == 200
    )
    assert [d["id"] for d in c.get("/drafts").json()["items"]] == [second, first]


_READS = ("/health", "/drafts", "/drafts/x", "/templates", "/frames", "/posts/ready", "/openapi.json")


def test_a_rebound_host_reads_nothing(setup) -> None:
    """A page on a DNS name rebound to mint carries that name as Host: every read is refused, not only writes."""
    client = setup(cors_origins=("http://localhost:3000",), trusted_hosts=("listed.example",))
    for host in ("evil.example:8108", "mint.evil.example", "mint", "argus-mint:1", ""):
        for path in _READS:
            resp = client.get(path, headers={"Host": host, "Origin": "http://localhost:3000"})
            assert (resp.status_code, resp.json()) == (403, {"detail": "untrusted Host"}), (host, path)
            # CORS stays outermost, so a UI can read why it was refused.
            assert resp.headers["access-control-allow-origin"] == "http://localhost:3000"
    for host in ("127.0.0.1:1", "[::1]:1", "localhost", "listed.example"):
        assert client.get("/health", headers={"Host": host}).status_code == 200, host


def test_a_page_mint_serves_writes_under_a_listed_name_only(setup):
    def write(host, **settings):
        headers = AUTH | {"Host": host, "Origin": f"http://{host}"}
        return setup(**settings).post("/drafts", json={}, headers=headers).status_code

    # trusted_hosts alone grants Host access only, not write trust.
    assert write("listed.example:8108", trusted_hosts=("listed.example",)) == 403
    assert write("listed.example:8108", trusted_hosts=("listed.example",), write_hosts=("listed.example",)) == 422
    assert write("mint:8108", trusted_hosts=("listed.example",)) == 403
    assert write("argus-mint:8108", trusted_hosts=("listed.example",)) == 403


def test_trusted_hosts_from_env():
    def read(value):
        return Settings.from_env({"ARGUS_MINT_TRUSTED_HOSTS": value, "ARGUS_MINT_CORS_ORIGINS": value})

    assert read("mint.example.org, mint.lan").trusted_hosts == ("mint.example.org", "mint.lan")
    for empty in ("", ",", " , "):
        assert (read(empty).trusted_hosts, read(empty).cors_origins) == ((), Settings().cors_origins)

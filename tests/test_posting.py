"""Posting approved teasers, the feed a poster reads, publishing a teaser, anchoring and exporting the record."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from eth_account import Account
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from argus_mint import cli, merkle, networks
from argus_mint._codec import keccak256
from argus_mint.backgrounds import BackgroundStore
from argus_mint.cards import CardDraft, DraftError, DraftStore
from argus_mint.keys import KEY_ENV
from argus_mint.metadata import Provenance, TeaserProvenance, canonical, content_hash, teaser_asset_id
from argus_mint.pin import LocalPinner
from argus_mint.posting import (
    AnchorLeaf,
    AnchorRecord,
    AnchorStore,
    anchor_leaves,
    export_teasers,
    leaf_value,
    teaser_drafts,
)
from argus_mint.server import Settings, create_app
from argus_mint.vouchers import Domain, MintVoucher, recover
from argus_mint.workflow import publish
from tests.test_server import _owner_review
from tests.test_teasers import (
    AUTH,
    OWNER,
    OWNER_KEY,
    PID,
    REPO,
    TOKEN,
    Stub,
    _make,
    choose,
    rendered_background,
    settings,
    world,  # noqa: F401 - a fixture
)

from .conftest import shown_image

POSTER = "herald-poster-token"
POSTER_AUTH = {"Authorization": f"Bearer {POSTER}"}
CARD = "0xCAa3573b5550870A5e15C47c650b8700D70a8fA7"
SIGNER = Account.create()  # a throwaway key each run: no test signer is a key anyone else holds
# Only for replaying tests/fixtures/published-card, whose signature this key made: anvil's public dev account
# #1, which anyone can derive. It signs nothing outside that one test.
RECORDED_SIGNER = Account.from_key("0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")
AT = "2026-11-18T09:30:00Z"


@pytest.fixture
def mint(tmp_path, world):  # noqa: F811
    root, frames, store = world

    def build(**over):
        cfg = settings(tmp_path, root, frames, **({"poster_token": POSTER, "card": CARD} | over))
        return TestClient(
            create_app(cfg, darkroom=Stub(), pinner=LocalPinner(), signer=SIGNER, probe_fn=lambda u: False)
        )

    return build, root, store, tmp_path


def teaser(c, root, store, number="T1", *, approve=True, scene="lamp-room", n=1) -> dict:
    """A teaser draft made over HTTP on an approved background; approved by both reviewers unless told not to."""
    bg, _ = rendered_background(store, root, scene, n)
    choose(root, number, bg.id)
    r = c.post(f"/projects/{PID}/teasers/{number}/draft", json={"to": OWNER}, headers=AUTH)
    assert r.status_code == 201, r.text
    draft_id = r.json()["id"]
    if approve:
        c.post(
            f"/drafts/{draft_id}/review",
            json={"role": "moderator", "approve": True, "by": "m", "image_sha256": shown_image(c, draft_id)},
            headers=AUTH,
        )
        r = _owner_review(c, draft_id, OWNER_KEY)
        assert r.json()["status"] == "approved", r.text
    return c.get(f"/drafts/{draft_id}").json()


def post_body(sha: str, **over) -> dict:
    return {"where": "bluesky", "url": "https://bsky.app/profile/x/post/1", "at": AT, "sha256": sha} | over


# -- recording a post -------------------------------------------------------------------------------


def test_a_post_is_recorded_for_an_approved_teaser_by_the_poster_or_the_moderator(mint):
    build, root, store, _ = mint
    c = build()
    assert c.get("/health").json()["capabilities"]["post"] is True
    d = teaser(c, root, store)
    sha, url = d["draft"]["image_sha256"], f"/drafts/{d['id']}/posted"
    assert hashlib.sha256(c.get(f"/drafts/{d['id']}/image").content).hexdigest() == sha

    assert c.post(url, json=post_body(sha)).status_code == 401
    assert c.post(url, json=post_body(sha), headers={"Authorization": "Bearer nope"}).status_code == 401
    r = c.post(url, json=post_body(sha), headers=POSTER_AUTH)
    assert r.status_code == 201, r.text
    (p,) = r.json()["posts"]
    assert p["where"] == "bluesky" and p["by"] == "poster" and p["sha256"] == sha and p["at"] == "2026-11-18T09:30:00Z"
    again = c.post(url, json=post_body(sha), headers=POSTER_AUTH)  # a retry is recorded once
    assert again.status_code == 200 and len(again.json()["posts"]) == 1
    r = c.post(url, json=post_body(sha, where="mastodon", url=None), headers=AUTH)
    assert r.status_code == 201 and [x["by"] for x in r.json()["posts"]] == ["poster", "moderator"]
    assert [x["where"] for x in c.get(f"/drafts/{d['id']}").json()["posts"]] == ["bluesky", "mastodon"]

    assert c.post(url, json=post_body(sha, url="javascript:alert(1)"), headers=POSTER_AUTH).status_code == 422
    assert c.post(url, json=post_body(sha, at="2026-11-18T09:30:00"), headers=POSTER_AUTH).status_code == 422
    assert c.post(url, json=post_body(sha, where="Blue Sky"), headers=POSTER_AUTH).status_code == 422
    assert c.post("/drafts/0123456789abcdef/posted", json=post_body(sha), headers=POSTER_AUTH).status_code == 404


def test_a_post_for_another_image_hash_is_refused(mint):
    """Must never: a post recorded for an image hash other than the draft's."""
    build, root, store, _ = mint
    c = build()
    d = teaser(c, root, store)
    url = f"/drafts/{d['id']}/posted"
    stripped = hashlib.sha256(c.get(f"/drafts/{d['id']}/image").content + b"\0").hexdigest()
    for sha in (stripped, "0" * 64, d["draft"]["art_sha256"]):
        r = c.post(url, json=post_body(sha), headers=POSTER_AUTH)
        assert r.status_code == 409 and "isn't this draft's image" in r.json()["detail"]
    assert c.get(f"/drafts/{d['id']}").json()["posts"] == []

    # The image on disk changed since review: refused even with the reviewed hash.
    image = Path(mint[3]) / "drafts" / d["id"] / "card.png"
    image.write_bytes(image.read_bytes() + b"\0")
    r = c.post(url, json=post_body(d["draft"]["image_sha256"]), headers=POSTER_AUTH)
    assert r.status_code == 409 and "differs" in r.json()["detail"]


def test_only_an_approved_teaser_is_posted(mint):
    build, root, store, _ = mint
    c = build()
    pending = teaser(c, root, store, approve=False)
    r = c.post(f"/drafts/{pending['id']}/posted", json=post_body(pending["draft"]["image_sha256"]), headers=POSTER_AUTH)
    assert r.status_code == 409 and "approved" in r.json()["detail"]

    recorded = [json.loads(f.read_text()) for f in sorted((REPO / "fixtures" / "api" / "drafts").glob("*.json"))]
    fixture = next(d for d in recorded if d["draft"].get("kind") == "card")  # the same card on every machine
    card = CardDraft.model_validate(fixture["draft"])
    DraftStore(mint[3] / "drafts").save("cardcard", card, b"art", b"image")
    r = c.post("/drafts/cardcard/posted", json=post_body(card.image_sha256), headers=POSTER_AUTH)
    assert r.status_code == 409 and "only a teaser" in r.json()["detail"]


def test_the_poster_token_does_nothing_but_post(mint):
    """Must never: the poster token doing anything but post. Every other write that wants a token refuses
    it (401), and the rest answer it as they answer none. A new POST route has to be put in a list."""
    build, root, store, _ = mint
    c = build()
    d = teaser(c, root, store, approve=False)
    did = d["id"]
    decision = {"decision": "approve", "by": "herald"}
    guarded = {  # every write that wants a token, with a body it would take: a refusal is the token's, not a 422
        "/drafts": {"template": {"id": "example-portrait", "version": 3}, "to": OWNER, "name": "x"},
        "/drafts/{draft_id}/review": {"role": "moderator", "approve": True, "by": "herald", "image_sha256": "0" * 64},
        "/drafts/{draft_id}/publish": {},
        "/drafts/{draft_id}/identity-check": None,
        "/templates/{item_id}/{version}/review": decision,
        "/frames/{item_id}/{version}/review": decision,
        "/bios/{item_id}/{version}/review": decision,
        "/samples": {"template": {"id": "example-portrait", "version": 3}},
        "/projects/{pid}/files/{kind}/{item_id}/{version}": {"doc": {"text": "x"}},
        "/projects/{pid}/files/{kind}/{item_id}/{version}/review": decision,
        "/projects/{pid}/identities/{iid}/{version}/training/{step}": {},
        "/projects/{pid}/scenes/{scene}/{version}/backgrounds": None,
        "/projects/{pid}/backgrounds/{bg_id}/review": decision,
        "/projects/{pid}/teasers/{number}/draft": {"to": OWNER},
    }
    unguarded = {  # they take no token: an edit is the owner's signature, the others change nothing
        "/drafts/{draft_id}/challenge", "/drafts/{draft_id}/edit",
        "/frames/{frame_id}/{version}/preview", "/frames/{frame_id}/{version}/layout",
    }  # fmt: skip
    routes = {r.path_format for r in c.app.routes if "POST" in getattr(r, "methods", ())}  # type: ignore[attr-defined]
    assert routes == guarded.keys() | unguarded | {"/drafts/{draft_id}/posted"}

    params = {"draft_id": did, "pid": PID, "item_id": "x", "version": "1", "scene": "lamp-room", "bg_id": "x",
              "number": "T1", "kind": "line", "frame_id": "x", "iid": "keeper", "step": "candidates"}  # fmt: skip
    for route, body in guarded.items():
        for headers in (POSTER_AUTH, {}):
            r = c.post(route.format(**params), json=body, headers=headers)
            assert r.status_code == 401, (route, r.status_code, r.text)
    for route in unguarded:
        path = route.format(**params)
        assert c.post(path, json={}, headers=POSTER_AUTH).status_code == c.post(path, json={}).status_code, route
    assert c.get(f"/drafts/{did}").json()["awaiting"] == ["moderator", "owner"]


def test_the_poster_token_must_differ_and_alone_makes_post_capable(mint, tmp_path):
    build, *_ = mint
    with pytest.raises(ValueError, match="must differ"):
        build(poster_token=TOKEN)
    caps = build(moderator_token="").get("/health").json()["capabilities"]
    assert caps["post"] is True and caps["moderate"] is False
    assert build(moderator_token="", poster_token="").get("/health").json()["capabilities"]["post"] is False
    assert build(read_only=True).get("/health").json()["capabilities"]["post"] is False
    assert Settings.from_env({"ARGUS_MINT_POSTER_TOKEN": "p"}).poster_token == "p"


# -- the feed ---------------------------------------------------------------------------------------


def test_ready_lists_approved_teasers_newest_first_and_marks_the_posted_ones(mint):
    build, root, store, _ = mint
    c = build()
    assert c.get("/posts/ready").status_code == 401
    assert c.get("/posts/ready", headers=POSTER_AUTH).json() == {"items": [], "total": 0}
    first = teaser(c, root, store, "T1")
    teaser(c, root, store, "T2", approve=False, scene="shoreline")  # pending: not listed
    second = teaser(c, root, store, "T2", scene="shoreline", n=2)

    ready = c.get("/posts/ready", headers=POSTER_AUTH).json()
    assert ready["total"] == 2 and [x["id"] for x in ready["items"]] == [second["id"], first["id"]]
    item = ready["items"][1]
    t1 = first["draft"]
    assert item == {
        "id": first["id"], "project": PID, "title": t1["name"].removesuffix(" T1"), "number": "T1",
        "status": "approved", "current": True, "created_at": item["created_at"], "approved_at": item["approved_at"],
        "image_url": f"/drafts/{first['id']}/image", "image_sha256": t1["image_sha256"],
        "alt": t1["teaser"]["alt"], "quote": t1["texts"]["quote"], "attribution": t1["texts"].get("attribution"),
        "label": t1["texts"]["label"], "posted": False, "posts": [],
    }  # fmt: skip
    assert item["approved_at"] >= item["created_at"]
    image = c.get(item["image_url"]).content
    assert hashlib.sha256(image).hexdigest() == item["image_sha256"]

    c.post(f"/drafts/{first['id']}/posted", json=post_body(t1["image_sha256"]), headers=POSTER_AUTH)
    ready = c.get("/posts/ready", headers=POSTER_AUTH).json()["items"]
    assert [(x["id"], x["posted"], len(x["posts"])) for x in ready] == [
        (second["id"], False, 0),
        (first["id"], True, 1),
    ]
    assert (
        c.get("/posts/ready", headers=POSTER_AUTH, params={"limit": 1, "offset": 1}).json()["items"][0]["id"]
        == first["id"]
    )
    assert c.get("/posts/ready", headers=AUTH, params={"project": "nope"}).json()["total"] == 0
    assert c.get("/posts/ready", headers=POSTER_AUTH, params={"project": "../x"}).status_code == 422

    links = root / "teasers" / f"{PID}-v1.json"  # T1 now names another line: the old draft isn't offered
    doc = json.loads(links.read_text())
    doc["teasers"]["T1"]["line"] = {"id": "nope", "version": 1}
    links.write_text(json.dumps(doc))
    ready = c.get("/posts/ready", headers=POSTER_AUTH).json()
    assert ready["total"] == 1 and [(x["id"], x["current"]) for x in ready["items"]] == [(second["id"], True)]


@pytest.mark.parametrize("kind", ["project", "line", "identity", "scene", "frame"])
def test_an_approved_teaser_is_not_offered_once_a_file_it_was_made_from_is_retired(mint, kind):
    """Must never: an approved draft is offered for posting after a file it was made from is retired."""
    build, root, store, tmp_path = mint
    c = build()
    d = teaser(c, root, store)["draft"]
    assert c.get("/posts/ready", headers=POSTER_AUTH).json()["total"] == 1
    if kind == "frame":
        url = f"/frames/{d['frame']['id']}/{d['frame']['version']}/review"
    else:
        ref = d["teaser"][kind]
        url = f"/projects/{PID}/files/{kind}/{ref['id']}/{ref['version']}/review"
    r = c.post(url, json={"decision": "retire", "by": "m"}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert c.get("/posts/ready", headers=POSTER_AUTH).json() == {"items": [], "total": 0}


def test_an_approved_teaser_is_not_offered_once_a_spoiler_rule_matches_it(mint):
    """Must never: an approved draft is offered for posting while a spoiler rule added since matches it."""
    build, root, store, tmp_path = mint
    d = teaser(build(), root, store)["draft"]
    rules = tmp_path / "spoilers.txt"
    rules.write_text("a phrase nothing here says\n")
    assert build(spoilers=rules).get("/posts/ready", headers=POSTER_AUTH).json()["total"] == 1
    rules.write_text(" ".join(d["texts"]["quote"].split()[:4]) + "\n")
    assert build(spoilers=rules).get("/posts/ready", headers=POSTER_AUTH).json() == {"items": [], "total": 0}


def test_a_spoiler_rule_added_while_the_server_runs_holds_an_approved_teaser(mint):
    """Must never: a new rule waits for a restart before it holds a teaser, or an unreadable list holds nothing."""
    build, root, store, tmp_path = mint
    rules = tmp_path / "spoilers.txt"
    rules.write_text("a phrase nothing here says\n")
    c = build(spoilers=rules)
    d = teaser(c, root, store)["draft"]
    assert c.get("/posts/ready", headers=POSTER_AUTH).json()["total"] == 1
    rules.write_text(" ".join(d["texts"]["quote"].split()[:4]) + "\n")
    assert c.get("/posts/ready", headers=POSTER_AUTH).json() == {"items": [], "total": 0}
    for broken in (b"re:(", b"\xff"):
        rules.write_bytes(broken)
        assert c.get("/posts/ready", headers=POSTER_AUTH).status_code == 503
    rules.unlink()
    assert c.get("/posts/ready", headers=POSTER_AUTH).status_code == 503


def test_an_approved_teaser_is_not_offered_again_once_a_newer_project_version_is_approved(mint):
    """Must never: retiring a project stops holding its teasers when project.yaml is replaced by the next version."""
    build, root, store, _ = mint
    c = build()
    teaser(c, root, store)
    r = c.post(f"/projects/{PID}/files/project/{PID}/1/review", json={"decision": "retire", "by": "m"}, headers=AUTH)
    assert r.status_code == 200, r.text
    f = root / "project.yaml"
    text = re.sub(r"^version: 1\b", "version: 2", f.read_text(), flags=re.MULTILINE)
    f.write_text(re.sub(r"^status: retired\b", "status: approved", text, flags=re.MULTILINE))
    now = c.get(f"/projects/{PID}", headers=AUTH).json()
    assert '"version": 2' in json.dumps(now) and "retired" not in f.read_text().split("title:")[0]
    assert c.get("/posts/ready", headers=POSTER_AUTH).json() == {"items": [], "total": 0}


def test_the_tracker_fills_posted_and_minted_from_the_record(mint):
    build, root, store, _ = mint
    c = build()
    d = teaser(c, root, store)

    def stages():
        return c.get(f"/projects/{PID}/tracker").json()["teasers"][0]["stages"]

    assert stages()["image_made"] is True and stages()["posted"] is False and stages()["minted"] is False
    c.post(f"/drafts/{d['id']}/posted", json=post_body(d["draft"]["image_sha256"]), headers=POSTER_AUTH)
    assert stages()["posted"] is True and stages()["minted"] is False
    r = c.post(f"/drafts/{d['id']}/publish", json={}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert stages()["minted"] is True
    assert c.get("/posts/ready", headers=POSTER_AUTH).json()["items"][0]["status"] == "published"


def test_the_tracker_lists_a_teasers_drafts_newest_first_and_one_whose_posts_cant_be_read(mint):
    build, root, store, tmp = mint
    c = build()
    first, second = teaser(c, root, store, approve=False), teaser(c, root, store, n=2)
    c.post(
        f"/drafts/{first['id']}/review",
        json={"role": "moderator", "approve": True, "by": "m", "image_sha256": shown_image(c, first["id"])},
        headers=AUTH,
    )

    def listed():
        t = c.get(f"/projects/{PID}/tracker").json()["teasers"][0]
        return [d["id"] for d in t["drafts"]], t["stages"]["posted"]

    assert listed() == ([second["id"], first["id"]], False)  # the review of the older one doesn't move it up
    (tmp / "drafts" / second["id"] / "posts.json").write_text("{bad")
    assert listed() == ([second["id"], first["id"]], False)
    assert c.get("/posts/ready", headers=POSTER_AUTH).json()["total"] == 0  # it may be posted already
    with pytest.raises(DraftError, match="posts can't be read"):
        export_teasers(teaser_drafts(DraftStore(tmp / "drafts"), PID), (), tmp / "x")


# -- publishing (optional, for either kind) ---------------------------------------------------------


def test_a_teaser_publishes_with_teaser_provenance_and_a_derived_asset_id(mint):
    build, root, store, _ = mint
    c = build()
    d = teaser(c, root, store)
    r = c.post(f"/drafts/{d['id']}/publish", json={}, headers=AUTH)
    assert r.status_code == 200, r.text
    pub = r.json()["published"]
    doc, t = pub["metadata"], d["draft"]["teaser"]
    asset = teaser_asset_id(PID, "T1")
    assert pub["voucher"]["asset_id"] == "0x" + asset.hex() and pub["voucher"]["to"] == OWNER
    assert pub["voucher"]["content_hash"] == "0x" + content_hash(doc).hex()
    assert doc["name"] == d["draft"]["name"] and doc["description"] == t["alt"] and doc["attributes"] == []
    prov = doc["provenance"]
    assert set(prov) == {
        "kind", "project", "links", "number", "line", "identity", "scene", "presence", "background", "frame", "art",
        "asset_id", "inpaint",
    }  # fmt: skip
    assert prov["kind"] == "teaser" and prov["number"] == "T1" and prov["presence"] == "embodied"
    for k in ("project", "links", "line", "identity", "scene"):
        assert prov[k] == t[k]
    assert prov["background"] == t["background"] and prov["frame"] == d["draft"]["frame"]
    req = d["draft"]["request"]
    assert prov["inpaint"] == {
        "seed": req["seed"], "attempts": len(d["draft"]["attempts"]), "model": req["model"],
        "image_sha256": req["init_image"]["sha256"], "mask_sha256": req["init_image"]["mask_sha256"], "denoise": 1,
    }  # fmt: skip
    assert TeaserProvenance.model_validate(prov).to_json() == prov  # round-trips, so it hashes the same
    domain = Domain(chain_id=pub["typed_data"]["domain"]["chainId"], verifying_contract=CARD)
    sig = bytes.fromhex(pub["signature"].removeprefix("0x"))
    assert recover(MintVoucher.model_validate(pub["voucher"]), domain, sig) == SIGNER.address
    assert c.post(f"/drafts/{d['id']}/publish", json={}, headers=AUTH).status_code == 409  # once


def test_a_viewpoint_teaser_records_no_inpainting(world):  # noqa: F811
    root, frames, store = world
    bg, _ = rendered_background(store, root, "shoreline")
    choose(root, "T2", bg.id)
    made = _make(root, frames, store, "T2", renderer=None)
    prov = made.draft.teaser_provenance("bafkreif3iky42eg7i5ipwrs47kxqvk5l4gfq5ucyxja4pmsddchc2mu7dm")
    assert prov.presence == "viewpoint" and prov.inpaint is None and "inpaint" not in prov.to_json()
    with pytest.raises(ValueError, match="records its inpainting"):
        TeaserProvenance.model_validate(prov.model_dump() | {"presence": "embodied"})
    with pytest.raises(ValueError, match="derived from its project and number"):
        TeaserProvenance.model_validate(prov.model_dump() | {"asset_id": "0x" + "11" * 32})


def test_the_teaser_asset_id_is_fixed_by_project_and_number():
    assert teaser_asset_id("p", "T1") == keccak256(b"argus-mint/teaser/p/T1")
    ids = {(p, n): teaser_asset_id(p, n) for p in ("p", "q") for n in ("T1", "T2")}
    assert len(set(ids.values())) == len(ids)  # every pair apart, (p, T1) and (q, T2) included
    with pytest.raises(ValueError):
        teaser_asset_id("a/b", "T1")


def test_card_metadata_is_byte_identical():
    """Must never: card metadata changing. A card published before teasers could be, republished
    from its draft, gives the same metadata bytes, content hash, voucher and signature."""
    detail = json.loads((Path(__file__).parent / "fixtures" / "published-card" / "detail.json").read_text())
    pub = detail["published"]
    art, image = b"art", b"image"  # the pinned CIDs stand for the bytes; only the hashes must agree
    d = CardDraft.model_validate(detail["draft"])
    sha = hashlib.sha256(image).hexdigest()
    d = d.model_copy(
        update={"art_sha256": hashlib.sha256(art).hexdigest(), "image_sha256": sha,
                "reviews": tuple(r.model_copy(update={"image_sha256": sha}) for r in d.reviews)}
    )  # fmt: skip

    class Recorded(LocalPinner):
        def pin_bytes(self, data: bytes, name: str) -> str:
            return pub["render"]["art_cid"] if data == art else pub["render"]["image_cid"]

    dom = pub["typed_data"]["domain"]
    out = publish(
        d, art, image, pinner=Recorded(), signer=RECORDED_SIGNER, chain_id=dom["chainId"],
        card=dom["verifyingContract"],
        price=pub["voucher"]["price"], deadline=pub["voucher"]["deadline"],
    )  # fmt: skip
    out = json.loads(json.dumps(out))
    assert canonical(out["metadata"]) == canonical(pub["metadata"])
    assert Provenance.model_validate(out["metadata"]["provenance"]).to_json() == pub["metadata"]["provenance"]
    assert out["voucher"] == pub["voucher"] and out["signature"] == pub["signature"]
    assert out["typed_data"] == pub["typed_data"] and out["render"] == pub["render"]


# -- anchoring and export (the chain part is in test_cli_chain) -------------------------------------


def _record(epoch: int, leaves: list[AnchorLeaf], tree_path: Path) -> AnchorRecord:
    tree = merkle.build([leaf_value(x) for x in leaves])
    tree_path.write_text(json.dumps(tree.dump()))
    return AnchorRecord(
        epoch=epoch, root="0x" + tree.root.hex(), count=len(tree), leaves=tuple(leaves), tree=str(tree_path),
        network="anvil", chain_id=31337, ledger=CARD, tx="0x" + "ab" * 32, block=7, sender=SIGNER.address,
        anchored_at=datetime.now(UTC),
    )  # fmt: skip


def test_each_anchor_takes_the_posted_teasers_no_earlier_anchor_holds(mint):
    build, root, store, tmp = mint
    c = build()
    t1 = teaser(c, root, store, "T1")
    t2 = teaser(c, root, store, "T2", scene="shoreline")
    teaser(c, root, store, "T1", approve=False, n=2)
    drafts = DraftStore(tmp / "drafts")
    assert anchor_leaves(teaser_drafts(drafts, PID), ()) == []  # nothing posted

    for d in (t2, t1):
        c.post(f"/drafts/{d['id']}/posted", json=post_body(d["draft"]["image_sha256"]), headers=POSTER_AUTH)
    leaves = anchor_leaves(teaser_drafts(drafts, PID), ())
    assert [(x.number, x.draft, x.sha256) for x in leaves] == [
        ("T1", t1["id"], t1["draft"]["image_sha256"]), ("T2", t2["id"], t2["draft"]["image_sha256"])
    ]  # fmt: skip
    assert leaf_value(leaves[0]) == bytes.fromhex(t1["draft"]["image_sha256"])

    anchors = AnchorStore(tmp / "anchors")
    anchors.add(PID, _record(1, leaves[:1], tmp / "tree-1.json"))
    assert anchor_leaves(teaser_drafts(drafts, PID), anchors.load(PID)) == leaves[1:]


class FreshLedger:
    """A ledger where epoch 1 is still free, as on a new deployment."""

    @staticmethod
    def contract(w3, name, address):
        root_of = lambda epoch: type("Call", (), {"call": lambda self: (b"\0" * 32, 0, 0)})()  # noqa: E731
        anchor_fn = lambda epoch, root, count: (epoch, root, count)  # noqa: E731
        fns = type("F", (), {"root": staticmethod(root_of), "anchor": staticmethod(anchor_fn)})()
        return type("Ledger", (), {"address": address, "functions": fns})()

    @staticmethod
    def send(w3, fn, sender, value=0):
        return {"transactionHash": b"\xaa" * 32, "blockNumber": 7, "gasUsed": 21000}


def test_anchoring_never_overwrites_a_recorded_anchors_tree(mint, monkeypatch):
    """Epoch 1's tree is the only proof of its landed root: anchoring epoch 1 again where the chain
    allows it (another ledger or network) must not write the new tree over it."""
    build, root, store, tmp = mint
    c = build()
    for d in (teaser(c, root, store, "T1"), teaser(c, root, store, "T2", scene="shoreline")):
        c.post(f"/drafts/{d['id']}/posted", json=post_body(d["draft"]["image_sha256"]), headers=POSTER_AUTH)
    drafts = DraftStore(tmp / "drafts")
    anchors = AnchorStore(tmp / "anchors")
    first = anchor_leaves(teaser_drafts(drafts, PID), ())[:1]
    kept = anchors.default_tree(PID, 1)
    kept.parent.mkdir(parents=True)
    anchors.add(PID, _record(1, first, kept))
    before = kept.read_bytes()

    monkeypatch.setattr(cli, "_chain", lambda *a: (FreshLedger, networks.get("anvil"), None))
    args = ["--drafts", str(tmp / "drafts"), "--anchors", str(tmp / "anchors")]
    r = CliRunner().invoke(cli.app, ["teasers", "anchor", PID, "--ledger", SIGNER.address, "--epoch", "1", *args])
    assert kept.read_bytes() == before
    assert r.exit_code == 1 and "holds the tree of epoch 1" in r.output
    assert anchors.load(PID)[0].tree == str(kept)


def test_an_anchor_with_no_sender_leaves_no_tree_to_block_its_retry(mint, monkeypatch):
    """The sender is resolved before the tree is written: a missing account fails with nothing on disk,
    so the retry with an account isn't refused for a tree path a failed run left behind."""
    build, root, store, tmp = mint
    c = build()
    d = teaser(c, root, store, "T1")
    c.post(f"/drafts/{d['id']}/posted", json=post_body(d["draft"]["image_sha256"]), headers=POSTER_AUTH)

    monkeypatch.setattr(cli, "_chain", lambda *a: (FreshLedger, networks.get("anvil"), None))
    monkeypatch.delenv(KEY_ENV, raising=False)
    args = ["--drafts", str(tmp / "drafts"), "--anchors", str(tmp / "anchors")]
    r = CliRunner().invoke(cli.app, ["teasers", "anchor", PID, "--ledger", SIGNER.address, "--epoch", "1", *args])
    assert r.exit_code == 2 and "needs a sending account" in r.output
    tree = AnchorStore(tmp / "anchors").default_tree(PID, 1)
    assert not tree.exists() and not (tree.parent.exists() and any(tree.parent.iterdir()))

    # Retry with a sending key succeeds and writes the tree matching the anchored root.
    monkeypatch.setenv(KEY_ENV, "0x" + "11" * 32)
    r2 = CliRunner().invoke(cli.app, ["teasers", "anchor", PID, "--ledger", SIGNER.address, "--epoch", "1", *args])
    assert r2.exit_code == 0, r2.output
    assert tree.is_file()
    out = json.loads(r2.output)
    assert json.loads(tree.read_text())["tree"][0] == out["root"]


def test_anchor_refuses_to_overwrite_existing_tree_and_rechecks_chain_before_send(tmp_path, monkeypatch):
    """`anchor` never overwrites an existing `--tree` dump (even from a concurrent racer that lands between
    the initial chain check and the dump/send), and re-checks the chain immediately before sending."""
    first = merkle.build([b"\x01" * 32])
    second = merkle.build([b"\x02" * 32])
    leaves = tmp_path / "leaves.txt"
    leaves.write_text("0x" + ("02" * 32) + "\n")
    tree_out = tmp_path / "epoch-1-tree.json"
    first_dump = json.dumps(first.dump(), indent=2) + "\n"

    monkeypatch.setenv(KEY_ENV, "0x" + "11" * 32)
    monkeypatch.setattr(cli, "_chain", lambda *a: (FreshLedger, networks.get("anvil"), None))
    tree_out.write_text(first_dump)
    r = CliRunner().invoke(
        cli.app, ["anchor", str(leaves), "--ledger", SIGNER.address, "--epoch", "1", "--tree", str(tree_out)]
    )
    assert r.exit_code == 1 and "already exists" in r.output
    assert tree_out.read_text() == first_dump

    # Concurrent racer: epoch is free at the initial check, then the winner writes tree_out and anchors on-chain
    # while the loser resolves its sender, before the loser writes its dump or sends a transaction.
    tree_out.unlink()
    anchored: list[tuple[bytes, int, int]] = []
    sent: list[object] = []

    class RacingLedger:
        @staticmethod
        def contract(w3, name, address):
            def root_of(epoch):
                val = anchored[0] if anchored else (b"\0" * 32, 0, 0)
                return type("Call", (), {"call": lambda self: val})()

            anchor_fn = lambda epoch, root, count: (epoch, root, count)  # noqa: E731
            fns = type("F", (), {"root": staticmethod(root_of), "anchor": staticmethod(anchor_fn)})()
            return type("Ledger", (), {"address": address, "functions": fns})()

        @staticmethod
        def send(w3, fn, sender, value=0):
            sent.append(fn)
            return {"transactionHash": b"\xbb" * 32, "blockNumber": 8, "gasUsed": 21000}

    real_sender = cli._sender

    def slow_sender(account):
        out = real_sender(account)
        tree_out.write_text(first_dump)
        anchored.append((first.root, len(first), 100))
        return out

    monkeypatch.setattr(cli, "_chain", lambda *a: (RacingLedger, networks.get("anvil"), None))
    monkeypatch.setattr(cli, "_sender", slow_sender)
    r2 = CliRunner().invoke(
        cli.app, ["anchor", str(leaves), "--ledger", SIGNER.address, "--epoch", "1", "--tree", str(tree_out)]
    )
    assert r2.exit_code == 1 and "already anchored" in r2.output
    assert tree_out.read_text() == first_dump
    assert json.loads(tree_out.read_text())["tree"][0] != "0x" + second.root.hex()
    assert sent == []


def test_export_writes_the_reviewed_png_and_its_record(mint):
    build, root, store, tmp = mint
    c = build()
    d = teaser(c, root, store)
    sha = d["draft"]["image_sha256"]
    c.post(f"/drafts/{d['id']}/posted", json=post_body(sha), headers=POSTER_AUTH)
    drafts = DraftStore(tmp / "drafts")
    anchors = AnchorStore(tmp / "anchors")
    leaves = anchor_leaves(teaser_drafts(drafts, PID), ())
    anchors.add(PID, _record(3, leaves, tmp / "tree-3.json"))

    out = tmp / "export"
    summary = export_teasers(teaser_drafts(drafts, PID), anchors.load(PID), out, BackgroundStore(tmp / "backgrounds"))
    assert summary == [{"number": "T1", "draft": d["id"], "sha256": sha, "posts": 1}]
    png = (out / "T1.png").read_bytes()
    assert png == c.get(f"/drafts/{d['id']}/image").content and hashlib.sha256(png).hexdigest() == sha
    rec = json.loads((out / "T1.json").read_text())
    assert rec["image"] == {"file": "T1.png", "sha256": sha} and rec["draft"] == d["id"]
    assert rec["teaser"] == d["draft"]["teaser"] and rec["frame"] == d["draft"]["frame"]
    req = d["draft"]["request"]
    assert rec["render"]["seed"] == req["seed"] and rec["render"]["checkpoint"] == req["model"]
    assert rec["render"]["loras"] == req["loras"] and rec["render"]["init_image"] == req["init_image"]
    assert rec["background"]["id"] == d["draft"]["teaser"]["background"]["id"] and rec["background"]["checkpoint"]
    assert [p["where"] for p in rec["posts"]] == ["bluesky"] and len(rec["reviews"]) == 2
    (a,) = rec["anchors"]
    assert "leaves" not in a
    assert a["epoch"] == 3 and merkle.verify(bytes.fromhex(a["root"][2:]), bytes.fromhex(sha), a["proof"])


def test_a_teaser_that_cant_be_read_in_full_is_named_not_dropped_in_silence(mint):
    build, root, store, tmp = mint
    c = build()
    first, second = teaser(c, root, store), teaser(c, root, store, "T2", scene="shoreline")
    drafts = tmp / "drafts"
    args = ["export", PID, "--out", str(tmp / "x"), "--drafts", str(drafts), "--anchors", str(tmp / "anchors")]
    r = CliRunner().invoke(cli.app, [*args, "--backgrounds", str(tmp / "nowhere")])
    assert r.exit_code == 1 and "background: no background lamp-room-v1-01" in r.output

    (drafts / first["id"] / "draft.json").write_text("{bad")
    r = CliRunner().invoke(cli.app, args)
    assert r.exit_code == 0 and [t["draft"] for t in json.loads(r.stdout)["teasers"]] == [second["id"]]
    assert "teaser_draft_unreadable" in r.stderr and first["id"] in r.stderr


def test_export_cli_and_the_anchor_command_refuse_when_nothing_is_posted(mint):
    build, root, store, tmp = mint
    c = build()
    d = teaser(c, root, store)
    runner = CliRunner()
    args = ["--drafts", str(tmp / "drafts"), "--anchors", str(tmp / "anchors")]
    r = runner.invoke(cli.app, ["teasers", "anchor", PID, "--ledger", CARD, "--epoch", "1", *args])
    assert r.exit_code == 1 and "no posted teaser" in r.output

    r = runner.invoke(cli.app, ["export", PID, "--out", str(tmp / "x"), *args])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["teasers"][0]["draft"] == d["id"]
    assert (tmp / "x" / "T1.png").read_bytes() == c.get(f"/drafts/{d['id']}/image").content
    r = runner.invoke(cli.app, ["export", "nope", "--out", str(tmp / "y"), *args])
    assert r.exit_code == 1 and "no approved teaser" in r.output

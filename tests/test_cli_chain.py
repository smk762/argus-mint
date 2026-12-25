"""`submit`, `freeze`, `anchor` and `teasers anchor` against a live anvil node, signing from a Foundry-style keystore."""

from __future__ import annotations

import json

import pytest
from eth_account import Account
from typer.testing import CliRunner

from argus_mint import merkle
from argus_mint.cli import app
from argus_mint.keys import KEY_ENV, PASSWORD_FILE_ENV

from .conftest import ANVIL_KEY0
from .test_teasers import world  # noqa: F401 - a fixture

pytestmark = pytest.mark.anvil
runner = CliRunner()
CID = "bafkreif3iky42eg7i5ipwrs47kxqvk5l4gfq5ucyxja4pmsddchc2mu7dm"


@pytest.fixture
def ops(w3, tmp_path):
    """The deployer (anvil account 0) as an encrypted keystore plus a password file."""
    ks = tmp_path / "deployer"
    ks.write_text(json.dumps(Account.encrypt(ANVIL_KEY0, "pw", iterations=2)))
    pw = tmp_path / "pw"
    pw.write_text("pw\n")
    return {"account": str(ks), "env": {PASSWORD_FILE_ENV: str(pw)}, "address": Account.from_key(ANVIL_KEY0).address}


def _chain_args(anvil_url, ops):
    return ["--network", "anvil", "--rpc-url", anvil_url, "--account", ops["account"]]


def _voucher(tmp_path, template_doc, card, to, *publish):
    """A `publish` output: placeholder art, approved, local pins, signed by anvil account 0, marked live."""
    from .test_cli import approve, make_draft

    d, _ = make_draft(tmp_path, template_doc, "--placeholder", "--to", to)
    approve(d)
    result = runner.invoke(app, ["publish", str(d), "--card", card, "--network", "anvil", "--dry-run", *publish])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    # Stand-in for a live publish (the chain doesn't care about the art): a dry run signs with a
    # throwaway key, so sign the voucher again with anvil account 0, as a live run would.
    from argus_mint.vouchers import Domain, MintVoucher, sign

    domain = Domain(chain_id=out["typed_data"]["domain"]["chainId"], verifying_contract=card)
    out["signature"] = (
        "0x" + sign(MintVoucher.model_validate(out["voucher"]), domain, Account.from_key(ANVIL_KEY0)).hex()
    )
    out["dry_run"] = False
    voucher = tmp_path / "voucher.json"
    voucher.write_text(json.dumps(out))
    return voucher


def test_submit_and_freeze(w3, deploy, anvil_url, ops, tmp_path, template_doc):
    admin, player = ops["address"], w3.eth.accounts[3]
    card = deploy("Card", "Cards", "CARD", "", admin, admin, admin, admin, 0)
    voucher = _voucher(tmp_path, template_doc, card.address, player, "--price", "1000")
    submit = ["submit", str(voucher), "--card", card.address, *_chain_args(anvil_url, ops)]

    result = runner.invoke(app, submit, env=ops["env"])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["token_id"] == 1 and out["from"] == admin and out["to"] == player
    assert card.functions.ownerOf(1).call() == player
    assert w3.eth.get_balance(card.address) == 1000  # the voucher's price was sent
    assert out["metadata_uri"].startswith("ipfs://")

    again = runner.invoke(app, submit, env=ops["env"])
    assert again.exit_code == 1 and "already minted as token 1" in again.output

    freeze = ["freeze", "--card", card.address, "--token-id", "1", "--uri", CID, *_chain_args(anvil_url, ops)]
    result = runner.invoke(app, freeze, env=ops["env"])
    assert result.exit_code == 0, result.output
    assert card.functions.tokenURI(1).call() == f"ipfs://{CID}"
    again = runner.invoke(app, freeze, env=ops["env"])
    assert again.exit_code == 1 and "already frozen" in again.output


def test_submit_refuses_dry_runs_wrong_chain_and_bad_signers(w3, deploy, anvil_url, ops, tmp_path, template_doc):
    admin = ops["address"]
    outsider = Account.create()
    card = deploy("Card", "Cards", "CARD", "", admin, outsider.address, admin, admin, 0)  # admin can't sign
    voucher = _voucher(tmp_path, template_doc, card.address, w3.eth.accounts[3])
    submit = ["submit", str(voucher), "--card", card.address, *_chain_args(anvil_url, ops)]

    result = runner.invoke(app, submit, env=ops["env"])
    assert result.exit_code == 1 and "does not hold SIGNER_ROLE" in result.output

    dry = json.loads(voucher.read_text()) | {"dry_run": True}
    voucher.write_text(json.dumps(dry))
    result = runner.invoke(app, submit, env=ops["env"])
    assert result.exit_code == 1 and "dry run" in result.output

    other_chain = json.loads(voucher.read_text()) | {"dry_run": False}
    other_chain["typed_data"]["domain"]["chainId"] = 84532
    voucher.write_text(json.dumps(other_chain))
    result = runner.invoke(app, submit, env=ops["env"])
    assert result.exit_code == 1 and "chain 84532" in result.output


def test_revert_is_explained(w3, deploy, anvil_url, ops):
    admin = ops["address"]
    card = deploy("Card", "Cards", "CARD", "", admin, admin, admin, admin, 0)
    freeze = ["freeze", "--card", card.address, "--token-id", "99", "--uri", CID, *_chain_args(anvil_url, ops)]
    result = runner.invoke(app, freeze, env=ops["env"])
    assert result.exit_code == 1
    assert "ERC721NonexistentToken(99)" in result.output


def test_anchor(w3, deploy, anvil_url, ops, tmp_path):
    from argus_mint.ledger import LedgerClient

    ledger = deploy("Ledger", ops["address"], ops["address"])
    values = [bytes([i]) * 32 for i in range(1, 6)]
    leaves = tmp_path / "leaves.txt"
    leaves.write_text("# battle log, epoch 7\n" + "\n".join("0x" + v.hex() for v in values) + "\n\n")
    tree_file = tmp_path / "tree.json"
    args = ["anchor", str(leaves), "--ledger", ledger.address, "--epoch", "7", "--tree", str(tree_file)]

    result = runner.invoke(app, [*args, *_chain_args(anvil_url, ops)], env=ops["env"])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    tree = merkle.load(json.loads(tree_file.read_text()))
    assert out["root"] == "0x" + tree.root.hex() and out["count"] == 5
    client = LedgerClient(w3, ledger.address)
    assert client.root(7).root == tree.root
    assert client.verify(7, values[2], tree.proof(2))

    again = runner.invoke(app, [*args, *_chain_args(anvil_url, ops)], env=ops["env"])
    assert again.exit_code == 1 and "already anchored" in again.output


def test_chain_commands_need_an_account(deploy, anvil_url, ops):
    card = deploy("Card", "Cards", "CARD", "", ops["address"], ops["address"], ops["address"], ops["address"], 0)
    args = ["freeze", "--card", card.address, "--token-id", "1", "--uri", CID, "--network", "anvil"]
    result = runner.invoke(app, [*args, "--rpc-url", anvil_url], env={KEY_ENV: "", "ARGUS_MINT_ACCOUNT": ""})
    assert result.exit_code == 2
    assert "needs a sending account" in result.output


def test_teasers_anchor_takes_each_batch_of_posted_teasers(w3, deploy, anvil_url, ops, tmp_path, world):  # noqa: F811
    """`teasers anchor`: the posted teasers' image sha256s, tree written first, the anchor recorded."""
    from datetime import UTC, datetime

    from argus_mint.cards import DraftStore, Post, review
    from argus_mint.ledger import LedgerClient
    from argus_mint.posting import AnchorStore

    from .test_teasers import PID, Stub, _make, choose, rendered_background

    root, frames, store = world
    drafts = DraftStore(tmp_path / "drafts")
    shas = []
    for number, scene in (("T1", "lamp-room"), ("T2", "shoreline")):
        bg, _ = rendered_background(store, root, scene)
        choose(root, number, bg.id)
        made = _make(root, frames, store, number, renderer=Stub())
        d = review(review(made.draft, role="moderator", approve=True, by="m"), role="owner", approve=True, by="o")
        drafts.save(number.lower() + "-draft", d, made.art, made.image)
        shas.append(d.image_sha256)
    post = Post(where="bluesky", at=datetime.now(UTC), sha256=shas[0], recorded_at=datetime.now(UTC), by="poster")
    drafts.add_post("t1-draft", post)

    ledger = deploy("Ledger", ops["address"], ops["address"])
    where = ["--drafts", str(tmp_path / "drafts"), "--anchors", str(tmp_path / "anchors")]
    args = ["teasers", "anchor", PID, "--ledger", ledger.address, "--epoch", "1", *where, *_chain_args(anvil_url, ops)]
    result = runner.invoke(app, args, env=ops["env"])
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    (record,) = AnchorStore(tmp_path / "anchors").load(PID)
    tree = merkle.load(json.loads((tmp_path / "anchors" / PID / "epoch-1-tree.json").read_text()))
    assert record.tree == str((tmp_path / "anchors" / PID / "epoch-1-tree.json").resolve())
    assert out["root"] == record.root == "0x" + tree.root.hex() and record.count == 1 and record.tx == out["tx"]
    assert [x.sha256 for x in record.leaves] == [shas[0]]
    client = LedgerClient(w3, ledger.address)
    assert client.root(1).root == tree.root and client.verify(1, bytes.fromhex(shas[0]), tree.proof(0))

    again = runner.invoke(app, args, env=ops["env"])  # nothing new is posted
    assert again.exit_code == 1 and "no posted teaser" in again.output

    drafts.add_post("t2-draft", post.model_copy(update={"sha256": shas[1]}))
    taken = runner.invoke(app, args, env=ops["env"])  # the next batch, on a used epoch
    assert taken.exit_code == 1 and "already anchored" in taken.output
    result = runner.invoke(app, [*args[:6], "2", *args[7:]], env=ops["env"])
    assert result.exit_code == 0, result.output
    second = AnchorStore(tmp_path / "anchors").load(PID)[1]
    assert second.epoch == 2 and [x.sha256 for x in second.leaves] == [shas[1]]


def test_an_unconfirmed_teaser_anchor_keeps_its_tree(w3, deploy, anvil_url, ops, tmp_path, monkeypatch):
    """A receipt timeout isn't a failure: the anchor may land, and its tree is the only proof of that root."""
    from argus_mint import chain, posting

    batch = [posting.AnchorLeaf(draft="d1", number="T1", sha256="11" * 32)]
    monkeypatch.setattr(posting, "teaser_drafts", lambda store, project: [])
    monkeypatch.setattr(posting, "anchor_leaves", lambda drafts, done: list(batch))
    ledger = deploy("Ledger", ops["address"], ops["address"])
    args = ["teasers", "anchor", "proj", "--ledger", ledger.address, "--epoch", "1", "--anchors", str(tmp_path)]
    args += _chain_args(anvil_url, ops)
    send = chain.send
    monkeypatch.setattr(chain, "send", lambda *a, **kw: send(*a, **kw, timeout=0.3))
    w3.provider.make_request("evm_setAutomine", [False])
    try:
        pending = runner.invoke(app, args, env=ops["env"])
        assert pending.exit_code == 1 and "was sent but isn't confirmed" in pending.output
        assert "failed" not in pending.output
        tree = tmp_path / "proj" / "epoch-1-tree.json"
        before = tree.read_bytes()
        batch.append(posting.AnchorLeaf(draft="d2", number="T2", sha256="22" * 32))  # posted meanwhile
        again = runner.invoke(app, args, env=ops["env"])
        assert again.exit_code == 1 and "holds a different tree" in again.output
        assert tree.read_bytes() == before
        tree.write_text("")
        damaged = runner.invoke(app, args, env=ops["env"])
        assert damaged.exit_code == 1 and "holds a different tree" in damaged.output and tree.read_text() == ""
        tree.write_bytes(before)
    finally:
        w3.provider.make_request("evm_setAutomine", [True])
        w3.provider.make_request("evm_mine", [])
    assert "0x" + ledger.functions.root(1).call()[0].hex() == json.loads(before)["tree"][0]

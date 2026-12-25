from __future__ import annotations

import json
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from typer.testing import CliRunner

from argus_mint import networks
from argus_mint.cli import app
from argus_mint.indexer import Web3Rpc


def test_base_networks():
    assert networks.get("base-sepolia") is networks.BASE_SEPOLIA
    assert networks.get("Base_Sepolia") is networks.BASE_SEPOLIA
    assert networks.BASE.tx_url("0xabc") == "https://basescan.org/tx/0xabc"
    assert networks.ANVIL.tx_url("0x1") is None
    with pytest.raises(ValueError, match="unknown network"):
        networks.get("polygon")


class _Eth:
    block_number = 100

    def get_block(self, tag):
        return {"number": {"safe": 90, "finalized": 70}[tag], "hash": b"\x00" * 32}


class _W3:
    eth = _Eth()


@pytest.mark.parametrize(("head", "expected"), [("latest", 100), ("safe", 90), ("finalized", 70)])
def test_web3rpc_head(head, expected):
    assert Web3Rpc(_W3(), head=head).block_number() == expected


def test_web3rpc_rejects_unknown_head():
    with pytest.raises(ValueError):
        Web3Rpc(_W3(), head="pending")


def test_cli_network_sets_chain_id(tmp_path, template_doc):
    from .test_cli import approve, make_draft

    out, _ = make_draft(tmp_path, template_doc, "--placeholder")
    approve(out)
    base = ["publish", str(out), "--card", "0x5FbDB2315678afecb367f032d93F642f64180aa3", "--dry-run"]
    runner = CliRunner()
    default = json.loads(runner.invoke(app, base).stdout)
    assert default["typed_data"]["domain"]["chainId"] == 84532  # Base Sepolia by default
    mainnet = json.loads(runner.invoke(app, [*base, "--network", "base"]).stdout)
    assert mainnet["typed_data"]["domain"]["chainId"] == 8453
    # the server's variable never moves a command to mainnet: only the flag does
    from_env = json.loads(runner.invoke(app, base, env={"ARGUS_MINT_NETWORK": "base"}).stdout)
    assert from_env["typed_data"]["domain"]["chainId"] == 84532
    assert runner.invoke(app, [*base, "--network", "polygon"]).exit_code != 0


@pytest.mark.parametrize(
    ("failing", "expected"),
    [("eth_sendRawTransaction", "may have been sent"), ("eth_getTransactionReceipt", "was sent but isn't confirmed")],
)
def test_a_send_with_no_clear_answer_is_not_reported_as_failed(failing, expected, monkeypatch):
    """The node drops the connection on the send, or answers the receipt poll with a JSON-RPC error: it may land."""
    pytest.importorskip("web3")
    import requests
    from eth_account import Account
    from web3 import Web3

    from argus_mint import chain

    sent = []

    def answer(self, method, params):
        if method == "eth_sendRawTransaction":
            sent.append(Web3.keccak(hexstr=params[0]))
            if failing == method:
                raise requests.ReadTimeout("slow")
            return {"jsonrpc": "2.0", "id": 1, "result": "0x" + "ab" * 32}
        if method == failing:
            return {"jsonrpc": "2.0", "id": 1, "error": {"code": -32016, "message": "over rate limit"}}
        return {"jsonrpc": "2.0", "id": 1, "result": "0x0"}

    monkeypatch.setattr(Web3.HTTPProvider, "make_request", answer)
    w3 = Web3(chain._Provider("http://node.invalid"))
    assert "eth_sendRawTransaction" not in w3.provider.exception_retry_configuration.method_allowlist  # posted once
    assert "eth_call" in w3.provider.exception_retry_configuration.method_allowlist

    class Fn:
        def build_transaction(self, tx):
            return tx | {"to": "0x" + "11" * 20, "gas": 21000, "gasPrice": 1, "chainId": 1, "data": b""}

    with pytest.raises(chain.TxPending, match=expected) as e:
        chain.send(w3, Fn(), Account.create())
    assert len(sent) == 1 and "0x" + bytes(sent[0]).hex() in str(e.value)


def test_rpc_errors_never_carry_the_provider_key():
    pytest.importorskip("web3")
    from argus_mint.chain import NoRpcAvailable, connect, redact_url

    urls = ["http://127.0.0.1:1/v3/SECRETKEY?apikey=SECRET2", "http://user:SECRET3@127.0.0.1:1/"]
    with pytest.raises(NoRpcAvailable) as e:
        connect("base", urls, timeout=0.5)
    assert "SECRET" not in str(e.value) and "http://127.0.0.1:1" in str(e.value)
    # nor in what a traceback or log prints: no web3/httpx error (which repeats the URL) rides along
    assert e.value.__cause__ is None and e.value.__context__ is None
    assert "SECRET" not in "".join(traceback.format_exception(e.value))
    assert redact_url("https://eth-mainnet.g.alchemy.com/v2/KEY") == "https://eth-mainnet.g.alchemy.com"
    assert redact_url("not a url") == "<rpc url>"


@pytest.mark.parametrize("failing", ["eth_call", "eth_sendRawTransaction", "eth_getTransactionReceipt"])
def test_a_failure_after_connect_never_carries_the_provider_key(failing, monkeypatch):
    """A contract read, a send and the wait for its receipt: each against a node that then rate-limits it."""
    pytest.importorskip("web3")
    monkeypatch.setattr("time.sleep", lambda s: None)  # web3 backs off and retries reads
    answers = {
        "eth_chainId": hex(31337), "eth_call": "0x" + "00" * 32, "eth_getTransactionCount": "0x0",
        "eth_estimateGas": "0x5208", "eth_gasPrice": "0x1", "eth_maxPriorityFeePerGas": "0x1",
        "eth_getBlockByNumber": {"number": "0x1", "baseFeePerGas": "0x1"},
        "eth_feeHistory": {"baseFeePerGas": ["0x1"], "gasUsedRatio": [0], "oldestBlock": "0x1", "reward": [["0x1"]]},
        "eth_sendRawTransaction": "0x" + "ab" * 32,
    }  # fmt: skip
    asked = []

    class Node(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body["method"])
            self.send_response(429 if body["method"] == failing else 200)
            self.end_headers()
            self.wfile.write(
                json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": answers.get(body["method"])}).encode()
            )

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Node)
    Thread(target=server.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{server.server_port}"
    args = ["freeze", "--card", "0x5FbDB2315678afecb367f032d93F642f64180aa3", "--token-id", "1", "--network", "anvil",
            "--uri", "bafkreif3iky42eg7i5ipwrs47kxqvk5l4gfq5ucyxja4pmsddchc2mu7dm"]  # fmt: skip
    try:
        result = CliRunner().invoke(app, [*args, "--rpc-url", f"{host}/v2/SECRETKEY"], env={"ARGUS_MINT_SIGNER_KEY": "0x" + "11" * 32})  # fmt: skip
    finally:
        server.shutdown()
        server.server_close()
    assert asked[-1] == failing and result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert f"{host}: HTTPError 429 on {failing}" in result.output
    assert ("was sent but isn't confirmed" in result.output) == (failing == "eth_getTransactionReceipt")
    assert "SECRET" not in result.output + "".join(traceback.format_exception(result.exception))

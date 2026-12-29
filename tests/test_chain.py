from __future__ import annotations

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

import pytest
import requests


def test_transient_4xx_statuses_are_not_refused():
    """408 (Request Timeout) and 429 (Too Many Requests) must not set refused=True,
    because they are transient and the node may have processed the request.
    Only clear rejections (400/401/403) should set refused=True."""
    pytest.importorskip("web3")
    from web3 import Web3

    from argus_mint.chain import RpcError, _Provider

    for status_code, should_be_refused in [
        (400, True),
        (401, True),
        (403, True),
        (408, False),
        (429, False),
    ]:
        mock_response = requests.Response()
        mock_response.status_code = status_code
        mock_response._content = b"{}"
        mock_response.headers["Content-Type"] = "application/json"

        exc = requests.HTTPError(response=mock_response)
        exc.response = mock_response

        with patch.object(Web3.HTTPProvider, "make_request", side_effect=exc):
            provider = _Provider("http://127.0.0.1:8545")
            with pytest.raises(RpcError) as exc_info:
                provider.make_request("eth_sendRawTransaction", ["0x11"])
            assert exc_info.value.refused is should_be_refused, (
                f"status {status_code}: expected refused={should_be_refused}, got {exc_info.value.refused}"
            )


class _Fn:
    def build_transaction(self, tx):
        defaults = {"to": "0x" + "11" * 20, "gas": 21000, "gasPrice": 1, "chainId": 1, "data": b""}
        return defaults | tx

    def transact(self, tx):  # what web3 does with an account the node holds
        return self.w3.eth.send_transaction(self.build_transaction(tx))


def test_fake_build_transaction_preserves_caller_fields():
    tx = _Fn().build_transaction({"to": "0x" + "22" * 20, "chainId": 11155111, "data": b"\xab"})
    assert tx["to"] == "0x" + "22" * 20
    assert tx["chainId"] == 11155111
    assert tx["data"] == b"\xab"


@contextmanager
def _node(send_answer: bytes | None, seen: list[str] | None = None):
    """A node over HTTP: ``send_answer`` is its body for a broadcast (None: it hangs up without one)."""

    class Node(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if seen is not None:
                seen.append(body["method"])
            result = {"number": "0x1", "baseFeePerGas": "0x1"} if body["method"] == "eth_getBlockByNumber" else "0x1"
            answer = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
            if body["method"].startswith("eth_send"):
                answer = send_answer
            if answer is not None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Node)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v2/SECRETKEY"
    finally:
        server.shutdown()
        server.server_close()


REFUSED = b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "insufficient funds"}}'


@pytest.mark.parametrize("signed", [True, False], ids=["signed", "unlocked"])
@pytest.mark.parametrize("answer", [None, b"<html>Bad gateway</html>", b'{"ok": true}'], ids=["none", "html", "shape"])
def test_a_broadcast_with_no_readable_answer_may_have_been_sent(answer, signed):
    pytest.importorskip("web3")
    from eth_account import Account
    from web3 import Web3

    from argus_mint import chain

    account = Account.create()
    fn = _Fn()
    with _node(answer) as url:
        fn.w3 = w3 = Web3(chain._Provider(url))
        with pytest.raises(chain.TxPending, match="may have been sent") as e:
            chain.send(w3, fn, account if signed else account.address)
    msg = str(e.value)
    assert "SECRETKEY" not in msg
    if signed:
        raw_hex = account.key.hex().removeprefix("0x")
        assert raw_hex.lower() not in msg.lower()
        assert f"0x{raw_hex}".lower() not in msg.lower()
        assert repr(account.key) not in msg


@pytest.mark.parametrize("signed", [True, False], ids=["signed", "unlocked"])
def test_a_broadcast_the_node_refused_is_not_pending(signed):
    pytest.importorskip("web3")
    from eth_account import Account
    from web3 import Web3
    from web3.exceptions import Web3RPCError

    from argus_mint import chain

    account = Account.create()
    fn = _Fn()
    seen: list[str] = []
    with _node(REFUSED, seen=seen) as url:
        fn.w3 = w3 = Web3(chain._Provider(url))
        with pytest.raises(Web3RPCError, match="insufficient funds") as e:
            chain.send(w3, fn, account if signed else account.address)
    assert not isinstance(e.value, chain.TxPending)
    assert "eth_getTransactionReceipt" not in seen

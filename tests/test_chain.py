from __future__ import annotations

from unittest.mock import patch

import pytest
import requests

pytestmark = pytest.mark.chain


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


def test_bc14601299_transient_4xx_statuses_are_not_refused():
    """Regression test for pack bc14601299: 408 (Request Timeout) and 429 (Too Many Requests)
    must not set refused=True, because they are transient and the node may have processed
    the request. Only clear rejections (400/401/403) should set refused=True."""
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

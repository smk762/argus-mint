"""Shared web3 plumbing for the chain clients (the ``chain`` extra): bind a committed ABI
to an address, and send a contract call as a transaction and wait for it to land."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from eth_abi import decode as abi_decode

from argus_mint import abi, networks
from argus_mint._codec import hex0x, keccak256
from argus_mint.networks import Network

try:
    from requests import RequestException
    from web3 import Web3
    from web3.contract import Contract
    from web3.exceptions import ContractLogicError, TimeExhausted, Web3Exception, Web3RPCError
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise ImportError("the chain clients need the `chain` extra: pip install 'argus-mint[chain]'") from e

__all__ = [
    "NoRpcAvailable",
    "RpcError",
    "TxFailed",
    "TxPending",
    "connect",
    "contract",
    "explain_revert",
    "redact_url",
    "send",
]


class TxFailed(Exception):
    """A transaction was mined but reverted."""


class TxPending(TimeExhausted):
    """A transaction was sent, or may have been, but its receipt could not be had yet: it may still land."""


class RpcError(ConnectionError):
    """An RPC endpoint failed to answer. Names its host, never the URL (see :func:`redact_url`).

    ``refused``: it answered with an HTTP 4xx, so it didn't act on the request. Not a 408 or 429: a proxy in
    front of the node can send either after passing the request on.
    """

    refused = False


class NoRpcAvailable(Exception):
    """None of the RPC endpoints answered with the expected chain id."""


def redact_url(url: str) -> str:
    """``scheme://host[:port]`` of an RPC URL: providers put API keys in the path, query or userinfo."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "<rpc url>"
    return f"{parts.scheme}://{host}{port}" if parts.scheme and host else "<rpc url>"


class _Provider(Web3.HTTPProvider):
    """requests' errors repeat the whole URL, key and all: raise :class:`RpcError` in their place.

    A transaction is posted once: web3 would repeat it after a timeout, and a node that took the first one
    answers the next "already known", which reads as a failure.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        retry = self.exception_retry_configuration
        retry.method_allowlist = [m for m in retry.method_allowlist if m != "eth_sendRawTransaction"]

    def make_request(self, method: Any, params: Any) -> Any:
        try:
            return super().make_request(method, params)
        except RequestException as e:
            status = f" {e.response.status_code}" if e.response is not None else ""
            reason = f"{type(e).__name__}{status} on {method}"
            refused = (
                e.response is not None
                and 400 <= e.response.status_code < 500
                and e.response.status_code not in (408, 429)
            )
        # Outside the handler, so the original isn't chained as this one's context.
        error = RpcError(f"{redact_url(str(self.endpoint_uri))}: {reason}")
        error.refused = refused
        raise error


def connect(network: Network | str, urls: Sequence[str] | None = None, *, timeout: float = 10) -> Web3:
    """A ``Web3`` on the first endpoint that answers with the network's chain id.

    ``urls`` defaults to the network's public endpoints; pass your provider's URL first to
    prefer it. An endpoint on the wrong chain is skipped, never used.
    """
    net = networks.get(network) if isinstance(network, str) else network
    errors: list[str] = []
    for url in urls or net.public_rpcs:
        w3 = Web3(_Provider(url, request_kwargs={"timeout": timeout}))
        try:
            chain_id = w3.eth.chain_id
        except RpcError as e:  # unreachable, rate-limited, TLS: try the next one
            errors.append(str(e))
            continue
        except Exception as e:  # not a JSON-RPC answer
            errors.append(f"{redact_url(url)}: {type(e).__name__}")  # the message may repeat the URL's key
            continue
        if chain_id == net.chain_id:
            return w3
        errors.append(f"{redact_url(url)}: chain id {chain_id}, expected {net.chain_id}")
    raise NoRpcAvailable(f"no RPC for {net.name}: " + "; ".join(errors))


def explain_revert(c: Contract, exc: BaseException) -> str:
    """A readable reason for a revert: the contract's custom error by name, with its args.

    web3 surfaces a custom error as ``ContractCustomError`` carrying only the raw revert
    data; this matches its 4-byte selector against the contract's ABI.
    """
    data = getattr(exc, "data", None)
    if isinstance(data, dict):
        data = data.get("data")
    if isinstance(data, str) and data.startswith("0x") and len(data) >= 10:
        raw = bytes.fromhex(data[2:])
        for entry in c.abi:
            if entry.get("type") != "error":
                continue
            types = [i["type"] for i in entry.get("inputs", [])]
            if keccak256(f"{entry['name']}({','.join(types)})".encode())[:4] == raw[:4]:
                args = abi_decode(types, raw[4:]) if types else ()
                shown = ", ".join(hex0x(a) if isinstance(a, bytes) else str(a) for a in args)
                return f"{entry['name']}({shown})"
    return str(exc)


def contract(w3: Web3, name: str, address: str) -> Contract:
    """A web3 contract for ``Card``, ``Deed`` or ``Ledger`` at ``address``."""
    return w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi.load(name))


def send(w3: Web3, fn: Any, account: Any = None, *, value: int = 0, timeout: float = 120) -> Any:
    """Send a contract function call (with ``value`` wei attached) and return its receipt.

    Raises :class:`TxPending` when the receipt can't be had within ``timeout`` seconds, or when the node
    failed to say whether it took the transaction.

    ``account`` is a ``LocalAccount`` (the tx is signed locally) or an address the node
    holds unlocked (dev chains); ``None`` uses ``w3.eth.default_account``.
    """
    if account is not None and hasattr(account, "sign_transaction"):
        tx = fn.build_transaction(
            {
                "from": account.address,
                "nonce": w3.eth.get_transaction_count(account.address, "pending"),
                "value": value,
            }
        )
        signed = account.sign_transaction(tx)
        tx_hash = signed.hash
        named = f"transaction {hex0x(bytes(tx_hash))}"
        broadcast = partial(w3.eth.send_raw_transaction, signed.raw_transaction)
    else:
        # Built first, so a failure before the send (a gas estimate, say) isn't taken for an unclear one.
        sender = account or w3.eth.default_account
        tx = fn.build_transaction({"value": value} | ({"from": sender} if sender else {}))
        tx_hash = None
        named = "a transaction (its hash is unknown)"
        broadcast = partial(w3.eth.send_transaction, tx)
    try:
        sent = broadcast()
    except (Web3RPCError, ContractLogicError):  # the node answered, and refused it
        raise
    except RpcError as e:
        if e.refused:
            raise
        raise TxPending(f"{named} may have been sent: {e}") from e
    except (Web3Exception, ValueError) as e:  # an answer that isn't JSON-RPC: a proxy's page, say
        raise TxPending(f"{named} may have been sent: the node's answer was unreadable ({type(e).__name__})") from e
    if tx_hash is None:
        tx_hash = sent
    try:
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=timeout)
    except (Web3Exception, ValueError, RpcError) as e:  # a timeout, or a node that errs when asked
        raise TxPending(f"transaction {hex0x(bytes(tx_hash))} was sent but isn't confirmed: {e}") from e
    if receipt.status != 1:
        raise TxFailed(f"transaction {hex0x(bytes(tx_hash))} reverted")
    return receipt

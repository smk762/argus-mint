"""Property tests for the pure core (#127): sign-in messages, Merkle trees, vouchers and the canonical encoding.
Example tests pin the cases someone thought of; these generate the rest.

Where there is a second implementation to compare against (``eth_account``'s EIP-712 hashing, a regular
expression for a 32-byte hex string, an independent walk up the tree), the property is agreement with it.
Elsewhere it is what must hold for any input: a parse raises only its own error, what parses reads back as the
same text, a dump that loads is the tree that was dumped.

A failing example a run finds is pinned as an ``@example`` with its fix, so every later run rechecks it.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

import pytest
from eth_account import Account
from eth_account.messages import _hash_eip191_message, encode_typed_data
from eth_utils import to_checksum_address
from hypothesis import assume, example, given
from hypothesis import strategies as st

from argus_mint import merkle
from argus_mint._codec import canonical, hex0x, to_bytes32
from argus_mint.metadata import content_hash
from argus_mint.siwe import SiweError, SiweMessage, parse
from argus_mint.vouchers import Domain, MintVoucher, recover, sign, typed_data, voucher_digest

chars = st.characters(codec="utf-8")  # no lone surrogates: they can't be written as UTF-8
any_text = st.text(chars, max_size=300)
bytes32 = st.binary(min_size=32, max_size=32)
addresses = st.binary(min_size=20, max_size=20).map(lambda b: to_checksum_address("0x" + b.hex()))


def uints(bits: int) -> st.SearchStrategy[int]:
    """Any ``bits``-bit unsigned integer: small ones and the bounds (``integers`` favours those), and ones that
    use every bit (random bytes), which ``integers`` over so wide a range almost never draws."""
    return st.integers(0, 2**bits - 1) | st.binary(min_size=bits // 8, max_size=bits // 8).map(
        lambda b: int.from_bytes(b, "big")
    )


# ── sign-in messages (siwe.py) ──────────────────────────────────────────────

one_line = st.text(st.characters(codec="utf-8", exclude_characters="\n\r"), max_size=40)
uris = st.from_regex(r"[A-Za-z][A-Za-z0-9+.\-]{0,8}:\S{1,30}", fullmatch=True, alphabet=chars)
offsets = st.one_of(
    st.just("Z"),
    st.builds(
        lambda sign, h, m: f"{sign}{h:02d}:{m:02d}", st.sampled_from("+-"), st.integers(0, 23), st.integers(0, 59)
    ),
)
times = st.builds(
    lambda dt, digits, offset: (
        f"{dt.year:04d}-{dt:%m-%dT%H:%M:%S}" + (f".{dt.microsecond:06d}"[: digits + 1] if digits else "") + offset
    ),
    st.datetimes(),
    st.integers(0, 6),
    offsets,
)
messages = st.builds(
    SiweMessage,
    domain=st.from_regex(r"[A-Za-z0-9.\-]{1,30}(:[0-9]{1,5})?", fullmatch=True),
    scheme=st.none() | st.from_regex(r"[A-Za-z][A-Za-z0-9+.\-]{0,8}", fullmatch=True),
    address=addresses,
    uri=uris,
    chain_id=uints(256).map(lambda n: n + 1),
    nonce=st.from_regex(r"[A-Za-z0-9]{8,40}", fullmatch=True),
    issued_at=times,
    statement=st.none() | one_line,
    expiration_time=st.none() | times,
    not_before=st.none() | times,
    request_id=st.none() | one_line,
    resources=st.lists(uris, max_size=3).map(tuple),
)

# Lines a sign-in message is made of, in any order and number: closer to the parser's branches than plain text.
_LINES = st.one_of(
    st.sampled_from(
        [
            "",
            "example.com wants you to sign in with your Ethereum account:",
            "https://example.com:8443 wants you to sign in with your Ethereum account:",
            "0x8ba1f109551bD432803012645Ac136ddd64DBA72",
            "URI: https://example.com/login",
            "Version: 1",
            "Version: 2",
            "Chain ID: 1",
            "Chain ID: 0",
            "Chain ID: 1_0",
            "Chain ID: " + "9" * 5000,
            "Nonce: abcdefgh12345678",
            "Issued At: 2026-01-01T00:00:00Z",
            "Issued At: 2026-02-30T00:00:00Z",
            "Expiration Time: 2026-01-01T00:10:00+10:00",
            "Not Before: 2026-01-01T00:00:00.5Z",
            "Request ID: ",
            "Request ID: abc",
            "Resources:",
            "- https://example.com/a",
            "- not a uri",
            "A statement.",
        ]
    ),
    one_line,
)
line_soup = st.lists(_LINES, max_size=14).map("\n".join)


@st.composite
def one_char_changes(draw: st.DrawFn) -> tuple[SiweMessage, str]:
    """A valid message and its text with one character deleted, inserted or replaced."""
    msg = draw(messages)
    text = msg.text()
    i = draw(st.integers(0, len(text)))
    op = draw(st.sampled_from(["delete", "insert", "replace"]))
    char = draw(st.sampled_from(["\n", "\r", " ", ":", "-", "0", "x", "Z"]) | chars)
    if op == "insert":
        changed = text[:i] + char + text[i:]
    else:
        i = min(i, len(text) - 1)
        changed = text[:i] + (char if op == "replace" else "") + text[i + 1 :]
    assume(changed != text)
    return msg, changed


@given(st.one_of(any_text, line_soup, one_char_changes().map(lambda p: p[1])))
def test_parse_raises_only_siwe_error(text: str) -> None:
    try:
        msg = parse(text)
    except SiweError:
        return
    assert msg.text() == text  # what parses is exactly the text that was given


_EMPTY_STATEMENT = SiweMessage(
    domain="example.com",
    address="0x8ba1f109551bD432803012645Ac136ddd64DBA72",
    uri="https://example.com/login",
    chain_id=1,
    nonce="abcdefgh12345678",
    issued_at="2026-01-01T00:00:00Z",
    statement="",
)


@given(messages)
@example(_EMPTY_STATEMENT)  # found by this test: an empty statement is a line of its own, not a missing one
@example(_EMPTY_STATEMENT.model_copy(update={"statement": None}))
def test_a_valid_message_reads_back_from_its_text(msg: SiweMessage) -> None:
    assert parse(msg.text()) == msg


@given(one_char_changes())
def test_one_changed_character_is_refused_or_is_what_parses(pair: tuple[SiweMessage, str]) -> None:
    msg, changed = pair
    try:
        got = parse(changed)
    except SiweError:
        return
    assert got.text() == changed
    assert got != msg  # a different text is never read as the message that was signed


# ── Merkle trees (merkle.py) ────────────────────────────────────────────────

value_lists = st.lists(bytes32, min_size=1, max_size=33)


def _walk_up(tree: merkle.Tree, index: int) -> bytes:
    """The root as the leaf's proof gives it, hashed here rather than by ``process_proof``."""
    node = merkle.keccak256(merkle.keccak256(tree.values[index]))
    for sibling in tree.proof(index):
        node = merkle.keccak256(min(node, sibling) + max(node, sibling))
    return node


@given(value_lists, bytes32)
def test_every_value_verifies_with_its_proof_and_no_other_value_does(values: list[bytes], other: bytes) -> None:
    tree = merkle.build(values)
    assert len(tree) == len(values) and tree.values == tuple(values)
    for i, value in enumerate(values):
        proof = tree.proof(i)
        assert merkle.verify(tree.root, value, proof)
        assert _walk_up(tree, i) == tree.root
        assert len(proof) <= max(1, math.ceil(math.log2(len(values)))) if len(values) > 1 else proof == []
        for j, wrong in enumerate([*values, other]):  # another leaf's value, or one that isn't in the tree
            if wrong != value:
                assert not merkle.verify(tree.root, wrong, proof), (i, j)
    if other not in values:
        assert not any(merkle.verify(tree.root, other, p) for p in ([], [other], [tree.root]))


@given(value_lists, st.randoms(use_true_random=False))
def test_the_root_does_not_depend_on_the_order_of_the_values(values: list[bytes], rnd: Any) -> None:
    shuffled = list(values)
    rnd.shuffle(shuffled)
    assert merkle.build(shuffled).root == merkle.build(values).root
    assert merkle.build([hex0x(v) for v in values]) == merkle.build(values)  # 0x hex or raw bytes


def test_a_tree_needs_a_value() -> None:
    with pytest.raises(ValueError):
        merkle.build([])


@given(value_lists)
def test_a_dump_loads_as_the_tree_that_was_dumped(values: list[bytes]) -> None:
    tree = merkle.build(values)
    dump = tree.dump()
    assert merkle.load(dump) == tree
    assert merkle.load(json.loads(json.dumps(dump))) == tree  # as it comes back from a file


@given(value_lists, st.data())
def test_a_dump_with_one_changed_byte_is_refused(values: list[bytes], data: st.DataObject) -> None:
    dump = merkle.build(values).dump()
    in_tree = data.draw(st.booleans(), label="change a node (else a value)")
    index = data.draw(st.integers(0, len(dump["tree"] if in_tree else dump["values"]) - 1), label="index")
    byte, bit = data.draw(st.integers(0, 31), label="byte"), data.draw(st.integers(0, 7), label="bit")
    old = dump["tree"][index] if in_tree else dump["values"][index]["value"][0]
    raw = bytearray(bytes.fromhex(old[2:]))
    raw[byte] ^= 1 << bit
    if in_tree:
        dump["tree"][index] = hex0x(bytes(raw))
    else:
        dump["values"][index]["value"][0] = hex0x(bytes(raw))
    with pytest.raises(ValueError):
        merkle.load(dump)


# ── vouchers (vouchers.py) ──────────────────────────────────────────────────

SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
keys = st.integers(1, SECP256K1_N - 1).map(lambda k: Account.from_key(k.to_bytes(32, "big")))
vouchers = st.builds(
    MintVoucher,
    to=addresses,
    asset_id=bytes32,
    content_hash=bytes32,
    price=uints(256),
    deadline=uints(64),
)
domains = st.builds(
    Domain,
    chain_id=uints(256).filter(bool),
    verifying_contract=addresses,
    name=st.just("argus-mint Card") | st.text(chars, max_size=20),
    version=st.just("1") | st.text(chars, max_size=5),
)


@given(vouchers, domains, keys)
def test_a_signed_voucher_recovers_to_its_signer(v: MintVoucher, d: Domain, key: Any) -> None:
    sig = sign(v, d, key)
    assert len(sig) == 65 and sig[64] in (27, 28)
    assert int.from_bytes(sig[32:64], "big") <= SECP256K1_N // 2  # low-s, as OpenZeppelin's ECDSA requires
    assert recover(v, d, sig) == key.address
    assert sig == bytes(Account.sign_typed_data(key.key, full_message=typed_data(v, d)).signature)  # as a wallet signs


@given(vouchers, domains)
def test_the_digest_is_the_hash_eth_account_computes_from_the_typed_data(v: MintVoucher, d: Domain) -> None:
    assert voucher_digest(v, d) == bytes(_hash_eip191_message(encode_typed_data(full_message=typed_data(v, d))))


@given(vouchers, domains, vouchers, domains, keys)
def test_a_signature_is_for_one_voucher_and_one_domain(
    v: MintVoucher, d: Domain, v2: MintVoucher, d2: Domain, key: Any
) -> None:
    assume((v, d) != (v2, d2))
    for other_v, other_d in ((v2, d), (v, d2), (v2, d2)):
        if (other_v, other_d) != (v, d):
            assert voucher_digest(other_v, other_d) != voucher_digest(v, d)
            assert recover(other_v, other_d, sign(v, d, key)) != key.address


@given(vouchers, domains, st.data())
def test_changing_one_field_changes_the_digest(v: MintVoucher, d: Domain, data: st.DataObject) -> None:
    field = data.draw(st.sampled_from(sorted(MintVoucher.model_fields)), label="field")
    other = data.draw(vouchers, label="other")
    changed = v.model_copy(update={field: getattr(other, field)})
    assume(changed != v)
    assert voucher_digest(changed, d) != voucher_digest(v, d)


# ── canonical encoding (_codec.py, metadata.content_hash) ───────────────────

finite = st.floats(allow_nan=False, allow_infinity=False)
scalars = st.none() | st.booleans() | st.integers() | finite | st.text(chars, max_size=20)
keys_ = st.text(chars, max_size=8)
json_docs = st.recursive(
    scalars, lambda inner: st.lists(inner, max_size=4) | st.dictionaries(keys_, inner, max_size=4), max_leaves=25
)
non_finite = st.sampled_from([math.nan, math.inf, -math.inf])


@given(json_docs)
def test_canonical_bytes_read_back_to_the_same_bytes(doc: Any) -> None:
    out = canonical(doc)
    assert canonical(json.loads(out)) == out
    assert b"\n" not in out and out.decode("utf-8")  # one line of UTF-8


@given(st.dictionaries(keys_, json_docs, max_size=6), st.randoms(use_true_random=False))
def test_canonical_does_not_depend_on_key_order(doc: dict[str, Any], rnd: Any) -> None:
    items = list(doc.items())
    rnd.shuffle(items)
    assert canonical(dict(items)) == canonical(doc)


def _with_leaf(doc: Any, leaf: Any, path: list[int]) -> Any:
    """``doc`` with ``leaf`` put somewhere inside it: ``path`` picks the way down."""
    if not path or not isinstance(doc, list | dict) or not doc:
        return [doc, leaf] if path else leaf
    if isinstance(doc, list):
        i = path[0] % len(doc)
        return [*doc[:i], _with_leaf(doc[i], leaf, path[1:]), *doc[i + 1 :]]
    key = sorted(doc)[path[0] % len(doc)]
    return doc | {key: _with_leaf(doc[key], leaf, path[1:])}


@given(json_docs, non_finite, st.lists(st.integers(0, 10), max_size=5))
def test_canonical_refuses_nan_and_infinity_wherever_they_are(doc: Any, bad: float, path: list[int]) -> None:
    with pytest.raises(ValueError):
        canonical(_with_leaf(doc, bad, path))


def _strictly_equal(a: Any, b: Any) -> bool:
    """Equal as JSON documents: ``1``, ``1.0`` and ``True`` are three different values, as are ``0.0`` and ``-0.0``."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strictly_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_strictly_equal, a, b))
    if isinstance(a, float):
        return a == b and math.copysign(1, a) == math.copysign(1, b)
    return a == b


@given(json_docs, json_docs)
def test_two_documents_have_the_same_canonical_bytes_only_when_they_are_the_same(a: Any, b: Any) -> None:
    assert (canonical(a) == canonical(b)) == _strictly_equal(a, b)


metadata_docs = st.builds(
    lambda image, provenance, rest: rest | {"image": image, "provenance": provenance},
    json_docs,
    json_docs,
    st.dictionaries(keys_.filter(lambda k: k not in ("image", "provenance")), json_docs, max_size=5),
)


@given(metadata_docs, st.dictionaries(keys_.filter(lambda k: k not in ("image", "provenance")), json_docs, max_size=5))
def test_content_hash_ignores_everything_but_image_and_provenance(doc: dict[str, Any], rest: dict[str, Any]) -> None:
    core = {"image": doc["image"], "provenance": doc["provenance"]}
    assert content_hash(doc) == content_hash(core) == content_hash(core | rest)


@given(metadata_docs, st.sampled_from(["image", "provenance"]), json_docs, st.lists(st.integers(0, 10), max_size=5))
def test_content_hash_changes_with_any_change_to_image_or_provenance(
    doc: dict[str, Any], part: str, leaf: Any, path: list[int]
) -> None:
    for changed in (leaf, _with_leaf(doc[part], leaf, path)):  # the whole part replaced, or one value inside it
        assume(not _strictly_equal(changed, doc[part]))
        assert content_hash(doc | {part: changed}) != content_hash(doc)


@given(metadata_docs, st.sampled_from(["image", "provenance"]))
def test_content_hash_needs_both_parts(doc: dict[str, Any], part: str) -> None:
    del doc[part]
    with pytest.raises(ValueError):
        content_hash(doc)


_BYTES32_HEX = re.compile(r"0x[0-9a-fA-F]{64}", re.ASCII)
hexish = st.text(st.sampled_from("0123456789abcdefABCDEFxX _-g\n\t０١"), max_size=70)
bytes32_inputs = st.one_of(
    st.binary(max_size=40),
    st.binary(max_size=40).map(bytearray),
    st.binary(max_size=40).map(memoryview),
    bytes32.map(hex0x),
    bytes32.map(lambda b: "0x" + b.hex().upper()),
    hexish,
    hexish.map(lambda s: "0x" + s),
    hexish.map(lambda s: ("0x" + s).ljust(66, "0")[:66]),
    any_text,
    scalars,
    st.lists(st.integers(0, 255), max_size=33),
)


@given(bytes32_inputs)
@example("0x" + " " * 64)  # bytes.fromhex skips spaces: 66 characters that aren't 32 bytes
@example("0x" + "ab " * 21 + "a")
def test_to_bytes32_raises_only_value_error_and_accepts_exactly_32_bytes(value: Any) -> None:
    if isinstance(value, bytes | bytearray):
        valid = len(value) == 32
    else:
        valid = isinstance(value, str) and _BYTES32_HEX.fullmatch(value) is not None
    if not valid:
        with pytest.raises(ValueError):
            to_bytes32(value)
        return
    out = to_bytes32(value)
    assert isinstance(out, bytes) and len(out) == 32
    assert out == (bytes(value) if not isinstance(value, str) else bytes.fromhex(value[2:]))
    assert to_bytes32(hex0x(out)) == out

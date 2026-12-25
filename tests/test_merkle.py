from __future__ import annotations

import hashlib

import pytest

from argus_mint import merkle


def b(h: str) -> bytes:
    return bytes.fromhex(h.removeprefix("0x"))


def test_fixture_sizes(merkle_fixtures):
    assert [c["n"] for c in merkle_fixtures["cases"]] == [1, 2, 3, 7, 1000]


def test_roots_and_proofs_match_openzeppelin(merkle_fixtures):
    for case in merkle_fixtures["cases"]:
        tree = merkle.build(case["values"])
        assert tree.root == b(case["root"]), f"n={case['n']}"
        for index, expected in case["proofs"].items():
            proof = tree.proof(int(index))
            assert proof == [b(p) for p in expected], f"n={case['n']} index={index}"
            assert merkle.verify(tree.root, case["values"][int(index)], proof)


def test_dump_matches_openzeppelin(merkle_fixtures):
    for case in merkle_fixtures["cases"]:
        if "dump" in case:
            assert merkle.build(case["values"]).dump() == case["dump"], f"n={case['n']}"


def test_load_round_trips_and_checks(merkle_fixtures):
    case = next(c for c in merkle_fixtures["cases"] if c["n"] == 7)
    tree = merkle.load(case["dump"])
    assert tree.root == b(case["root"])
    assert tree.proof(3) == [b(p) for p in case["proofs"]["3"]]
    nodes, entries = case["dump"]["tree"], case["dump"]["values"]
    other = {**entries[0], "value": ["0x" + "ee" * 32]}
    twice = {**entries[0], "treeIndex": entries[1]["treeIndex"]}
    for change, message in (
        ({"tree": [nodes[1], *nodes[1:]]}, "inner node 0"),
        ({"tree": nodes[1:]}, "tree size"),
        ({"values": [twice, *entries[1:]]}, "exactly once"),
        ({"values": [other, *entries[1:]]}, "doesn't match its value"),
    ):
        with pytest.raises(ValueError, match=message):
            merkle.load({**case["dump"], **change})
    for not_a_dump in ([], None, {}):
        with pytest.raises(ValueError, match="standard-v1"):
            merkle.load(not_a_dump)


def test_verify_rejects_wrong_value_and_proof():
    values = [hashlib.sha256(str(i).encode()).digest() for i in range(5)]
    tree = merkle.build(values)
    proof = tree.proof(2)
    assert merkle.verify(tree.root, values[2], proof)
    assert not merkle.verify(tree.root, values[3], proof)
    assert not merkle.verify(tree.root, values[2], proof[:-1])
    assert not merkle.verify(b"\x00" * 32, values[2], proof)


def test_errors():
    with pytest.raises(ValueError):
        merkle.build([])
    with pytest.raises(ValueError):
        merkle.build([b"short"])
    with pytest.raises(IndexError):
        merkle.build([b"\x00" * 32]).proof(1)


def test_accepts_hex_and_bytes_alike():
    vals = [hashlib.sha256(bytes([i])).digest() for i in range(4)]
    assert merkle.build(vals).root == merkle.build(["0x" + v.hex() for v in vals]).root

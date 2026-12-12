"""Model-based test of the indexer (#127): hypothesis mines blocks, reorganises the chain and runs
:func:`argus_mint.indexer.follow` passes in any order against a fake RPC, which can also change the chain
*between the RPC calls of one pass*. No node and no network: the chain is a list in memory.

The fake chain is built like a real one: a block's hash covers its parent's, so one hash names a whole history,
and a block that was replaced never comes back. After every pass the model checks:

- a pass that returns delivered exactly the transfers of the blocks it moved the cursor over, in chain order, on
  the chain its new cursor names, and that chain continues the one the old cursor named
- so, over all passes, what was delivered is every transfer of that chain from the first block, once and in order
- a pass that raises (``ReorgTooDeep``, or the RPC's own error for a block that is gone) delivered nothing, and
  ``ReorgTooDeep`` is raised only when a block the pass relied on really changed
- with nothing changing during a pass, its outcome is exactly the one the chain dictates (it reads up to the
  confirmed head or ``max_blocks``, whichever is nearer)
- while every reorg stays within ``confirmations`` and never shortens the chain, no pass raises at all
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from eth_utils import to_checksum_address
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from argus_mint._codec import keccak256
from argus_mint.indexer import TRANSFER_TOPIC, ZERO_ADDRESS, Cursor, ReorgTooDeep, Transfer, follow

CARD = "0x" + "ca" * 20
PEOPLE = (ZERO_ADDRESS, *(f"0x{n:040x}" for n in (0xA11CE, 0xB0B, 0xCA401)))
GENESIS_PARENT = bytes(32)

# One transfer as the model writes it: (from, to, token id). A block is a list of them.
transfers = st.tuples(st.sampled_from(PEOPLE), st.sampled_from(PEOPLE), st.integers(0, 2**256 - 1))
blocks = st.lists(transfers, max_size=3)
# Something that happens to the chain: new blocks on top, or its last ``depth`` blocks replaced by others.
events = st.one_of(
    st.tuples(st.just("mine"), st.just(0), st.lists(blocks, min_size=1, max_size=3)),
    st.tuples(st.just("reorg"), st.integers(1, 8), st.lists(blocks, max_size=5)),
)
# What happens before each RPC call of one pass (most often nothing).
scripts = st.lists(st.lists(events, max_size=1), max_size=6)


class BlockNotFound(LookupError):
    """The fake RPC's answer for a block number above its head, as web3 raises ``BlockNotFound``."""


@dataclass(frozen=True)
class Block:
    number: int
    hash: bytes
    parent: bytes
    moves: tuple[tuple[str, str, int], ...]

    def transfers(self) -> list[Transfer]:
        return [
            Transfer(
                block_number=self.number,
                block_hash=self.hash,
                tx_hash=keccak256(self.hash + bytes([i])),
                log_index=3 * i + 1,
                from_address=to_checksum_address(frm),
                to_address=to_checksum_address(to),
                token_id=token,
            )
            for i, (frm, to, token) in enumerate(self.moves)
        ]

    def logs(self) -> list[dict[str, Any]]:
        return [
            {
                "blockNumber": self.number,
                "blockHash": self.hash,
                "transactionHash": keccak256(self.hash + bytes([i])),
                "logIndex": 3 * i + 1,
                "topics": [
                    TRANSFER_TOPIC,
                    bytes(12) + bytes.fromhex(frm[2:]),
                    bytes(12) + bytes.fromhex(to[2:]),
                    token.to_bytes(32, "big"),
                ],
            }
            for i, (frm, to, token) in enumerate(self.moves)
        ]


class FakeChain:
    """A chain in memory that is also the :class:`argus_mint.indexer.Rpc` reading it.

    ``script`` holds what happens to the chain before each of the next RPC calls. ``max_depth`` bounds a reorg
    (None: any depth, and the new branch may be shorter); with a bound, a reorg also never shortens the chain.
    """

    def __init__(self, max_depth: int | None):
        self.max_depth = max_depth
        self.blocks: list[Block] = []
        self.seen: dict[bytes, Block] = {}  # every block there ever was, by hash
        self.salt = 0
        self.script: list[list[tuple[str, int, list[list[tuple[str, str, int]]]]]] = []
        self.lowest_changed: int | None = None  # the lowest block number a reorg replaced since it was reset
        self.events = 0  # how many times the chain changed

    def _append(self, moves: list[tuple[str, str, int]]) -> None:
        parent = self.blocks[-1].hash if self.blocks else GENESIS_PARENT
        self.salt += 1  # a new block is never an old one again, even with the same parent and transfers
        block = Block(len(self.blocks), keccak256(parent + self.salt.to_bytes(8, "big")), parent, tuple(moves))
        self.blocks.append(block)
        self.seen[block.hash] = block

    def apply(self, event: tuple[str, int, list[list[tuple[str, str, int]]]]) -> None:
        kind, depth, new = event
        self.events += 1
        if kind == "reorg":
            depth = min(depth, len(self.blocks) - 1, *([] if self.max_depth is None else [self.max_depth]))
            if depth < 1:
                return
            if self.max_depth is not None:
                new = [*new, *([[]] * (depth - len(new)))]  # an ordinary reorg: the new branch is no shorter
            first = len(self.blocks) - depth
            self.lowest_changed = first if self.lowest_changed is None else min(first, self.lowest_changed)
            del self.blocks[first:]
        for moves in new:
            self._append(moves)

    def _tick(self) -> None:
        if self.script:
            for event in self.script.pop(0):
                self.apply(event)

    # ── Rpc ──

    def block_number(self) -> int:
        self._tick()
        return len(self.blocks) - 1

    def block_hash(self, number: int) -> bytes:
        self._tick()
        if not 0 <= number < len(self.blocks):
            raise BlockNotFound(number)
        return self.blocks[number].hash

    def get_logs(self, *, address: str, topic0: bytes, from_block: int, to_block: int) -> list[dict[str, Any]]:
        self._tick()
        assert address == CARD and topic0 == TRANSFER_TOPIC and from_block <= to_block
        found = [lg for b in self.blocks[from_block : to_block + 1] for lg in b.logs()]
        return found[::-1]  # in no useful order: the follower sorts

    # ── the model's view ──

    def history(self, tip: bytes | None, first: int) -> list[Block]:
        """The blocks from number ``first`` up to the one with hash ``tip``, on the chain that hash names."""
        out: list[Block] = []
        block = self.seen.get(tip) if tip is not None else None
        while block is not None and block.number >= first:
            out.append(block)
            block = self.seen.get(block.parent)
        return out[::-1]


class Follower(RuleBasedStateMachine):
    """Any reorg, at any moment: a pass delivers one chain's transfers or nothing."""

    ordinary_reorgs_only = False

    def __init__(self) -> None:
        super().__init__()
        self.confirmations = 0
        self.start = 0
        self.cursor = Cursor(0)
        self.delivered: list[Transfer] = []
        self.chain = FakeChain(None)

    @initialize(
        confirmations=st.integers(0, 4), start=st.integers(0, 3), first=st.lists(blocks, min_size=1, max_size=6)
    )
    def begin(self, confirmations: int, start: int, first: list[list[tuple[str, str, int]]]) -> None:
        self.confirmations, self.start, self.cursor = confirmations, start, Cursor(start)
        self.chain = FakeChain(confirmations if self.ordinary_reorgs_only else None)
        self.chain.apply(("mine", 0, first))

    @rule(event=events)
    def chain_moves(self, event: tuple[str, int, list[list[tuple[str, str, int]]]]) -> None:
        self.chain.apply(event)

    @rule(max_blocks=st.integers(1, 6) | st.just(2_000), script=scripts)
    def one_pass(self, max_blocks: int, script: list[list[Any]]) -> None:
        chain, cursor = self.chain, self.cursor
        before, events = list(chain.blocks), chain.events
        chain.script, chain.lowest_changed = [list(step) for step in script], None
        got: list[Transfer] = []
        raised: Exception | None = None
        try:
            new = follow(chain, CARD, cursor, self.confirmations, got.append, max_blocks=max_blocks)
        except (ReorgTooDeep, BlockNotFound) as e:
            raised, new = e, cursor
        finally:
            quiet = chain.events == events
            chain.script = []

        last = cursor.next_block - 1
        was_stale = (
            cursor.last_hash is not None
            and last >= 0
            and (last >= len(before) or before[last].hash != cursor.last_hash)
        )
        if raised is not None:
            assert got == [], "a pass that raises delivers nothing"
            assert not self.ordinary_reorgs_only, f"an ordinary reorg made a pass raise: {raised!r}"
            touched = chain.lowest_changed is not None and chain.lowest_changed <= last + max_blocks
            assert was_stale or touched, f"raised with no block it relied on changed: {raised!r}"
        elif new == cursor:
            assert got == []
        else:
            assert cursor.next_block < new.next_block <= cursor.next_block + max_blocks
            read = chain.history(new.last_hash, cursor.next_block)
            assert [b.number for b in read] == list(range(cursor.next_block, new.next_block)), "the cursor's hash"
            if cursor.last_hash is not None and last >= 0:
                assert read[0].parent == cursor.last_hash, "the new cursor is on another chain than the old one"
            assert got == [t for b in read for t in b.transfers()]
        if quiet:  # nothing happened during the pass: the chain as it was dictates the outcome
            safe = len(before) - 1 - self.confirmations
            if was_stale:
                assert isinstance(raised, ReorgTooDeep if last < len(before) else BlockNotFound)
            elif safe < cursor.next_block:
                assert raised is None and new == cursor
            else:
                to_block = min(safe, cursor.next_block + max_blocks - 1)
                assert raised is None and new == Cursor(to_block + 1, before[to_block].hash)
        self.delivered += got
        self.cursor = new

    @invariant()
    def delivered_is_one_chain_from_the_start(self) -> None:
        """Everything delivered so far is every transfer of the cursor's chain, once and in order."""
        read = self.chain.history(self.cursor.last_hash, self.start)
        if self.cursor.last_hash is None:
            assert self.cursor == Cursor(self.start) and self.delivered == []
            return
        assert [b.number for b in read] == list(range(self.start, self.cursor.next_block))
        assert self.delivered == [t for b in read for t in b.transfers()]

    @invariant()
    @precondition(lambda self: self.ordinary_reorgs_only)
    def the_cursor_stays_on_the_chain(self) -> None:
        """Ordinary reorgs never reach a block that was read: what was delivered is still what the chain holds."""
        if self.cursor.last_hash is not None:
            assert self.chain.blocks[self.cursor.next_block - 1].hash == self.cursor.last_hash


class OrdinaryReorgs(Follower):
    """Reorgs no deeper than ``confirmations`` that never shorten the chain: no pass ever raises."""

    ordinary_reorgs_only = True


MINT = (ZERO_ADDRESS, PEOPLE[1], 7)


@pytest.mark.parametrize("call", range(5))
def test_the_cursors_block_replaced_at_any_moment_of_a_pass_is_caught(call: int) -> None:
    """Found by the model: the cursor's block replaced after a pass had checked it and before the pass read the
    head. The pass went on from the new branch, and what it had delivered from the replaced block stayed."""
    chain = FakeChain(None)
    chain.apply(("mine", 0, [[], [MINT]]))
    seen: list[Transfer] = []
    cursor = follow(chain, CARD, Cursor(0), 0, seen.append)
    assert cursor.next_block == 2 and [t.token_id for t in seen] == [7]
    chain.apply(("mine", 0, [[]]))  # block 2: something for the next pass to read
    chain.script = [*([[]] * call), [("reorg", 2, [[], [MINT], []])]]  # before the pass's RPC call number ``call``
    with pytest.raises(ReorgTooDeep):
        follow(chain, CARD, cursor, 0, seen.append)
    assert chain.script == [] and len(seen) == 1  # the reorg did land during the pass, and nothing was delivered


Follower.TestCase.settings = OrdinaryReorgs.TestCase.settings = settings(stateful_step_count=30, deadline=None)
TestFollower = Follower.TestCase
TestOrdinaryReorgs = OrdinaryReorgs.TestCase

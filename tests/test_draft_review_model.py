"""Model-based test of a card draft's review and publish check (#127, hard rule 9): hypothesis runs reviews,
owner edits, saves and loads in any order against a small model of what each should do, and checks after every
step that the draft, its files and the publish check agree with the model.

Example tests cover the known paths one by one; this checks that no order of them breaks the rules:

- ``check_publishable`` passes exactly when the moderator and the owner have each approved the current image and
  neither rejected it, and only for the bytes that were reviewed
- an edit redraws the card, and the new image is pending: it needs both approvals again
- a rejected image takes no more reviews, and each role reviews an image once
- reviews and edits are only ever added to: a refused step changes nothing
- a draft read back from its store is the draft that was saved, with its images

Some edits here put back text the draft had before, or change only what doesn't show, so they draw the same pixels:
those need both approvals again too.
"""

from __future__ import annotations

import copy
import io
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from argus_cortex.hashing import sha256_hex
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
from PIL import Image

from argus_mint.cards import (
    BioRecord,
    CardDraft,
    DraftError,
    DraftNotFound,
    DraftStore,
    NotApproved,
    check_publishable,
    review,
)
from argus_mint.frames import FrameError, LoadedFrame, compose, load_frame
from argus_mint.metadata import BioRef, CardStyle, SlotStyle, Tint
from argus_mint.templates import Template, fill
from argus_mint.workflow import card_texts, edit_text, stamp_edit

# The model's own copy of the rule, not the code's constant: both of these approve an image before it is published.
ROLES = ("moderator", "owner")
OWNER = "0x8ba1f109551bD432803012645Ac136ddd64DBA72"
DRAFT_ID = "draft-0001"
WINDOW = {"x": 10, "y": 10, "width": 100, "height": 80}
SLOTS = {
    "name": {"x": 5, "y": 95, "width": 110, "height": 20, "size": 16, "min_size": 6},
    "bio": {"x": 5, "y": 118, "width": 110, "height": 24, "size": 10, "min_size": 6, "wrap": True},
    "class": {"x": 5, "y": 144, "width": 110, "height": 14, "size": 10, "min_size": 6},
}
STYLES = (
    None,
    CardStyle(tint=Tint(colour="#aa2020")),
    CardStyle(slots={"name": SlotStyle(colour="#ffffff", effect="outline")}),
    CardStyle(tint=Tint(colour="#2030c0", strength=1.0), slots={"class": SlotStyle(colour="#00ff00")}),
)
TEMPLATE = {
    "id": "test-portrait",
    "version": 1,
    "status": "approved",
    "approved_by": "reviewer",
    "approved_at": "2026-11-08",
    "model": "juggernaut-xl",
    "width": 1024,
    "height": 1024,
    "prompt": "portrait of a {role}",
    "variables": {"role": ["infantry", "ranger"]},
}

words = st.text(st.sampled_from("abcdefgh"), min_size=1, max_size=6)
people = st.text(st.characters(codec="utf-8"), min_size=1, max_size=20)
notes = st.text(st.characters(codec="utf-8"), max_size=40)


def _png(size: tuple[int, int], colour: tuple[int, int, int, int], hole: dict[str, int] | None = None) -> bytes:
    im = Image.new("RGBA", size, colour)
    if hole:
        im.paste((0, 0, 0, 0), (hole["x"], hole["y"], hole["x"] + hole["width"], hole["y"] + hole["height"]))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


ART = _png((32, 32), (0, 0, 255, 255))


@cache
def _frame() -> LoadedFrame:
    """A small approved frame that draws every text an owner can edit: the name, the bio and one display slot."""
    with tempfile.TemporaryDirectory(prefix="draft-model-frame-") as tmp:
        (Path(tmp) / "f.png").write_bytes(_png((120, 160), (200, 180, 140, 255), WINDOW))
        doc = {"id": "model-frame", "version": 1, "status": "approved", "overlay": "f.png", "window": WINDOW}
        doc |= {"approved_by": "reviewer", "approved_at": "2026-11-09", "texts": SLOTS}
        (Path(tmp) / "f.yaml").write_text(yaml.safe_dump(doc))
        return load_frame(Path(tmp) / "f.yaml")


@dataclass
class Model:
    """What the draft should be, kept without the code under test."""

    name: str
    bio: str
    texts: dict[str, str]
    style: CardStyle | None
    image: bytes
    decisions: dict[str, dict[str, bool]] = field(default_factory=dict)  # image sha256 -> role -> approved?
    reviews: int = 0
    edits: int = 0

    def current(self) -> dict[str, bool]:
        return self.decisions.get(sha256_hex(self.image), {})

    def rejected(self) -> bool:
        return False in self.current().values()

    def approved(self) -> bool:
        return all(self.current().get(role) is True for role in ROLES)


class DraftReview(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.store = DraftStore(Path(tempfile.mkdtemp(prefix="draft-model-")))
        self.frame = _frame()
        self.fresh = 0  # names are numbered, so an edit never writes one the draft had before
        self.saved: tuple[CardDraft, Model] | None = None

    def teardown(self) -> None:
        shutil.rmtree(self.store.root, ignore_errors=True)

    @initialize(bio=st.lists(words, min_size=1, max_size=4).map(" ".join), display=st.none() | words)
    def new_draft(self, bio: str, display: str | None) -> None:
        texts = {"class": display} if display else {}
        image = compose(self.frame, ART, card_texts(self.frame, "Card 0", bio, texts), None)
        self.draft = CardDraft(
            request=fill(Template.model_validate(TEMPLATE), {"role": "ranger"}, seed=7),
            attempts=({"seed": 7, "outcome": "supplied", "ref": ""},),
            renderer="supplied",
            asset_id=b"\x01" * 32,
            to=OWNER,
            name="Card 0",
            description=bio,
            consumer="model",
            frame=self.frame.ref(),
            bio=BioRecord(ref=BioRef(id="bio", version=1, hash=b"\x02" * 32, model="writer"), text=bio, attempts=()),
            texts=texts,
            art_sha256=sha256_hex(ART),
            image_sha256=sha256_hex(image),
            created_at=datetime.now(UTC),
        )
        self.model = Model(name="Card 0", bio=bio, texts=texts, style=None, image=image)

    # ── reviews ──

    @rule(role=st.sampled_from(ROLES), approve=st.booleans(), by=people, note=notes)
    def review(self, role: str, approve: bool, by: str, note: str) -> None:
        m = self.model
        if m.rejected() or role in m.current():
            with pytest.raises(DraftError):
                review(self.draft, role=role, approve=approve, by=by, note=note)  # type: ignore[arg-type]
            return
        before = self.draft
        self.draft = review(before, role=role, approve=approve, by=by, note=note)  # type: ignore[arg-type]
        m.decisions.setdefault(sha256_hex(m.image), {})[role] = approve
        m.reviews += 1
        assert self.draft.reviews[:-1] == before.reviews
        last = self.draft.reviews[-1]
        assert (last.role, last.decision, last.by, last.note) == (role, "approved" if approve else "rejected", by, note)
        assert last.image_sha256 == sha256_hex(m.image)
        assert self.draft == before.model_copy(update={"reviews": self.draft.reviews})  # nothing else moved

    # ── edits ──

    @rule(
        bio=st.none() | st.lists(words, min_size=1, max_size=4),
        display=st.none() | words | st.just(""),
        rename=st.booleans(),
        style=st.none() | st.sampled_from(STYLES[1:]) | st.just(CardStyle()),
        by=people,
    )
    def edit(self, bio: list[str] | None, display: str | None, rename: bool, style: CardStyle | None, by: str) -> None:
        m, before = self.model, self.draft
        self.fresh += rename
        name = f"Card {self.fresh}" if rename else m.name
        new_bio = " ".join(bio) if bio is not None else m.bio
        new_texts = dict(m.texts)
        if display:
            new_texts["class"] = display
        elif display == "":
            new_texts.pop("class", None)
        new_style = m.style if style is None else (None if style == CardStyle() else style)
        want = ["name"] if name != m.name else []
        want += ["bio"] if new_bio != m.bio else []
        want += ["texts.class"] if new_texts != m.texts else []
        want += ["style"] if new_style != m.style else []
        if not want:  # refused: edit_that_changes_nothing
            return

        self.draft, image = edit_text(
            before,
            ART,
            self.frame,
            role="owner",
            by=by,
            name=f"  {name} ",  # trimmed
            bio="  ".join(bio) + " " if bio is not None else None,  # runs of spaces collapse
            texts={"class": display} if display is not None else None,
            style=style,
        )
        d = self.draft
        assert sha256_hex(image) not in m.decisions and image != m.image, "every edit makes a new image"
        m.name, m.bio, m.texts, m.style, m.image, m.edits = name, new_bio, new_texts, new_style, image, m.edits + 1
        assert (d.name, d.bio.text if d.bio else None, d.texts, d.style) == (name, new_bio, new_texts, new_style)
        assert d.description == new_bio  # the description was the bio, so it follows it
        assert d.edits[:-1] == before.edits and d.reviews == before.reviews  # history is kept
        last = d.edits[-1]
        assert (last.role, last.by, list(last.fields), last.image_sha256) == ("owner", by, want, sha256_hex(image))
        drawn = compose(self.frame, ART, card_texts(self.frame, name, new_bio, new_texts), new_style)
        assert image == stamp_edit(drawn, m.edits)
        # the new image is pending and needs every approval again, whatever the old one had
        assert d.status == "pending" and d.awaiting() == list(ROLES) and d.auto_check is None

    @rule(by=people)
    def edit_that_changes_nothing(self, by: str) -> None:
        m = self.model
        with pytest.raises(DraftError, match="nothing changed"):
            edit_text(self.draft, ART, self.frame, role="owner", by=by, name=m.name, bio=m.bio, texts=dict(m.texts))

    @rule(how=st.sampled_from(["other art", "unknown slot", "reserved slot", "empty bio", "not a reviewer"]), by=people)
    def edit_that_is_refused(self, how: str, by: str) -> None:
        kw: dict[str, Any] = {"name": "Refused"}
        art, role, error = ART, "owner", DraftError
        if how == "other art":
            art = ART + b"\x00"
        elif how == "unknown slot":
            kw["texts"], error = {"stats": "9"}, FrameError
        elif how == "reserved slot":
            kw["texts"], error = {"name": "x"}, FrameError
        elif how == "empty bio":
            kw["bio"] = "   "
        else:
            role, error = "visitor", ValueError
        with pytest.raises(error):
            edit_text(self.draft, art, self.frame, role=role, by=by, **kw)

    # ── the store ──

    @rule()
    def save(self) -> None:
        self.store.save(DRAFT_ID, self.draft, art=ART, image=self.model.image)
        self.saved = (self.draft, copy.deepcopy(self.model))

    @rule()
    def load(self) -> None:
        """Start again from the files: what was saved last comes back, and what wasn't saved is gone."""
        if self.saved is None:
            assert not self.store.exists(DRAFT_ID) and self.store.ids() == []
            with pytest.raises(DraftNotFound):
                self.store.load(DRAFT_ID)
            return
        draft, art, image = self.store.load(DRAFT_ID)
        saved_draft, saved_model = self.saved
        assert draft == saved_draft and art == ART and image == saved_model.image
        assert self.store.ids() == [DRAFT_ID]
        self.draft, self.model = draft, copy.deepcopy(saved_model)

    # ── what holds after every step ──

    @invariant()
    def the_draft_matches_the_model(self) -> None:
        d, m = self.draft, self.model
        assert d.image_sha256 == sha256_hex(m.image) and d.art_sha256 == sha256_hex(ART)
        assert (len(d.reviews), len(d.edits)) == (m.reviews, m.edits)
        assert d.status == ("rejected" if m.rejected() else "approved" if m.approved() else "pending")
        assert d.awaiting() == [role for role in ROLES if role not in m.current()]
        for r in d.reviews:  # every decision on record is the one the model has for that image
            assert m.decisions[r.image_sha256][r.role] is (r.decision == "approved")
        assert sum(map(len, m.decisions.values())) == m.reviews  # and each role decided once per image
        assert CardDraft.model_validate_json(d.model_dump_json()) == d

    @invariant()
    def it_publishes_only_with_every_approval_of_these_bytes(self) -> None:
        d, m = self.draft, self.model
        if m.approved() and not m.rejected():
            check_publishable(d, ART, m.image)
        else:
            with pytest.raises(NotApproved):
                check_publishable(d, ART, m.image)
        for art, image in ((ART, m.image + b"\x00"), (ART + b"\x00", m.image), (ART, ART)):
            with pytest.raises(DraftError) as refused:  # other bytes than the reviewed ones, approved or not
                check_publishable(d, art, image)
            assert not isinstance(refused.value, NotApproved)


DraftReview.TestCase.settings = settings(stateful_step_count=25, deadline=None)
TestDraftReview = DraftReview.TestCase

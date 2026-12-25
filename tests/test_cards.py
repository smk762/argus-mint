"""cards: write_atomic (unique temp files, fsync before rename, no leftovers on failure), the draft
store's publish record, and the auto-check record."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from argus_mint.cards import (
    AutoCheck,
    DraftError,
    DraftNotFound,
    DraftStore,
    load_draft,
    save_draft,
    write_atomic,
    write_atomic_bytes,
)
from tests.test_cli import make_draft


def test_ids_does_not_raise_when_a_draft_vanishes_after_it_was_seen(tmp_path, monkeypatch):
    # ids() used to check DRAFT_FILE with is_file() and then stat() it again to sort. A delete
    # between those two calls raised FileNotFoundError. One stat, and a miss is skipped.
    store = DraftStore(tmp_path)
    for name in ("keepkeep", "gonegone"):
        d = tmp_path / name
        d.mkdir()
        (d / "draft.json").write_text("{}")

    seen = {"n": 0}
    real_stat = Path.stat

    def vanish_after_first_stat(self, *args, **kwargs):
        info = real_stat(self, *args, **kwargs)
        if self.name == "draft.json" and self.parent.name == "gonegone":
            seen["n"] += 1
            if seen["n"] == 1:
                self.unlink()
        return info

    monkeypatch.setattr(Path, "stat", vanish_after_first_stat)
    ids = store.ids()
    assert "keepkeep" in ids


def test_each_writer_gets_its_own_temp_file(tmp_path):
    # A fixed ".name.tmp" is shared by every writer of the same path: occupy it and the write must still work.
    (tmp_path / ".draft.json.tmp").mkdir()
    write_atomic(tmp_path / "draft.json", "new")
    assert (tmp_path / "draft.json").read_text() == "new"


def test_a_failed_write_leaves_no_temp_file_and_keeps_the_old_one(tmp_path):
    path = tmp_path / "draft.json"
    path.write_text("old")
    with pytest.raises(UnicodeEncodeError):
        write_atomic(path, "bad \udcff surrogate")
    assert path.read_text() == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["draft.json"]


def test_a_failed_bytes_write_leaves_no_temp_file_and_keeps_the_old_one(tmp_path, monkeypatch):
    path = tmp_path / "card.png"
    path.write_bytes(b"old-image")

    def boom(a, b):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        write_atomic_bytes(path, b"new-image")
    assert path.read_bytes() == b"old-image"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["card.png"]


def test_save_draft_keeps_the_previous_image_when_the_replace_fails(tmp_path, template_doc, monkeypatch):
    out, _ = make_draft(tmp_path, template_doc, "--placeholder")
    draft, art, image = load_draft(out)
    real_replace = os.replace

    def fail_art(src, dst):
        if str(dst).endswith("art.png"):
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_art)
    with pytest.raises(OSError, match="disk full"):
        save_draft(out, draft, art=art + b"x", image=image)
    assert (out / "art.png").read_bytes() == art
    loaded, again, _ = load_draft(out)
    assert again == art and loaded.image_sha256 == draft.image_sha256


def test_the_data_is_fsynced_before_the_rename(tmp_path, monkeypatch):
    path = tmp_path / "draft.json"
    events: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (events.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (events.append("replace"), real_replace(a, b))[1])
    write_atomic(path, "new")
    assert events[:2] == ["fsync", "replace"]
    assert path.read_text() == "new"


def test_a_publish_record_is_only_saved_for_a_draft_that_exists(tmp_path):
    store = DraftStore(tmp_path)
    with pytest.raises(DraftNotFound):
        store.save_published("abcdefabcdef", {"voucher": {}})
    assert list(tmp_path.iterdir()) == []  # no orphan directory or publish.json


def test_an_auto_check_held_for_a_person_cant_say_it_passed():
    base = {"at": datetime.now(UTC), "image_sha256": "0" * 64, "checks": ("art",)}
    assert AutoCheck(**base, passed=True).passed
    assert not AutoCheck(**base, passed=False, held=("auto-moderation is off",)).passed
    with pytest.raises(ValueError, match="held for a person"):
        AutoCheck(**base, passed=True, held=("auto-moderation is off",))
    with pytest.raises(ValueError, match="names what was checked"):
        AutoCheck(**(base | {"checks": ()}), passed=True)
    assert not AutoCheck(**(base | {"checks": ()}), passed=False, held=("the word filter flagged: name",)).passed


@pytest.mark.parametrize("raw", ["{truncated", "[]", '"str"'])
def test_corrupt_publish_json_raises_draft_error(tmp_path, raw):
    store = DraftStore(tmp_path)
    draft_id = store.new_id()
    d = store.path(draft_id)
    d.mkdir()
    (d / "publish.json").write_text(raw, encoding="utf-8")
    with pytest.raises(DraftError, match="publish.json"):
        store.published(draft_id)


def test_posts_belong_to_a_draft_and_an_unreadable_file_is_a_draft_error(tmp_path, monkeypatch):
    from argus_mint.cards import DRAFT_FILE, POSTS_FILE, DraftError, DraftNotFound, DraftStore, Post

    store = DraftStore(tmp_path / "drafts")
    now = datetime.now(UTC)
    post = Post(where="bluesky", url=None, at=now, sha256="0" * 64, recorded_at=now, by="poster")
    (tmp_path / "drafts" / "no-such-draft").mkdir(parents=True)  # a leftover directory isn't a draft
    with pytest.raises(DraftNotFound):
        store.add_post("no-such-draft", post)
    assert not (store.path("no-such-draft") / POSTS_FILE).exists()

    d = store.path("a-draft")
    d.mkdir()
    (d / DRAFT_FILE).write_text("{}")
    assert store.add_post("a-draft", post) == (post,)

    read = Path.read_text

    def gone(self, *a, **kw):  # removed, or a disk error, after posts() saw the file
        if self.name == POSTS_FILE:
            raise OSError("Input/output error")
        return read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", gone)
    with pytest.raises(DraftError, match="Input/output error"):
        store.posts("a-draft")

"""catalogue.record_decision: the file is replaced atomically, and only by a version that validated."""

from __future__ import annotations

from datetime import date

import pytest
import yaml

from argus_mint.catalogue import CatalogueError, record_decision, record_guard
from argus_mint.templates import load_template


def _draft(tmp_path, template_doc):
    doc = {k: v for k, v in template_doc.items() if k not in ("approved_by", "approved_at")} | {"status": "draft"}
    path = tmp_path / "t.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def test_the_original_is_never_written_in_place(tmp_path, template_doc):
    path = _draft(tmp_path, template_doc)
    original = path.read_text()
    with path.open() as before:
        new = record_decision(path, "approve", by="mod", today=date(2026, 11, 17), validate=load_template)
        assert before.read() == original  # replaced by rename: a reader who had it open still sees the old file
    assert new == "approved"
    assert path.read_text() != original and "approved_by" in path.read_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t.yaml"]


@pytest.mark.parametrize("last", ["status: draft", "approved_by: null", "approved_at: null"])
def test_a_review_key_on_an_unterminated_last_line_is_edited(tmp_path, template_doc, last):
    path = _draft(tmp_path, template_doc)
    text = path.read_text()
    text = text.replace(last + "\n", "")
    path.write_text(text + last)  # no newline at the end
    record_decision(path, "approve", by="mod", today=date(2026, 11, 17), validate=load_template)
    t = load_template(path)
    assert (t.status, t.approved_by, t.approved_at) == ("approved", "mod", date(2026, 11, 17))
    # assert the key occurs exactly once in the edited file
    assert path.read_text().count(last.split(":")[0].strip() + ":") == 1


def test_an_unterminated_guard_block_is_replaced_whole(tmp_path):
    path = tmp_path / "line.yaml"
    path.write_text("id: tide\nguard:\n- field: text\n  passed: false")
    record_guard(path, [{"field": "text", "passed": True}], validate=lambda p: yaml.safe_load(p.read_text()))
    assert yaml.safe_load(path.read_text()) == {"id": "tide", "guard": [{"field": "text", "passed": True}]}


def test_a_failed_validation_leaves_the_file_untouched(tmp_path, template_doc):
    path = _draft(tmp_path, template_doc)
    original = path.read_text()
    stat = path.stat()

    def reject(p):
        raise ValueError("no")

    with pytest.raises(CatalogueError, match="left unchanged"):
        record_decision(path, "approve", by="mod", today=date(2026, 11, 17), validate=reject)
    assert path.read_text() == original and path.stat().st_ino == stat.st_ino
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t.yaml"]

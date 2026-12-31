"""Regression tests for audit findings in posting, projects, server_projects, references and darkroom."""

from __future__ import annotations

import contextlib
import threading

from argus_mint.posting import AnchorLeaf, AnchorStore
from tests.test_posting import _record


def test_concurrent_anchor_adds_keep_every_record(tmp_path, monkeypatch):
    store = AnchorStore(tmp_path / "anchors")
    load = store.load
    barrier = threading.Barrier(4, timeout=0.2)

    def slow_load(project):  # every add reads before any writes, unless add serialises them
        out = load(project)
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()
        return out

    monkeypatch.setattr(store, "load", slow_load)

    def add(i):
        leaf = AnchorLeaf(draft=f"d{i}", number=f"T{i}", sha256=f"{i:064x}")
        store.add("lamp", _record(i, [leaf], tmp_path / f"tree-{i}.json"))

    threads = [threading.Thread(target=add, args=(i,)) for i in range(1, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.epoch for r in load("lamp")) == [1, 2, 3, 4]


def _example_links():
    from argus_mint.projects import load_bundle
    from tests.test_teasers import PID, REPO

    b = load_bundle(REPO / "projects" / PID)
    (links, _path), *_ = b.teasers.values()
    return b, links


def test_a_viewpoint_teaser_on_another_frame_says_it_must_use_its_identitys():
    from argus_mint.projects import FrameLink, teaser_problems

    b, links = _example_links()
    t2 = links.teasers["T2"].model_copy(update={"frame": FrameLink(id="example-teaser", version=1)})
    links = links.model_copy(update={"teasers": {**links.teasers, "T2": t2}})
    assert "T2: a viewpoint teaser must use its identity's frame (example-teasers/harbour-feed v1)" in teaser_problems(
        b, links
    )


def test_a_draft_saved_over_while_it_is_checked_is_not_approved(tmp_path):
    from tests.test_server_projects import Guard, _approve, make

    build = make.__wrapped__(tmp_path)
    path = None

    class SavesMidCheck(Guard):  # a concurrent save rewrites the draft while SingGuard judges it
        def check_text(self, text, policy=None):
            path.write_text(path.read_text().replace(text, "The sea keeps what it is given."))
            return super().check_text(text, policy)

    c, _, root = build(SavesMidCheck())
    path = root / "lines" / "every-boat-v1.yaml"
    r = _approve(c, "line", "every-boat", 1)
    assert r.status_code == 409 and "changed while it was checked" in r.json()["detail"]
    assert "status: draft" in path.read_text()


def test_a_new_project_version_never_overwrites_an_approved_project_yaml(tmp_path):
    from tests.test_server_projects import AUTH, PID, _approve, make

    c, _, root = make.__wrapped__(tmp_path)()
    assert _approve(c, "project", PID, 1).status_code == 200
    before = (root / "project.yaml").read_text()
    r = c.post(f"/projects/{PID}/files/project/{PID}/2", json={"doc": {"title": "Replaced"}}, headers=AUTH)
    assert r.status_code == 409 and "approved v1" in r.json()["detail"]
    assert (root / "project.yaml").read_text() == before


def test_project_file_review_refuses_a_stale_or_invalid_hash_and_accepts_the_current_one(tmp_path):
    from tests.test_server_projects import AUTH, LINE, PID, _save, make

    c, guard, root = make.__wrapped__(tmp_path)()
    saved = _save(c, "line", "tide", 1, LINE)
    assert saved.status_code == 200
    seen = saved.json()["file"]["hash"]

    # A concurrent save lands between the reviewer's read and their approval POST.
    updated = _save(c, "line", "tide", 1, {**LINE, "text": "Changed after review."})
    assert updated.status_code == 200
    current = updated.json()["file"]["hash"]
    assert current != seen

    guard.calls.clear()
    url = f"/projects/{PID}/files/line/tide/1/review"
    stale = c.post(url, json={"decision": "approve", "by": "mod", "hash": seen}, headers=AUTH)
    assert stale.status_code == 409 and "changed since it was shown" in stale.json()["detail"]
    assert guard.calls == []  # refused before calling SingGuard
    assert "status: draft" in (root / "lines" / "tide-v1.yaml").read_text()

    bad = c.post(url, json={"decision": "approve", "by": "mod", "hash": "not-a-hash"}, headers=AUTH)
    assert bad.status_code == 422

    ok = c.post(url, json={"decision": "approve", "by": "mod", "hash": current}, headers=AUTH)
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    approved_hash = ok.json()["hash"]  # approval records approved_by/approved_at, which are part of the hash

    # Retiring also checks hash when supplied.
    stale_retire = c.post(url, json={"decision": "retire", "by": "mod", "hash": current}, headers=AUTH)
    assert stale_retire.status_code == 409 and "changed since it was shown" in stale_retire.json()["detail"]
    assert "status: approved" in (root / "lines" / "tide-v1.yaml").read_text()

    retired = c.post(url, json={"decision": "retire", "by": "mod", "hash": approved_hash}, headers=AUTH)
    assert retired.status_code == 200 and retired.json()["status"] == "retired"


def test_project_file_review_with_hash_never_records_guard_on_a_file_changed_mid_check(tmp_path):
    from tests.test_server_projects import AUTH, PID, Guard, make

    build = make.__wrapped__(tmp_path)
    path = None

    class SavesMidCheck(Guard):
        def check_text(self, text, policy=None):
            path.write_text(path.read_text().replace(text, "Saved while SingGuard ran."))
            return super().check_text(text, policy)

    c, _, root = build(SavesMidCheck())
    path = root / "lines" / "every-boat-v1.yaml"
    seen = next(
        f["hash"]
        for f in c.get(f"/projects/{PID}", headers=AUTH).json()["files"]
        if f["kind"] == "line" and f["id"] == "every-boat"
    )
    r = c.post(
        f"/projects/{PID}/files/line/every-boat/1/review",
        json={"decision": "approve", "by": "mod", "hash": seen},
        headers=AUTH,
    )
    assert r.status_code == 409 and "changed since it was shown" in r.json()["detail"]
    text = path.read_text()
    assert "status: draft" in text and "guard:" not in text


def test_catalogue_review_refuses_a_stale_hash_and_accepts_the_current_one(tmp_path):
    from fastapi.testclient import TestClient

    from argus_mint.server import Settings, create_app
    from tests.test_server_projects import AUTH, REPO, TOKEN

    templates = tmp_path / "templates"
    templates.mkdir()
    t = templates / "example-portrait-v1.yaml"
    t.write_text(
        (REPO / "templates" / "example-portrait-v1.yaml")
        .read_text()
        .replace("status: approved", "status: draft")
        .replace("approved_by: dragonhound_dev\n", "")
        .replace("approved_at: 2026-11-08\n", "")
    )
    frames = tmp_path / "frames"
    frames.mkdir()
    bios = tmp_path / "bios"
    bios.mkdir()
    cfg = Settings(
        drafts_dir=tmp_path / "drafts",
        samples_dir=tmp_path / "samples",
        templates_dir=templates,
        frames_dir=frames,
        bios_dir=bios,
        moderator_token=TOKEN,
    )
    c = TestClient(create_app(cfg, probe_fn=lambda _u: False))
    current = next(x["hash"] for x in c.get("/templates").json() if x["template"]["id"] == "example-portrait")
    stale = "0x" + "0" * 64
    url = "/templates/example-portrait/1/review"
    r = c.post(url, json={"decision": "approve", "by": "mod", "hash": stale}, headers=AUTH)
    assert r.status_code == 409 and "changed since it was shown" in r.json()["detail"]
    assert "status: draft" in t.read_text()
    approved = c.post(url, json={"decision": "approve", "by": "mod", "hash": current}, headers=AUTH)
    assert approved.status_code == 200
    approved_hash = approved.json()["hash"]
    assert c.post(url, json={"decision": "retire", "by": "mod", "hash": stale}, headers=AUTH).status_code == 409
    assert c.post(url, json={"decision": "retire", "by": "mod", "hash": current}, headers=AUTH).status_code == 409
    assert "status: approved" in t.read_text()
    assert c.post(url, json={"decision": "retire", "by": "mod", "hash": approved_hash}, headers=AUTH).status_code == 200

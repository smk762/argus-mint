"""Training's provenance edges: reused sibling runs, held-out references, odd scores and clients."""

from __future__ import annotations

import hashlib
import shutil

import httpx
import pytest

from argus_mint.training import TrainingError, TrainingStore, _forge_lora, judge, split_held_out
from argus_mint.training_clients import ForgeClient, ProofClient, TrainingClientError
from tests.test_teasers import AUTH, PID, REPO, approve, png
from tests.test_training import FakeForge, FakeProof, keeper_with_training, make, step
from tests.test_training import world as world  # noqa: PLC0414 - the fixture

KEY = (PID, "keeper", 1)


def _store(world) -> TrainingStore:
    return TrainingStore(world[0] / "training")


def _edit(world, **fields) -> None:
    store = _store(world)
    with store.lock:
        store.save(store.load(*KEY).model_copy(update=fields))


# -- split and judge ------------------------------------------------------------------------------------


def test_duplicates_in_the_ranking_never_shrink_the_training_set():
    ranked = ["a.png", "a.png", "c.png", "b.png", "d.png", "e.png", "f.png", "g.png", "h.png", "i.png"]
    train, held = split_held_out(ranked, 6, 3)
    assert (len(set(train)), len(train), len(set(held)), len(held), set(train) & set(held)) == (6, 6, 3, 3, set())
    assert set(train) | set(held) == set(ranked)


def test_duplicates_never_count_toward_the_images_needed():
    with pytest.raises(TrainingError, match="kept 8 images"):
        split_held_out(["a.png", "a.png", "c.png", "b.png", "d.png", "e.png", "f.png", "g.png", "h.png"], 6, 3)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True])
def test_only_a_finite_number_is_a_score(bad):
    report = {"verdict": {"passed": True, "pending": False}, "aggregate": {"means": {"identity": bad}}}
    for min_score in (None, 0.5):
        passed, _, _, score, reasons = judge(report, "identity", min_score)
        assert passed is False and score is None
        assert any("didn't score identity" in r for r in reasons)


def test_a_lora_outside_the_export_is_named_in_the_error():
    with pytest.raises(TrainingError, match=r"outside the export \('\.\./evil\.safetensors'\)"):
        _forge_lora(
            None,
            {"export_dir": "e", "output_name": "o", "trigger": "t"},
            "forge-1",
            {"export_dir": "e", "lora": {"export_path": "../evil.safetensors", "path": "/x", "sha256": "0" * 64}},
            base_model="b",
            hashes={},
        )


# -- the world, over HTTP ---------------------------------------------------------------------------------


class SlowProof(FakeProof):  # the report isn't there yet when mint asks for it the first time
    hide = True

    def report(self, run_id):
        return None if self.hide else super().report(run_id)


def test_a_forge_run_started_for_another_config_is_not_adopted(world):
    _, _, exports, _ = world
    forge = FakeForge(exports, end="failed")
    c, _sib, _ = make(world, upto=3, forge=forge)
    step(c, "train", expect="failed")
    r = _store(world).load(*KEY)
    old = r.runs[-1]
    stale = old.model_copy(update={"inputs": {**old.inputs, "trigger": "someone_else"}})
    _edit(world, runs=(*r.runs[:-1], stale))
    forge.end = "succeeded"
    forge.runs["forge-1"]["status"] = "running"  # still going in forge, but trained for another trigger
    forge.polls = -100
    v = step(c, "train", expect="failed")
    assert "409 run forge-1 is active" in v["record"]["runs"][-1]["error"] and list(forge.runs) == ["forge-1"]
    forge.runs["forge-1"]["status"] = "succeeded"
    forge.polls = 0
    v = step(c, "train")
    assert [k for k, _ in forge.calls].count("run") == 2 and v["record"]["lora"]["forge_run"] == "forge-2"


def test_a_proof_run_is_reused_only_for_the_same_lora(world):
    _, _, _, loras = world
    proof = SlowProof(loras)
    c, _sib, _ = make(world, upto=4, proof=proof)
    step(c, "evaluate", expect="failed")
    assert len(proof.bodies) == 1
    r = _store(world).load(*KEY)  # the LoRA is retrained meanwhile: the old run scored other weights
    (loras / r.lora.name).write_bytes(b"retrained")
    _edit(world, lora=r.lora.model_copy(update={"sha256": hashlib.sha256(b"retrained").hexdigest()}))
    proof.hide = False
    v = step(c, "evaluate")
    assert len(proof.bodies) == 2 and v["record"]["evaluation"]["proof_run"] == proof.bodies[-1]["run_id"]


def test_a_proof_run_for_the_same_lora_is_followed_not_run_again(world):
    _, _, _, loras = world
    proof = SlowProof(loras)
    c, _sib, _ = make(world, upto=4, proof=proof)
    step(c, "evaluate", expect="failed")
    proof.hide = False
    v = step(c, "evaluate")
    assert len(proof.bodies) == 1 and v["record"]["evaluation"]["proof_run"] == proof.bodies[0]["run_id"]


def test_a_candidate_rendered_twice_is_recorded_once(world):
    """Two overlapping runs of the step can render the same number: the last one's candidate replaces the first."""
    c, _sib, darkroom = make(world)
    store = _store(world)
    batch = darkroom.batch

    def racing_batch():  # candidates render at batch priority, through darkroom.batch()
        b = batch()
        generate = b.generate

        def racing(req, init=None):  # another run commits candidate 2 while this one renders it
            out = generate(req, init)
            r = store.load(*KEY)
            if len(r.candidates) == 1:
                ghost = r.candidates[0].model_copy(update={"n": 2, "sha256": "00" * 32})
                with store.lock:
                    store.save(r.model_copy(update={"candidates": (*r.candidates, ghost)}))
            return out

        b.generate = racing
        return b

    darkroom.batch = racing_batch
    v = step(c, "candidates")
    ns = [x["n"] for x in v["record"]["candidates"]]
    assert ns == sorted(set(ns)) and len(ns) == 12
    assert v["record"]["candidates"][1]["sha256"] != "00" * 32


def test_a_changed_held_out_reference_never_reaches_proof(tmp_path):
    root = tmp_path / "projects" / PID
    shutil.copytree(REPO / "projects" / PID, root)
    image = png(8, 8, (9, 9, 9))
    (root / "identities" / "held.png").write_bytes(image)
    synthetic = {"kind": "synthetic", "source": "mint", "license": "own",
                 "generator": {"model": "m", "seed": 1, "prompt": "p"}}  # fmt: skip
    ref = {"file": "held.png", "sha256": hashlib.sha256(image).hexdigest(), "provenance": synthetic, "held_out": True}
    keeper_with_training(root, references=[ref])
    approve(root)
    exports, loras = tmp_path / "exports", tmp_path / "loras"
    exports.mkdir()
    loras.mkdir()
    w = (tmp_path, root, exports, loras)
    c, _sib, _ = make(w)
    step(c, "candidates")
    (root / "identities" / "held.png").write_bytes(png(8, 8, (1, 1, 1)))  # swapped after approval
    v = step(c, "select", expect="failed")
    assert "differs from its recorded sha256" in v["record"]["runs"][-1]["error"]
    assert v["record"]["selection"] is None


def test_a_broken_record_is_an_http_error_on_the_candidate_route(world):
    c, _sib, _ = make(world)
    step(c, "candidates")
    (_store(world).dir(*KEY) / "record.json").write_text("{not json")
    r = c.get(f"/projects/{PID}/identities/keeper/1/training/candidates/1", headers=AUTH)
    assert r.status_code == 500 and "record.json" in r.json()["detail"]


def test_a_candidate_image_needs_the_moderator_token(world):
    from tests.test_teasers import AUTH

    c, _sib, _ = make(world)
    step(c, "candidates")
    url = f"/projects/{PID}/identities/keeper/1/training/candidates"
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        r = c.get(f"{url}/1", headers=headers)
        assert r.status_code == 401 and r.headers["content-type"] == "application/json"
        assert c.get(f"{url}/9999", headers=headers).status_code == 401  # nor which candidates exist
    r = c.get(f"{url}/1", headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


@pytest.mark.parametrize("how", ["absolute", "dotdot", "symlink"])
def test_a_candidate_outside_the_records_directory_is_never_read(world, how):
    """The record names both the file and its sha256, so a matching hash is no reason to read it."""
    c, _sib, _ = make(world)
    step(c, "candidates")
    store = _store(world)
    d = store.dir(*KEY)
    secret = world[0] / "secret.key"
    secret.write_bytes(b"not a candidate")
    if how == "symlink":
        (d / "candidates" / "link.png").symlink_to(secret)
    file = {"absolute": str(secret), "dotdot": "../../../secret.key", "symlink": "candidates/link.png"}[how]
    assert (d / file).read_bytes() == b"not a candidate"  # the path does reach it
    first, *rest = store.load(*KEY).candidates
    bad = first.model_copy(update={"file": file, "sha256": hashlib.sha256(b"not a candidate").hexdigest()})
    _edit(world, candidates=(bad, *rest))

    r = c.get(f"/projects/{PID}/identities/keeper/1/training/candidates/{first.n}", headers=AUTH)
    assert r.status_code == 500 and "training directory" in r.json()["detail"]
    assert b"not a candidate" not in r.content
    v = step(c, "select", expect="failed")  # nor sent to curator
    assert "training directory" in v["record"]["runs"][-1]["error"]


def test_the_training_record_needs_the_moderator_token(world):
    from tests.test_teasers import AUTH

    c, _sib, _ = make(world)
    step(c, "candidates")
    url = f"/projects/{PID}/identities/keeper/1/training"
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        r = c.get(url, headers=headers)
        assert r.status_code == 401 and set(r.json()) == {"detail"}
        missing = c.get(url.replace("/keeper/", "/nobody/"), headers=headers)
        assert missing.status_code == 401  # nor which identities exist: the token comes before the lookup
    assert c.get(url, headers=AUTH).json()["record"]["candidates"]


# -- identity check and clients --------------------------------------------------------------------------


def test_run_ids_stay_one_path_segment_and_odd_bodies_are_client_errors():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.raw_path.startswith(b"/run/html"):
            return httpx.Response(200, text="<html>proxy</html>")
        if request.url.raw_path.startswith(b"/run/list"):
            return httpx.Response(200, json=[1, 2])
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    proof = ProofClient("http://proof:8104", client)
    proof.report("../score?x=1#y")
    proof.manifest("a/b")
    assert [r.url.raw_path for r in seen] == [b"/report/..%2Fscore%3Fx%3D1%23y", b"/report/a%2Fb/manifest"]
    for bad in ("..", "."):
        with pytest.raises(TrainingClientError):
            proof.report(bad)
    forge = ForgeClient("http://forge:8103", client)
    with pytest.raises(TrainingClientError, match="not JSON"):
        forge.status("html")
    with pytest.raises(TrainingClientError, match="not a JSON object"):
        forge.status("list")
    assert forge.status("ok") == {"ok": True}


def test_json_error_without_detail_keeps_the_body_and_maybe_keeps_the_status():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/health"):
            return httpx.Response(502, json={"error": "forge overloaded"})
        return httpx.Response(503, text="forge busy")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    forge = ForgeClient("http://forge:8103", client)
    with pytest.raises(TrainingClientError, match="forge overloaded") as json_err:
        forge.health()
    assert json_err.value.status == 502
    assert "None" not in str(json_err.value)
    with pytest.raises(TrainingClientError, match="forge busy") as maybe_err:
        forge.status("run-1")
    assert maybe_err.value.status == 503


# -- the identity's references in the select step -----------------------------------------------------------


def _with_references(world, *refs: tuple[str, bytes, bool]) -> None:
    """Give the keeper these references: (file, its bytes, held out), written beside its identity file."""
    root = world[1]
    out = []
    for file, data, held_out in refs:
        path = root / "identities" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        provenance = {"kind": "stock", "source": "a library", "license": "CC0"}
        sha = hashlib.sha256(data).hexdigest()
        out.append({"file": file, "sha256": sha, "provenance": provenance, "held_out": held_out})
    keeper_with_training(root, references=out)
    approve(root)


def test_an_anchor_left_in_curator_by_an_earlier_training_is_never_used(world):
    """Curator never overwrites an upload, and mint never sees the anchors again after the scan."""
    _with_references(world, ("refs/now.png", b"the reference now", False))
    c, sib, _ = make(world)
    step(c, "candidates")
    old = b"another person"
    sib["curator"].files |= {"anchor-01.png": old, f"anchor-01-{hashlib.sha256(old).hexdigest()[:16]}.png": old}
    step(c, "select")
    (scan,) = [body for call, body in sib["curator"].calls if call == "scan"]
    assert [sib["curator"].files[n] for n in scan["faces"]["reference_paths"]] == [b"the reference now"]


def test_held_out_references_that_share_a_file_name_all_reach_proof(world):
    _with_references(world, ("front/jo.png", b"from the front", True), ("side/jo.png", b"from the side", True))
    c, _sib, _ = make(world)
    step(c, "candidates")
    step(c, "select")
    sel = _store(world).load(*KEY).selection
    sent = {p.read_bytes() for p in (world[2] / sel.proof_export / "references").glob("identity-*")}
    assert sent == {b"from the front", b"from the side"}


@pytest.mark.parametrize("held_out", [False, True], ids=["anchor", "held-out"])
def test_a_reference_outside_the_identitys_directory_is_never_read(world, held_out):
    _with_references(world, ("../../../secret.key", b"not a reference", held_out))
    c, sib, _ = make(world)
    step(c, "candidates")
    v = step(c, "select", expect="failed")
    assert "not under its identity's directory" in v["record"]["runs"][-1]["error"]
    assert b"not a reference" not in sib["curator"].files.values()


def test_a_candidate_that_changed_on_disk_is_never_uploaded(world):
    c, sib, _ = make(world)
    step(c, "candidates")
    store = _store(world)
    r = store.load(*KEY)
    store.candidate_path(r, r.candidates[0]).write_bytes(b"something else")
    v = step(c, "select", expect="failed")
    assert "differs from the one rendered" in v["record"]["runs"][-1]["error"]
    assert not [call for call, _ in sib["curator"].calls if call == "upload"]

"""Training an identity: candidates, curator, lens, forge, proof and the pin, with stub siblings only."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from argus_mint import training
from argus_mint.projects import load_bundle
from argus_mint.server import Settings, create_app
from argus_mint.server_training import TrainingClients
from argus_mint.training import (
    STEPS,
    StepRun,
    TrainingError,
    TrainingRecord,
    TrainingStore,
    candidate_request,
    candidate_seed,
    check_held_out,
    judge,
    rank_kept,
    refusal,
    split_held_out,
    step_state,
    vouches,
)
from argus_mint.training_clients import CuratorClient, ForgeClient, LensClient, ProofClient, TrainingClientError
from tests.test_teasers import AUTH, PID, REPO, TOKEN, Stub, approve, png

TRAINING = {
    "model": "sdxl/base.safetensors",
    "sampling": {"sampler": "dpmpp_2m", "scheduler": "karras", "steps": 20, "cfg": 6},
    "width": 512,
    "height": 512,
    "candidates": 12,
    "train": 6,
    "held_out": 3,
    "trigger": "kpr_keeper",
    "proof_seeds": 2,
}
URL = f"/projects/{PID}/identities/keeper/1/training"
CURATOR_OUT = "/data/out"  # where the stub curator (like the real one) mounts the shared exports volume


# -- stub siblings: each does what the real one does to the shared volume -----------------------------


class FakeCurator:
    """Curator: keeps uploads in a folder, 'scans' them (distance from the file's number), keeps all but
    ``refuse``, and exports a selection flattened into the exports volume with a manifest. Its absolute
    paths (``exported_abs_path``, ``dest``) are its own view of that volume, mounted at ``CURATOR_OUT``,
    as the real curator's are: mint never reads them, only the files under its own ``exports``."""

    def __init__(self, exports: Path, *, refuse: tuple[str, ...] = (), overlap: bool = False):
        self.exports, self.refuse, self.overlap = exports, refuse, overlap
        self.files: dict[str, bytes] = {}
        self.calls: list[tuple[str, Any]] = []

    def upload(self, folder, files):
        self.calls.append(("upload", (folder, [n for n, _ in files])))
        skipped = [n for n, _ in files if n in self.files]  # never overwritten, as in the real one
        self.files = dict(files) | self.files
        return {"folder": folder, "saved": len(files) - len(skipped), "skipped": skipped, "errors": []}

    def scan(self, body):
        self.calls.append(("scan", body))
        results = [
            {"rel_path": n, "abs_path": f"/data/images/{n}", "score": 0.8,
             "faces": [{"primary": True, "reference_distance": 0.1 + 0.01 * i, "cluster_distance": 0.2}]}
            for i, n in enumerate(sorted(self.files))
        ]  # fmt: skip
        return {"scan_id": "scan-1", "results": results, "reference_skipped": None}

    def select(self, scan_id, body):
        self.calls.append(("select", (scan_id, body)))
        rows = [{"rel_path": n, "abs_path": "", "keep_reason": "face-source:identity" if n in self.refuse else ""}
                for n in sorted(self.files)]  # fmt: skip
        return {
            "scan_id": scan_id,
            "total": len(rows),
            "kept": sum(1 for r in rows if not r["keep_reason"]),
            "rows": rows,
        }

    def export(self, body):
        self.calls.append(("export", body))
        dest = self.exports / body["dest"]
        dest.mkdir(parents=True, exist_ok=True)
        selection = list(body["selection"])
        if self.overlap and body["dest"].endswith("/references"):
            train = [c for c in self.calls if c[0] == "export"][0][1]["selection"]
            selection[0] = train[0]  # a curator bug: a training image among the references
        rows = []
        for name in selection:
            (dest / name).write_bytes(self.files[name])
            rows.append({"manifest_version": "2.3", "rel_path": name, "abs_path": f"/data/images/{name}",
                         "exported_path": name, "exported_abs_path": f"{CURATOR_OUT}/{body['dest']}/{name}"})  # fmt: skip
        (dest / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        return {
            "copied": len(rows),
            "dest": f"{CURATOR_OUT}/{body['dest']}",
            "exported_paths": {n: n for n in selection},
        }


class FakeLens:
    def __init__(self, *, miss: str | None = None):
        self.miss = miss
        self.calls: list[tuple[list[str], dict]] = []

    def caption_batch(self, files, form):
        self.calls.append(([n for n, _ in files], form))
        res = {
            n: {"final_caption": "identity text", "caption_variants": {"identity": "x", "training": "grey beard, coat"}}
            for n, _ in files
            if n != self.miss
        }
        return {"results": res, "errors": {}}


class FakeForge:
    """``report``: how a succeeded run reports its LoRA. ``lora`` (forge >= #52: ``lora`` on the run, written
    away from kohya's default layout so the test proves mint follows it), ``legacy`` (no ``lora`` key: an
    older forge), ``bad_sha`` (a sha256 that doesn't match the file), ``no_sha`` / ``short_sha`` (a ``lora``
    with no sha256, or not a sha256). ``write=False``: the trainer exited 0 and left no file, which forge
    reports as ``lora`` null (an older forge, ``legacy``, just has no file where kohya's layout puts it).

    ``config`` writes ``forge/kohya/config.toml`` and ``dataset.toml`` into the export as forge does, and
    the run trains the LoRA they name. ``intrude``: fields of another ``/config`` for the same export that
    lands between mint's and its ``/run`` (``output_name``, ``trigger``, ``base_model``, or ``learning_rate``:
    a field mint doesn't read back). While a run is active, ``/config`` for its export and any new ``/run``
    are 409s. ``base_model``: the one forge writes whatever mint asks for."""

    def __init__(
        self, exports: Path, *, enabled: bool = True, end: str = "succeeded", write: bool = True, report: str = "lora"
    ):
        self.exports, self.enabled, self.end, self.write, self.report = exports, enabled, end, write, report
        self.runs: dict[str, dict] = {}
        self.keys: dict[str, str] = {}
        self.lose_answer = self.omit_export = False
        self.intrude: dict[str, str] = {}
        self.base_model: str | None = None
        self.calls: list[tuple[str, Any]] = []
        self._outputs: dict[str, str] = {}
        self.polls = 0

    def health(self):
        return {"status": "ok", "training": "enabled" if self.enabled else "disabled"}

    def _forge(self, body):
        """What forge's kohya emitter writes for ``body``, the fields mint checks; returns the files as
        forge's ``/config`` answer shows them."""
        forged = self.exports / body["export_dir"] / "forge" / "kohya"
        forged.mkdir(parents=True, exist_ok=True)
        base = self._base(body)
        files = {
            "config.toml": f'pretrained_model_name_or_path = "{base}"\noutput_dir = "/data/out/x"\n'
            f'output_name = "{body["output_name"]}"\nlearning_rate = {body.get("learning_rate", 0.0001)}\n',
            "dataset.toml": f'[[datasets]]\n[[datasets.subsets]]\nclass_tokens = "{body["trigger"]}"\n',
        }
        for name, content in files.items():
            (forged / name).write_text(content, encoding="utf-8")
        self.output = body["output_name"]
        self._outputs[body["export_dir"]] = body["output_name"]
        return [{"name": f"forge/kohya/{n}", "path": str(forged / n), "content": c} for n, c in files.items()]

    def _base(self, body):
        return self.base_model or body.get("base_model", "forge-default.safetensors")

    def _refuse_if_active(self, route, export_dir=None):
        for r in self.runs.values():
            if r["status"] in ("queued", "pending", "running") and export_dir in (None, r["_export_dir"]):
                raise TrainingClientError(f"forge POST {route}: 409 run {r['run_id']} is active", 409)

    def config(self, body):
        self.calls.append(("config", body))
        self._refuse_if_active("/config", body["export_dir"])
        files = self._forge(body)
        return {
            "trainer": "kohya",
            "export_dir": body["export_dir"],
            "output_name": body["output_name"],
            "base_model": self._base(body),  # what it wrote, its default or not
            "files": files,
            "warnings": [],
        }

    def run(self, body, idempotency_key=None):
        self.calls.append(("run", body))
        if idempotency_key not in self.keys:
            self._refuse_if_active("/run")
        if self.intrude:
            last = next(b for k, b in reversed(self.calls) if k == "config")
            self._forge(last | self.intrude)
        if idempotency_key in self.keys:  # forge's Idempotency-Key: the same request gets the run it started
            return copy.deepcopy(self.runs[self.keys[idempotency_key]])
        run_id = f"forge-{len(self.runs) + 1}"
        out_name = self._outputs.get(body["export_dir"], self.output)
        self.runs[run_id] = {
            "run_id": run_id,
            "status": "running",
            "export_dir": f"/data/out/{body['export_dir']}",  # forge resolves it
            "_export_dir": body["export_dir"],
            "_output": out_name,
        }
        if self.report != "legacy":  # forge 0.5.0 hashes the config it launches with
            kohya = self.exports / body["export_dir"] / "forge" / "kohya"
            self.runs[run_id]["config_sha256"] = {
                f"forge/kohya/{n}": hashlib.sha256((kohya / n).read_bytes()).hexdigest()
                for n in ("config.toml", "dataset.toml")
            }
        self.export = body["export_dir"]
        if idempotency_key:
            self.keys[idempotency_key] = run_id
        if self.lose_answer:  # the run started, and the answer never reached mint
            self.lose_answer = False
            raise TrainingClientError("forge: connection reset")
        if self.omit_export:
            del self.runs[run_id]["export_dir"]
        return copy.deepcopy(self.runs[run_id])

    def status(self, run_id):
        self.polls += 1
        state = self.runs.get(run_id)
        if state is None:
            return None
        if state["status"] == "running" and self.polls >= 2:
            state["status"] = self.end
            if self.end == "succeeded" and not self.write and self.report != "legacy":
                state |= {"lora": None, "message": "the trainer exited 0, but forge found no LoRA where it said"}
            elif self.end == "succeeded" and self.write:
                sub = "output" if self.report == "legacy" else "elsewhere"
                output = state.get("_output", self.output)
                export_dir = state.get("_export_dir", state.get("export_dir", self.export))
                rel = f"forge/kohya/{sub}/{output}.safetensors"
                out = self.exports / export_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                data = b"lora weights " + run_id.encode()
                out.write_bytes(data)
                sha = hashlib.sha256(data if self.report != "bad_sha" else b"other").hexdigest()
                if self.report != "legacy":
                    state["lora"] = {"path": f"/data/out/{export_dir}/{rel}", "export_path": rel,
                                     "sha256": sha, "size_bytes": len(data)}  # fmt: skip
                    if self.report == "no_sha":
                        del state["lora"]["sha256"]
                    elif self.report == "short_sha":
                        state["lora"]["sha256"] = sha[:12]
        return copy.deepcopy(state)


class FakeProof:
    def __init__(self, loras: Path, *, pending=False):
        self.loras, self.pending, self.other_lora = loras, pending, False
        self.bodies: list[dict] = []
        self.calls: list[tuple[str, Any]] = []
        self.reports: dict[str, dict] = {}

    def run(self, body):
        self.calls.append(("run", body))
        self.bodies.append(body)
        self.reports[body["run_id"]] = body
        return {"run_id": body["run_id"], "type": "complete", "report": {"run_id": body["run_id"]}}

    def report(self, run_id):
        self.calls.append(("report", run_id))
        if run_id not in self.reports:
            return None
        return {
            "run_id": run_id,
            "verdict": {"passed": not self.pending, "pending": self.pending, "reasons": []},
            "aggregate": {"means": {"identity": 0.72, "likeness": None}},
        }

    def manifest(self, run_id):
        self.calls.append(("manifest", run_id))
        body = self.reports[run_id]
        sha = hashlib.sha256((self.loras / body["lora"]).read_bytes()).hexdigest()
        if self.other_lora:
            sha = "0" * 64
        return {"run_id": run_id, "loras": [{"name": body["lora"], "sha256": sha, "weight": 1.0}]}


# -- the world ------------------------------------------------------------------------------------------


def keeper_with_training(root: Path, **extra: Any) -> None:
    f = root / "identities" / "keeper-v1.yaml"
    doc = yaml.safe_load(f.read_text())
    doc |= {"check_metric": "identity", "training": TRAINING} | extra
    f.write_text(yaml.safe_dump(doc, sort_keys=False))


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "projects" / PID
    shutil.copytree(REPO / "projects" / PID, root)
    keeper_with_training(root)
    approve(root)
    exports, loras = tmp_path / "exports", tmp_path / "loras"
    exports.mkdir()
    loras.mkdir()
    return tmp_path, root, exports, loras


def make(world, *, upto=0, **over):
    """An app with stub siblings, its first ``upto`` steps done."""
    tmp_path, root, exports, loras = world
    sib = {
        "curator": FakeCurator(exports), "lens": FakeLens(), "forge": FakeForge(exports), "proof": FakeProof(loras),
    } | {k: over.pop(k) for k in ("curator", "lens", "forge", "proof") if k in over}  # fmt: skip
    darkroom = over.pop("darkroom", Stub())
    clients = TrainingClients(**sib, exports_dir=exports, loras_dir=loras, poll_seconds=0.0, sleep=lambda s: None)
    cfg = Settings(**({
        "drafts_dir": tmp_path / "drafts", "samples_dir": tmp_path / "samples", "templates_dir": REPO / "templates",
        "frames_dir": REPO / "frames", "bios_dir": REPO / "bios", "projects_dir": root.parent,
        "backgrounds_dir": tmp_path / "backgrounds", "training_dir": tmp_path / "training", "moderator_token": TOKEN,
    } | over))  # fmt: skip
    c = TestClient(create_app(cfg, darkroom=darkroom, probe_fn=lambda url: False, training=clients))
    for s in STEPS[:upto]:
        step(c, s)
    return c, sib, darkroom


def step(c: TestClient, name: str, *, expect: str = "done") -> dict:
    r = c.post(f"{URL}/{name}", headers=AUTH)
    assert r.status_code == 202, r.text
    for _ in range(500):
        v = c.get(URL, headers=AUTH).json()
        if v["steps"][name] in ("done", "failed"):
            assert v["steps"][name] == expect, v["record"]["runs"][-1]
            return v
        time.sleep(0.01)
    raise AssertionError(f"step {name} didn't finish")


# -- the whole run ----------------------------------------------------------------------------------------


def test_training_runs_one_step_at_a_time_and_pins_a_draft_version(world):
    tmp_path, root, exports, loras = world
    c, sib, darkroom = make(world)
    assert c.get("/health").json()["capabilities"]["identity_training"] is True
    v = c.get(URL, headers=AUTH).json()
    assert v["record"] is None and v["next"] == "candidates" and set(v["steps"].values()) == {"not_started"}
    assert c.post(f"{URL}/candidates").status_code == 401
    assert c.post(f"{URL}/select", headers=AUTH).status_code == 409  # candidates first
    assert c.post(f"{URL}/bake", headers=AUTH).status_code == 404

    v = step(c, "candidates")
    rec = v["record"]
    assert len(rec["candidates"]) == 12 and v["next"] == "select"
    keeper = load_bundle(root).identities[("keeper", 1)][0]
    calls = [req for req, _ in darkroom.calls]
    assert {r.prompt for r in calls} == {keeper.prompt} and all(r.loras == () for r in calls)
    assert {r.model for r in calls} == {"sdxl/base.safetensors"}
    assert calls[0].seed == candidate_seed(PID, keeper, 1) and darkroom.render_asks == [("sdxl/base.safetensors", 0)]
    img = c.get(f"{URL}/candidates/3", headers=AUTH)
    assert hashlib.sha256(img.content).hexdigest() == rec["candidates"][2]["sha256"]
    assert c.post(f"{URL}/candidates", headers=AUTH).status_code == 409  # done: never again

    v = step(c, "select")
    sel = v["record"]["selection"]
    assert len(sel["train"]) == 6 and len(sel["held_out"]) == 3 and not set(sel["train"]) & set(sel["held_out"])
    scan = next(b for k, b in sib["curator"].calls if k == "scan")
    assert scan["faces"]["enabled"] and scan["faces"]["mivolo"]
    assert sel["train_export"] == f"mint-{PID}-keeper-v1" and sel["proof_export"] == f"mint-{PID}-keeper-v1-proof"
    proof_dir = exports / sel["proof_export"]
    assert (proof_dir / "manifest.jsonl").read_text() == (exports / sel["train_export"] / "manifest.jsonl").read_text()
    assert sorted(p.name for p in (proof_dir / "references").glob("*.png")) == sorted(sel["held_out"])

    v = step(c, "caption")
    txt = sorted((exports / sel["train_export"]).glob("*.txt"))
    assert len(txt) == 6 and all(t.read_text() == "kpr_keeper, grey beard, coat\n" for t in txt)
    assert sib["lens"].calls[0][1] == {"target_style": "photo", "target_backend": "sdxl", "trigger_word": ""}
    assert sorted(sib["lens"].calls[0][0]) == sorted(sel["train"])  # never a held-out image

    v = step(c, "train")
    lora = v["record"]["lora"]
    assert lora["name"] == f"mint/mint-{PID}-keeper-v1.safetensors" and (loras / lora["name"]).is_file()
    config = next(b for k, b in sib["forge"].calls if k == "config")
    assert config == {"export_dir": sel["train_export"], "trainer": "kohya", "trigger": "kpr_keeper",
                      "output_name": f"mint-{PID}-keeper-v1", "collect_captions": False, "dry_run": False}  # fmt: skip
    assert v["record"]["runs"][-1]["sibling"]["forge_run"] == "forge-1"

    v = step(c, "evaluate")
    ev = v["record"]["evaluation"]
    assert ev["passed"] and ev["score"] == 0.72 and ev["metric"] == "identity"
    body = sib["proof"].bodies[0]
    assert body["export"] == sel["proof_export"] and body["lora"] == lora["name"]
    assert body["base_checkpoint"] == "sdxl/base.safetensors" and body["prompt"].startswith("kpr_keeper, ")
    assert len(body["seeds"]) == 2

    before = (root / "identities" / "keeper-v1.yaml").read_text()
    v = step(c, "pin")
    assert v["record"]["pinned"]["identity_version"] == 2 and v["next"] is None
    assert (root / "identities" / "keeper-v1.yaml").read_text() == before  # approved files never change
    b = load_bundle(root)
    v2 = b.identities[("keeper", 2)][0]
    assert v2.status == "draft" and v2.lora is not None and v2.lora.name == lora["name"]
    assert v2.lora.trigger_words == ("kpr_keeper",) and v2.proof_run == ev["proof_run"]
    assert v2.proof_export == sel["proof_export"] and v2.prompt == keeper.prompt and v2.check_metric == "identity"
    assert all(s == "done" for s in v["steps"].values())

    review = f"/projects/{PID}/files/identity/keeper/2/review"
    r = c.post(review, json={"decision": "approve", "by": "mod"}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"


def test_a_lora_is_approved_only_as_a_passing_training_run_pinned_it(world):
    tmp_path, root, exports, loras = world
    c, _sib, _ = make(world)
    doc = yaml.safe_load((root / "identities" / "keeper-v1.yaml").read_text())
    for k in ("status", "approved_by", "approved_at", "guard", "version"):
        doc.pop(k, None)
    doc |= {"lora": {"name": "mint/handmade.safetensors"}, "proof_run": "run-x", "proof_export": "e"}
    r = c.post(f"/projects/{PID}/files/identity/keeper/3", json={"doc": doc}, headers=AUTH)
    assert r.status_code == 200, r.text
    r = c.post(f"/projects/{PID}/files/identity/keeper/3/review", json={"decision": "approve", "by": "m"}, headers=AUTH)
    assert r.status_code == 409 and "no passing training run pinned" in r.json()["detail"]


def test_only_the_passing_run_that_pinned_a_lora_vouches_for_it(world):
    _, root, _, _ = world
    make(world, upto=len(STEPS))
    rec = TrainingStore(world[0] / "training").all()[0]
    v2 = load_bundle(root).identities[("keeper", 2)][0]
    assert vouches([rec], PID, v2) is None and vouches([], PID, v2) is not None
    assert vouches([], PID, v2.model_copy(update={"lora": None})) is None  # no LoRA: nothing to vouch for
    assert vouches([rec], "another-project", v2) is not None
    for change in (
        {"id": "lamp"},
        {"version": 3},
        {"lora": v2.lora.model_copy(update={"name": "mint/other.safetensors"})},
        {"proof_run": "other"},
        {"proof_export": "other"},
    ):
        assert vouches([rec], PID, v2.model_copy(update=change)) is not None, change
    failed = rec.evaluation.model_copy(update={"passed": False})
    for change in ({"pinned": None}, {"evaluation": None}, {"evaluation": failed}):
        assert vouches([rec.model_copy(update=change)], PID, v2) is not None, change


# -- must never happen ------------------------------------------------------------------------------------


def _record(**runs: str) -> TrainingRecord:
    r = TrainingRecord(project=PID, identity="keeper", identity_version=1, identity_hash="0x" + "0" * 64,
                       metric="identity")  # fmt: skip
    out = []
    for i, (s, status) in enumerate(runs.items()):
        out.append(StepRun(step=s, job=f"{i:016x}", status=status, started_at="2026-11-18T00:00:00Z"))  # type: ignore[arg-type]
    return r.model_copy(update={"runs": tuple(out)})


def test_a_step_waits_for_the_one_before():
    assert refusal(None, "candidates", set()) is None
    assert "waits for candidates" in refusal(None, "select", set())  # type: ignore[operator]
    r = _record(candidates="done", select="failed")
    assert refusal(r, "select", set()) is None  # a failed step may run again
    assert "waits for select" in refusal(r, "caption", set())  # type: ignore[operator]
    assert "is done" in refusal(r, "candidates", set())  # type: ignore[operator]
    running = _record(candidates="done", select="running")
    live = {running.runs[-1].job}
    assert "one step at a time" in refusal(running, "select", live)  # type: ignore[operator]
    assert "one step at a time" in refusal(running, "caption", live)  # type: ignore[operator]
    # a restart: the running job isn't this process's, so it reads as failed and may run again
    assert step_state(running, set())["select"] == "failed" and refusal(running, "select", set()) is None
    for i, s in enumerate(STEPS[1:], 1):
        done = _record(**dict.fromkeys(STEPS[: i - 1], "done"))
        assert refusal(done, s, set()) is not None


def test_a_step_waits_for_the_one_before_over_http(world):
    c, _sib, _ = make(world)
    for s in STEPS[1:]:
        r = c.post(f"{URL}/{s}", headers=AUTH)
        assert r.status_code == 409 and "waits for" in r.json()["detail"]
    step(c, "candidates")
    for s in STEPS[2:]:
        assert c.post(f"{URL}/{s}", headers=AUTH).status_code == 409


def test_a_held_out_reference_never_reaches_training(world, tmp_path):
    ranked = [f"c{i:02d}.png" for i in range(12)]
    train, held = split_held_out(ranked, 6, 3)
    assert len(train) == 6 and len(held) == 3 and not set(train) & set(held)
    assert set(train) | set(held) == set(ranked[:9])
    with pytest.raises(TrainingError, match="need more"):
        split_held_out(ranked[:8], 6, 3)

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "x.png").write_bytes(png(8, 8, (1, 2, 3)))
    (b / "y.png").write_bytes(png(8, 8, (1, 2, 3)))  # the same image under another name
    with pytest.raises(TrainingError, match="held-out references are training images"):
        check_held_out(a, b)
    with pytest.raises(TrainingError, match="held-out references are missing"):
        check_held_out(a, tmp_path / "none")
    with pytest.raises(TrainingError, match="training images are missing"):
        check_held_out(tmp_path / "none", b)

    _, _, exports, _ = world
    c, sib, _ = make(world, curator=FakeCurator(exports, overlap=True))
    step(c, "candidates")
    v = step(c, "select", expect="failed")
    assert "held-out references are training images" in v["record"]["runs"][-1]["error"]
    assert v["record"]["selection"] is None
    assert c.post(f"{URL}/caption", headers=AUTH).status_code == 409


def test_pin_needs_a_passing_proof_run(world):
    passing = {"verdict": {"passed": True, "pending": False}, "aggregate": {"means": {"identity": 0.7}}}
    assert judge(passing, "identity", None)[0] is True
    assert judge(passing, "identity", 0.75)[0] is False
    assert judge({**passing, "verdict": {"passed": False}}, "identity", None)[0] is False
    assert judge({**passing, "verdict": {"passed": True, "pending": True}}, "identity", None)[0] is False
    waiting = judge({**passing, "verdict": {"passed": False, "pending": True}}, "identity", None)
    assert waiting[0] is False and any("person's ratings" in r for r in waiting[4])
    assert judge({**passing, "aggregate": {"means": {"identity": None}}}, "identity", None)[0] is False
    likeness = {"verdict": {"passed": True}, "aggregate": {"means": {"likeness": 0.9}}}
    assert judge(likeness, "likeness", None)[0] is False  # likeness has no weight in proof's verdict
    assert judge(likeness, "likeness", 0.8)[0] is True

    tmp_path, root, exports, loras = world
    proof = FakeProof(loras, pending=True)
    c, _sib, _ = make(world, upto=-1, proof=proof)
    v = step(c, "pin", expect="failed")
    assert "doesn't pass" in v["record"]["runs"][-1]["error"] and v["record"]["pinned"] is None
    assert ("keeper", 2) not in load_bundle(root).identities
    proof.pending, proof.other_lora = False, True  # a person rated the borderline images; but another LoRA
    v = step(c, "pin", expect="failed")
    assert "another LoRA" in v["record"]["runs"][-1]["error"]
    proof.other_lora = False
    real = proof.manifest
    for change, error in (
        (lambda m: m | {"run_id": "another"}, "manifest is for run 'another'"),
        (lambda m: m | {"loras": [m["loras"][0] | {"name": "mint/other.safetensors"}]}, "another LoRA"),
        (lambda m: m | {"loras": [*m["loras"], {"name": "x", "sha256": "0" * 64}]}, "another LoRA"),
    ):
        proof.manifest = lambda run_id, change=change: change(real(run_id))
        v = step(c, "pin", expect="failed")
        assert error in v["record"]["runs"][-1]["error"]
    proof.manifest = real
    v = step(c, "pin")
    assert v["record"]["pinned"]["identity_version"] == 2


def test_select_drops_the_images_curator_refused(world):
    _, _, exports, _ = world
    refused = {"keeper-v1-01.png", "keeper-v1-02.png"}  # the closest to the identity: ranked first if kept
    c, _sib, _ = make(world, upto=2, curator=FakeCurator(exports, refuse=tuple(refused)))
    sel = c.get(URL, headers=AUTH).json()["record"]["selection"]
    assert sel["kept"] == 10 and not refused & {*sel["train"], *sel["held_out"]}


def test_select_refuses_an_image_curator_kept_from_an_earlier_training(world):
    _, _, exports, _ = world
    curator = FakeCurator(exports)
    curator.files["keeper-v1-01.png"] = b"an older render"
    c, _sib, _ = make(world, upto=1, curator=curator)
    v = step(c, "select", expect="failed")
    assert "another image as keeper-v1-01.png" in v["record"]["runs"][-1]["error"]
    assert v["record"]["selection"] is None


# -- each step ----------------------------------------------------------------------------------------------


def test_candidates_retry_safety_rejections_and_resume_after_an_error(world):
    darkroom = Stub("rejected", "ok", "error")
    c, _sib, _ = make(world, darkroom=darkroom)
    v = step(c, "candidates", expect="failed")
    rec = v["record"]
    assert [x["outcome"] for x in rec["candidates"][0]["attempts"]] == ["safety_rejected", "ok"]
    assert [f["n"] for f in rec["failed"]] == [2] and rec["failed"][0]["final"] is False
    assert len(rec["candidates"]) == 11
    asked = len(darkroom.calls)
    v = step(c, "candidates")  # resumes: only number 2 is rendered again
    assert len(v["record"]["candidates"]) == 12 and v["record"]["failed"] == []
    assert len(darkroom.calls) == asked + 1
    keeper = load_bundle(world[1]).identities[("keeper", 1)][0]
    assert candidate_request(keeper, 5).prompt == keeper.prompt  # the reviewed text, nothing else
    assert [r["status"] for r in v["record"]["runs"]] == ["failed", "done"]


def test_likeness_identities_stop_at_select(tmp_path):
    root = tmp_path / "projects" / PID
    shutil.copytree(REPO / "projects" / PID, root)
    keeper_with_training(root, check_metric="likeness")
    approve(root)
    (tmp_path / "exports").mkdir()
    (tmp_path / "loras").mkdir()
    c, sib, _ = make((tmp_path, root, tmp_path / "exports", tmp_path / "loras"))
    step(c, "candidates")
    v = step(c, "select", expect="failed")
    assert "curator can select by consistency only for a face" in v["record"]["runs"][-1]["error"]
    assert sib["curator"].calls == []


def test_train_needs_forge_training_and_follows_a_run_already_started(world):
    tmp_path, root, exports, loras = world
    forge = FakeForge(exports, enabled=False)
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert "trusted GPU host" in v["record"]["runs"][-1]["error"] and forge.calls == []
    forge.enabled, forge.end = True, "failed"
    v = step(c, "train", expect="failed")
    assert v["record"]["runs"][-1]["sibling"]["forge_run"] == "forge-1"
    forge.end = "succeeded"
    forge.runs["forge-1"]["status"] = "running"  # still training in forge, say, when mint gave up
    forge.polls = 0
    v = step(c, "train")
    assert [k for k, _ in forge.calls].count("run") == 1  # followed, not started twice
    assert v["record"]["lora"]["forge_run"] == "forge-1"


def test_a_run_whose_start_answer_was_lost_is_followed_not_started_again(world):
    _, _, exports, loras = world
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.lose_answer = True  # forge started forge-1; mint never heard back, so recorded no run id
    v = step(c, "train", expect="failed")
    assert "forge_run" not in v["record"]["runs"][-1]["sibling"] and list(forge.runs) == ["forge-1"]
    v = step(c, "train")
    assert list(forge.runs) == ["forge-1"]  # the retry got forge-1 back rather than training twice
    assert v["record"]["lora"]["forge_run"] == "forge-1"


def test_a_run_whose_start_answer_was_lost_is_checked_by_the_config_it_was_started_with(world):
    _, _, exports, _ = world
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.lose_answer = True
    first = step(c, "train", expect="failed")["record"]["runs"][-1]["sibling"]
    v = step(c, "train")
    assert [k for k, _ in forge.calls].count("config") == 1  # the started run's files aren't written over
    second = v["record"]["runs"][-1]["sibling"]
    assert second == first | {"forge_run": "forge-1"}  # and a third try could check it too


def test_train_refuses_a_run_that_doesnt_name_its_export(world):
    _, _, exports, loras = world
    forge = FakeForge(exports)
    forge.omit_export = True
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert "trained export None" in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None


@pytest.mark.parametrize("report", ["lora", "legacy"])
def test_train_refuses_a_lora_a_symlink_leads_out_of_the_export(world, report, tmp_path_factory):
    _, _, exports, loras = world
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    c, sib, _ = make(world, upto=3, forge=FakeForge(exports, report=report))
    train_export = c.get(URL, headers=AUTH).json()["record"]["selection"]["train_export"]
    sub = "output" if report == "legacy" else "elsewhere"
    (exports / train_export / "forge" / "kohya").mkdir(parents=True, exist_ok=True)
    (exports / train_export / "forge" / "kohya" / sub).symlink_to(elsewhere, target_is_directory=True)
    v = step(c, "train", expect="failed")
    assert "leads outside the export" in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None
    assert not list(loras.rglob("*.safetensors"))


@pytest.mark.parametrize(
    ("report", "write", "error"),
    [
        ("lora", False, "trained no LoRA: the trainer exited 0"),
        ("legacy", False, "left no mint-"),
        ("bad_sha", True, "hashes differently"),
        ("no_sha", True, "without a sha256 to check it by (None)"),
        ("short_sha", True, "without a sha256 to check it by"),
    ],
)
def test_train_refuses_a_lora_forge_does_not_vouch_for(world, report, write, error):
    _, _, exports, loras = world
    c, _sib, _ = make(world, upto=3, forge=FakeForge(exports, write=write, report=report))
    v = step(c, "train", expect="failed")
    assert error in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None
    assert not list(loras.rglob("*.safetensors"))


@pytest.mark.parametrize("report", ["lora", "legacy"])
@pytest.mark.parametrize(
    ("intrude", "error"),
    [
        ({"output_name": "someone-elses"}, "ran a config for output 'someone-elses'"),
        ({"trigger": "someone_else"}, "ran a config with trigger ['someone_else']"),
    ],
)
def test_train_refuses_a_run_of_another_config_for_the_export(world, report, intrude, error):
    """Another /config for the export landed between mint's and its /run: forge ran that one, not the one
    mint recorded, whether or not this forge reports its LoRA."""
    _, _, exports, loras = world
    forge = FakeForge(exports, report=report)
    forge.intrude = intrude
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert error in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None
    assert not list(loras.rglob("*.safetensors"))


def test_train_refuses_a_run_on_another_base_model(world):
    _, root, exports, loras = world
    keeper_with_training(root, training=TRAINING | {"base_model": "sdxl-base-1.0"})
    approve(root)
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.intrude = {"base_model": "someone-elses-model"}
    v = step(c, "train", expect="failed")
    assert "trained on 'someone-elses-model', not 'sdxl-base-1.0'" in v["record"]["runs"][-1]["error"]
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))
    assert next(b for k, b in forge.calls if k == "config")["base_model"] == "sdxl-base-1.0"


@pytest.mark.parametrize("report", ["lora", "legacy"])
def test_train_refuses_another_base_model_when_the_identity_sets_none(world, report):
    """With no base_model of its own the identity trains on forge's default, as forge's /config answered
    it: a run on any other base model is refused too."""
    _, _, exports, loras = world
    forge = FakeForge(exports, report=report)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.intrude = {"base_model": "someone-elses-model"}
    v = step(c, "train", expect="failed")
    run = v["record"]["runs"][-1]
    assert "trained on 'someone-elses-model', not 'forge-default.safetensors'" in run["error"]
    assert run["sibling"]["forge_base_model"] == "forge-default.safetensors"
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))
    assert "base_model" not in next(b for k, b in forge.calls if k == "config")


def test_train_accepts_a_run_of_the_base_model_it_asked_for(world):
    _, root, exports, loras = world
    keeper_with_training(root, training=TRAINING | {"base_model": "sdxl-base-1.0"})
    approve(root)
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train")
    assert v["record"]["lora"] is not None
    assert v["record"]["runs"][-1]["sibling"]["forge_base_model"] == "sdxl-base-1.0"
    assert next(b for k, b in forge.calls if k == "config")["base_model"] == "sdxl-base-1.0"


def test_train_refuses_a_config_forge_wrote_for_another_base_model(world):
    _, root, exports, loras = world
    keeper_with_training(root, training=TRAINING | {"base_model": "sdxl-base-1.0"})
    approve(root)
    forge = FakeForge(exports)
    forge.base_model = "forge-default.safetensors"
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert "base model 'forge-default.safetensors', not 'sdxl-base-1.0'" in v["record"]["runs"][-1]["error"]
    assert "run" not in [k for k, _ in forge.calls] and v["record"]["lora"] is None


@pytest.mark.parametrize("report", ["lora", "legacy"])
def test_train_refuses_a_run_of_a_config_that_differs_only_where_mint_reads_nothing(world, report):
    """Another /config with the same output_name, base model and trigger, but its own learning rate: the
    files forge ran aren't the ones its answer to mint showed."""
    _, _, exports, loras = world
    forge = FakeForge(exports, report=report)
    forge.intrude = {"learning_rate": "0.5"}
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert "ran a config.toml other than the one mint's /config wrote" in v["record"]["runs"][-1]["error"]
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))


def test_train_refuses_a_config_swapped_for_the_run_and_put_back(world):
    _, _, exports, loras = world
    forge = FakeForge(exports)
    forge.intrude = {"learning_rate": "0.5"}
    start = forge.run

    def run_then_restore(body, idempotency_key=None):
        state = start(body, idempotency_key)
        forge._forge(next(b for k, b in forge.calls if k == "config"))
        return state

    forge.run = run_then_restore
    c, _sib, _ = make(world, upto=3, forge=forge)
    v = step(c, "train", expect="failed")
    assert "was launched with a config.toml other than mint's" in v["record"]["runs"][-1]["error"]
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))


@pytest.mark.parametrize("name", ["config.toml", "dataset.toml"])
def test_train_refuses_a_forged_file_a_symlink_leads_out_of_the_export(world, tmp_path_factory, name):
    _, _, exports, loras = world
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    real = forge._forge

    def forge_then_link(body):
        files = real(body)
        f = exports / body["export_dir"] / "forge" / "kohya" / name
        elsewhere = tmp_path_factory.mktemp("elsewhere") / name
        shutil.copyfile(f, elsewhere)  # the same bytes, so only the containment check can refuse it
        f.unlink()
        f.symlink_to(elsewhere)
        return files

    forge._forge = forge_then_link
    v = step(c, "train", expect="failed")
    assert f"{name} leads outside the export" in v["record"]["runs"][-1]["error"]
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))


def test_train_reads_the_forged_config_as_utf8_whatever_the_locale(world, monkeypatch):
    """A base model named outside ASCII, on a host whose default encoding isn't UTF-8 (cp1252, say)."""
    _, root, exports, loras = world
    keeper_with_training(root, training=TRAINING | {"base_model": "modèles/sdxl-base-1.0"})
    approve(root)
    c, _sib, _ = make(world, upto=3)
    real = Path.read_text

    def locale_default(self, encoding=None, errors=None, **kw):
        return real(self, encoding=encoding or "cp1252", errors=errors, **kw)

    monkeypatch.setattr(Path, "read_text", locale_default)
    assert step(c, "train")["record"]["lora"] is not None


def test_train_starts_no_second_run_beside_one_it_cant_check(world):
    """An earlier try (from before mint recorded the base model) started a run that is still training:
    it isn't adopted, and no second run starts beside it."""
    _, _, exports, loras = world
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.end = "failed"
    step(c, "train", expect="failed")
    store = training.TrainingStore(world[0] / "training")
    r = store.all()[0]
    last = r.runs[-1]
    legacy = {k: v for k, v in last.sibling.items() if k == "forge_run"}  # only the run id, as an older try kept
    store.save(r.model_copy(update={"runs": (*r.runs[:-1], last.model_copy(update={"sibling": legacy}))}))
    forge.runs["forge-1"]["status"] = "running"
    forge.polls = -100  # it keeps running
    v = step(c, "train", expect="failed")
    assert "forge-1 an earlier try started is still running" in v["record"]["runs"][-1]["error"]
    assert [k for k, _ in forge.calls].count("run") == 1 and list(forge.runs) == ["forge-1"]


def test_train_refuses_an_export_a_symlink_leads_off_the_volume(world, tmp_path_factory):
    """The export directory itself replaced by a symlink to somewhere else: mint never trains from, or takes a
    LoRA out of, a directory off the shared exports volume."""
    _, _, exports, loras = world
    c, _sib, _ = make(world, upto=3)
    train_export = c.get(URL, headers=AUTH).json()["record"]["selection"]["train_export"]
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "export"
    shutil.move(exports / train_export, elsewhere)
    (exports / train_export).symlink_to(elsewhere, target_is_directory=True)
    v = step(c, "train", expect="failed")
    assert "not under the shared exports directory" in v["record"]["runs"][-1]["error"]
    assert v["record"]["lora"] is None and not list(loras.rglob("*.safetensors"))


def _ctx(exports: Path) -> Any:
    return type("Ctx", (), {"exports_dir": exports})()


@pytest.mark.parametrize("name", ["/etc", "../outside", "a/../../outside", ".", "", "mint-x\x00", "a\x00/../b"])
def test_an_export_outside_the_exports_volume_is_refused(tmp_path, name):
    with pytest.raises(TrainingError, match="exports directory"):
        training._export_dir(_ctx(tmp_path), name)
    assert training._export_dir(_ctx(tmp_path), "mint-x") == (tmp_path / "mint-x").resolve()


@pytest.mark.parametrize("lora", ["forge/kohya/output/x.safetensors", ["x"], 1])
def test_a_lora_forge_reports_as_no_object_is_refused(tmp_path, lora):
    forged = tmp_path / "mint-x" / "forge" / "kohya"
    forged.mkdir(parents=True)
    (forged / "config.toml").write_text('output_name = "x"\n')
    (forged / "dataset.toml").write_text('[[datasets]]\n[[datasets.subsets]]\nclass_tokens = "t"\n')
    config = {"export_dir": "mint-x", "output_name": "x", "trigger": "t"}
    with pytest.raises(TrainingError, match="not an object"):
        training._forge_lora(
            _ctx(tmp_path), config, "forge-1", {"export_dir": "mint-x", "lora": lora}, base_model="b", hashes={}
        )


def test_a_bad_lora_copy_never_reaches_the_published_path(world, monkeypatch):
    _, _, exports, loras = world
    c, _sib, _ = make(world, upto=3)
    real = shutil.copyfile

    def truncated(src, dst, *a, **kw):
        real(src, dst, *a, **kw)
        Path(dst).write_bytes(Path(dst).read_bytes()[:-1])  # the disk filled mid-copy, say
        return dst

    monkeypatch.setattr(shutil, "copyfile", truncated)
    v = step(c, "train", expect="failed")
    assert "differs from forge's" in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None
    assert [p.name for p in loras.rglob("*") if p.is_file()] == []


def test_a_copy_that_fails_partway_leaves_no_part_file(world, monkeypatch):
    _, _, exports, loras = world
    c, _sib, _ = make(world, upto=3)

    def disk_full(src, dst, *a, **kw):
        Path(dst).write_bytes(Path(src).read_bytes()[:3])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", disk_full)
    v = step(c, "train", expect="failed")
    assert "No space left" in v["record"]["runs"][-1]["error"] and v["record"]["lora"] is None
    assert [p.name for p in loras.rglob("*") if p.is_file()] == []


def test_train_still_works_with_a_forge_that_reports_no_lora_field(world):
    _, _, exports, loras = world
    c, _sib, _ = make(world, upto=3, forge=FakeForge(exports, report="legacy"))
    lora = step(c, "train")["record"]["lora"]
    assert (loras / lora["name"]).read_bytes() == b"lora weights forge-1"


def test_caption_refuses_an_image_lens_left_out(world):
    _, _, exports, _ = world
    c, sib, _ = make(world, upto=2)
    sib["lens"].miss = c.get(URL, headers=AUTH).json()["record"]["selection"]["train"][0]
    v = step(c, "caption", expect="failed")
    assert "lens didn't caption" in v["record"]["runs"][-1]["error"]


def test_caption_refuses_an_export_with_an_image_missing(world):
    _, _, exports, _ = world
    c, sib, _ = make(world, upto=2)
    export = exports / c.get(URL, headers=AUTH).json()["record"]["selection"]["train_export"]
    next(f for f in export.iterdir() if f.suffix == ".png").unlink()
    v = step(c, "caption", expect="failed")
    assert "the training export has" in v["record"]["runs"][-1]["error"] and sib["lens"].calls == []


@pytest.mark.parametrize("ran", ["/data/out/mint-y", "/data/out/mint-x/forge", "", None])
def test_a_forge_run_of_another_export_is_refused(tmp_path, ran):
    config = {"export_dir": "mint-x", "output_name": "x", "trigger": "t"}
    with pytest.raises(TrainingError, match="trained export"):
        training._forge_lora(_ctx(tmp_path), config, "forge-1", {"export_dir": ran}, base_model="b", hashes={})


def test_refusals_before_anything_runs(world):
    tmp_path, root, exports, loras = world
    siblings: list[Any] = []

    inputs = set(tmp_path.rglob("*"))  # the project files the fixture wrote

    def nothing_ran(*darkrooms: Stub) -> None:
        """No record, file or directory made (anywhere: the training and drafts directories of every app,
        the exports, the LoRAs), no image generated (darkroom may be asked whether it can render: the
        refusal below is its answer), no sibling called."""
        written = sorted(set(tmp_path.rglob("*")) - inputs)
        assert written == [] and list(exports.iterdir()) == [] and list(loras.iterdir()) == []
        assert all(d.calls == [] for d in darkrooms)  # Stub.calls: each generate(), so each render
        assert all(s.calls == [] for s in siblings)

    c, sib, darkroom = make(world)
    siblings += sib.values()
    lamp = f"/projects/{PID}/identities/lamp/1/training/candidates"
    assert c.post(lamp, headers=AUTH).status_code == 409  # a viewpoint
    nothing_ran(darkroom)
    assert c.post(f"/projects/{PID}/identities/keeper/9/training/candidates", headers=AUTH).status_code == 404
    nothing_ran(darkroom)
    bare = Stub()
    unconfigured = TestClient(create_app(
        Settings(projects_dir=root.parent, moderator_token=TOKEN, training_dir=tmp_path / "t2",
                 drafts_dir=tmp_path / "d2"),
        darkroom=bare, probe_fn=lambda url: False,
    ))  # fmt: skip
    assert unconfigured.get("/health").json()["capabilities"]["identity_training"] is False
    r = unconfigured.post(f"{URL}/candidates", headers=AUTH)
    assert r.status_code == 503 and "ARGUS_MINT_CURATOR_URL" in r.json()["detail"]
    nothing_ran(darkroom, bare)
    refused = Stub(render=["no workflow"])
    c2, sib2, _ = make(world, darkroom=refused, training_dir=tmp_path / "t3")
    siblings += sib2.values()
    assert c2.post(f"{URL}/candidates", headers=AUTH).status_code == 409
    assert refused.render_asks  # the 409 is darkroom's answer to whether it can render, before any render
    nothing_ran(darkroom, bare, refused)


def test_the_record_is_kept_and_a_changed_file_is_refused(world):
    tmp_path, root, exports, loras = world
    c, _sib, _ = make(world)
    step(c, "candidates")
    store = TrainingStore(tmp_path / "training")
    r = store.load(PID, "keeper", 1)
    assert r is not None and r.runs[0].inputs["count"] == 12 and r.runs[0].outputs["rendered"] == 12
    keeper = load_bundle(root).identities[("keeper", 1)][0]
    with pytest.raises(TrainingError, match="another file"):
        store.start(PID, keeper.model_copy(update={"prompt": "someone else"}))


def test_ranking_prefers_the_closest_face():
    scan = {"results": [
        {"rel_path": "a.png", "score": 0.9, "faces": [{"primary": True, "reference_distance": 0.3}]},
        {"rel_path": "b.png", "score": 0.5, "faces": [{"primary": True, "reference_distance": 0.1}]},
        {"rel_path": "c.png", "score": 0.7, "faces": [{"primary": True, "cluster_distance": 0.2}]},
        {"rel_path": "d.png", "score": 0.9, "faces": []},
    ]}  # fmt: skip
    assert rank_kept(scan, ["a.png", "b.png", "c.png", "d.png"]) == ["b.png", "c.png", "a.png", "d.png"]


# -- the HTTP clients send what each sibling's server takes ----------------------------------------------


def _mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_clients_speak_each_siblings_routes():
    seen: list[tuple[str, str, bytes]] = []
    seen_raw: list[str] = []
    keys: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.read()))
        seen_raw.append(str(request.url))
        keys.append(request.headers)
        if request.url.path == "/run/stream":
            body = b'{"run_id":"r","type":"start","total":2}\n{"run_id":"r","type":"complete","report":{}}\n'
            return httpx.Response(200, content=body, headers={"content-type": "application/x-ndjson"})
        if request.url.path == "/run/gone":
            return httpx.Response(404, json={"detail": "no such run"})
        if request.url.path == "/scan/folder":
            return httpx.Response(409, json={"detail": "a scan is already running"})
        return httpx.Response(200, json={"ok": True})

    cur = CuratorClient("http://curator:8101/", client=_mock(handler))
    cur.upload("mint/p/k-v1", [("a.png", b"x")])
    assert seen[-1][:2] == ("POST", "/upload") and b'name="folder"' in seen[-1][2] and b'name="files"' in seen[-1][2]
    with pytest.raises(Exception, match="409 a scan is already running"):
        cur.scan({"folder": "f"})
    cur.select("s1", {"face_source": {}})
    assert seen[-1][:2] == ("POST", "/scan/s1/select")
    cur.select("../export", {"face_source": {}})
    assert seen[-1][0] == "POST" and "%2F" in seen_raw[-1]
    cur.export({"scan_id": "s1", "selection": ["a.png"], "dest": "d"})
    assert seen[-1][:2] == ("POST", "/export") and json.loads(seen[-1][2])["selection"] == ["a.png"]

    LensClient("http://lens:8100", client=_mock(handler)).caption_batch([("a.png", b"x")], {"target_style": "photo"})
    assert seen[-1][:2] == ("POST", "/caption/batch") and b'name="target_style"' in seen[-1][2]

    forge = ForgeClient("http://forge:8103", client=_mock(handler))
    forge.health()
    forge.config({"export_dir": "e", "trainer": "kohya"})
    forge.run({"export_dir": "e", "trainer": "kohya"})
    assert "idempotency-key" not in keys[-1]
    assert [s[:2] for s in seen[-3:]] == [("GET", "/health"), ("POST", "/config"), ("POST", "/run")]
    forge.run({"export_dir": "e", "trainer": "kohya"}, idempotency_key="k1")
    assert keys[-1]["idempotency-key"] == "k1"
    assert forge.status("gone") is None

    proof = ProofClient("http://proof:8104", client=_mock(handler))
    assert proof.run({"lora": "l", "base_checkpoint": "c"})["type"] == "complete"
    proof.report("r1")
    proof.manifest("r1")
    assert [s[:2] for s in seen[-3:]] == [
        ("POST", "/run/stream"),
        ("GET", "/report/r1"),
        ("GET", "/report/r1/manifest"),
    ]


def test_each_sibling_is_sent_its_own_token_and_no_other(monkeypatch):
    """lens ADR 0020, cortex ADR-0012 (smk762/argus-mint#118): lens gets lens's token, and curator, forge
    and proof (smk762/argus-mint#132) their suite-wide ones when set."""
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization")))
        if request.url.path == "/run/stream":
            return httpx.Response(200, content=b'{"type":"complete","report":{}}\n')
        return httpx.Response(200, json={"results": {}, "errors": {}})

    def call_all() -> None:
        LensClient("https://lens:8100", client=_mock(handler)).caption_batch([("a.png", b"x")], {})
        CuratorClient("https://curator:8101", client=_mock(handler)).export({})
        forge = ForgeClient("https://forge:8103", client=_mock(handler))
        forge.run({}, idempotency_key="k1")
        forge.status("r1")
        proof = ProofClient("https://proof:8104", client=_mock(handler))
        proof.run({})
        proof.score([("a.png", b"x")], {})

    for var in (
        "ARGUS_MINT_LENS_TOKEN",
        "LENS_API_TOKEN",
        "ARGUS_LENS_API_TOKEN",
        "ARGUS_CURATOR_API_TOKEN",
        "ARGUS_FORGE_API_TOKEN",
        "ARGUS_MINT_PROOF_API_TOKEN",
        "ARGUS_PROOF_API_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)
    call_all()
    assert all(auth is None for _, auth in seen)
    seen.clear()
    monkeypatch.setenv("ARGUS_MINT_LENS_TOKEN", "s3cret")
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", "cur-tok")
    monkeypatch.setenv("ARGUS_FORGE_API_TOKEN", "forge-tok")
    monkeypatch.setenv("ARGUS_PROOF_API_TOKEN", "proof-tok")
    call_all()
    assert seen == [
        ("lens", "Bearer s3cret"),
        ("curator", "Bearer cur-tok"),
        ("forge", "Bearer forge-tok"),
        ("forge", "Bearer forge-tok"),
        ("proof", "Bearer proof-tok"),
        ("proof", "Bearer proof-tok"),
    ]
    assert "s3cret" not in repr(LensClient("https://lens:8100"))
    monkeypatch.setenv("ARGUS_MINT_PROOF_API_TOKEN", "mints-own")
    assert ProofClient("https://proof:8104")._auth == {"Authorization": "Bearer mints-own"}


@pytest.mark.parametrize("cls", [LensClient, CuratorClient, ForgeClient, ProofClient])
def test_a_token_is_not_sent_over_plain_http_off_loopback(cls, monkeypatch):
    """cortex's peer_auth_headers: plain http to a host neither loopback nor in ARGUS_PLAIN_HTTP_KEY_HOSTS gets no
    token; loopback and a listed host do."""
    monkeypatch.setenv("ARGUS_MINT_LENS_TOKEN", "t")
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", "t")
    monkeypatch.setenv("ARGUS_FORGE_API_TOKEN", "t")
    monkeypatch.setenv("ARGUS_PROOF_API_TOKEN", "t")
    assert cls("http://sibling.lan:8100")._auth == {}
    assert cls("http://127.0.0.1:8100")._auth == {"Authorization": "Bearer t"}
    assert cls("https://sibling.lan:8100")._auth == {"Authorization": "Bearer t"}
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "sibling.lan:8100")
    assert cls("http://sibling.lan:8100")._auth == {"Authorization": "Bearer t"}


@pytest.mark.parametrize(
    ("status", "token", "url", "says"),
    [
        (401, "", "https://lens:8100", "is not set"),
        (401, "s3cret", "https://lens:8100", "was refused"),
        (401, "s3cret", "http://lens:8100", "was not sent: the lens URL is plain http"),
        (503, "s3cret", "https://lens:8100", "no API token of its own"),
    ],
)
def test_a_lens_auth_refusal_says_which_and_never_echoes_the_token(status, token, url, says, monkeypatch):
    for var in ("ARGUS_MINT_LENS_TOKEN", "LENS_API_TOKEN", "ARGUS_LENS_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    if token:
        monkeypatch.setenv("LENS_API_TOKEN", token)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": f"bad token {request.headers.get('authorization')}"})

    with pytest.raises(TrainingClientError) as refused:
        LensClient(url, client=_mock(handler)).caption_batch([("a.png", b"x")], {})
    assert refused.value.status == status and says in str(refused.value)
    assert "s3cret" not in str(refused.value)


@pytest.mark.parametrize("call", ["score", "run"])
@pytest.mark.parametrize(
    ("status", "token", "url", "says"),
    [
        (401, "", "https://proof:8104", "is not set"),
        (401, "s3cret", "https://proof:8104", "was refused"),
        (401, "s3cret", "http://proof:8104", "was not sent: the proof URL is plain http"),
        (503, "s3cret", "https://proof:8104", "bad token Bearer ***"),
    ],
)
def test_a_proof_auth_refusal_names_the_variable_and_never_echoes_the_token(
    call, status, token, url, says, monkeypatch
):
    for var in ("ARGUS_MINT_PROOF_API_TOKEN", "ARGUS_PROOF_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    if token:
        monkeypatch.setenv("ARGUS_PROOF_API_TOKEN", token)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": f"bad token {request.headers.get('authorization')}"})

    proof = ProofClient(url, client=_mock(handler))
    with pytest.raises(TrainingClientError) as refused:
        proof.score([("a.png", b"x")], {}) if call == "score" else proof.run({})
    message = str(refused.value)
    assert refused.value.status == status and says in message and "s3cret" not in message
    if status == 401:
        assert "ARGUS_MINT_PROOF_API_TOKEN or ARGUS_PROOF_API_TOKEN" in message


@pytest.mark.parametrize(
    ("cls", "call"),
    [
        (CuratorClient, lambda c: c.export({})),
        (ForgeClient, lambda c: c.run({})),
        (ForgeClient, lambda c: c.status("r")),
    ],
)
def test_a_curator_or_forge_error_never_echoes_its_token(cls, call, monkeypatch):
    monkeypatch.setenv("ARGUS_CURATOR_API_TOKEN", "s3cret")
    monkeypatch.setenv("ARGUS_FORGE_API_TOKEN", "s3cret")

    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(401, json={"detail": f"bad token {request.headers.get('authorization')}"})

    with pytest.raises(TrainingClientError) as refused:
        call(cls("https://sibling:8101", client=_mock(handler)))
    assert seen == ["Bearer s3cret"]
    assert refused.value.status == 401 and "s3cret" not in str(refused.value)
    assert "s3cret" not in repr(refused.value)
    assert refused.value.__cause__ is None or "s3cret" not in repr(refused.value.__cause__)
    assert refused.value.__context__ is None or "s3cret" not in repr(refused.value.__context__)


def test_references_are_checked_again_whenever_training_uses_them(tmp_path):
    """Consent can be revoked after the identity was approved: select and evaluate check it again,
    before any reference reaches curator or proof (and with no consent records here, refuse)."""
    from argus_mint.projects import Identity, Project
    from argus_mint.references import ConsentStore
    from argus_mint.training import TrainingContext, run_step
    from tests.test_references import CONSENTED, IMAGE, RELEASE, _record

    ident = Identity(
        id="jo", version=1, status="approved", approved_by="m", approved_at="2026-11-18", project=PID,
        voice="keeper", presence="embodied", prompt="a keeper",
        references=[{"file": "jo.png", "sha256": IMAGE, "provenance": CONSENTED}],
    )  # fmt: skip
    consent_dir = tmp_path / "consent"
    consent_dir.mkdir()
    revoked = {"requested_on": "2026-01-02", "effective_on": "2026-01-03", "by": "subject"}
    (consent_dir / f"{RELEASE}.json").write_text(json.dumps(_record(revocation=revoked)))
    curator = FakeCurator(tmp_path / "exports")
    for consent, why in ((ConsentStore(consent_dir), "(revoked)"), (None, "no consent records are configured")):
        ctx = TrainingContext(
            store=TrainingStore(tmp_path / "training"), project=Project(id=PID, version=1, status="draft", title="T"),
            identity=ident, identity_dir=tmp_path, exports_dir=tmp_path / "exports", loras_dir=tmp_path / "loras",
            renderer=None, curator=curator, lens=None, forge=None, proof=None, save_identity=None, consent=consent,
        )  # fmt: skip
        for step_name in ("select", "evaluate"):
            with pytest.raises(TrainingError, match=re.escape(why)):
                run_step(step_name, ctx, lambda **_: None)
    assert curator.calls == []  # nothing reached curator


@pytest.mark.parametrize("bad_name", ["../../secret.toml", "config.toml\x00"])
def test_forged_file_rejects_traversal_and_nul(tmp_path, bad_name):
    export = tmp_path / "export"
    (export / "forge" / "kohya").mkdir(parents=True)
    secret = tmp_path / "secret.toml"
    secret.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(TrainingError, match="leads outside the export"):
        training._forged_file(export, bad_name, "r1")
    assert secret.read_text(encoding="utf-8") == "x = 1\n"


@pytest.mark.parametrize("pending_status", ["queued", "pending"])
def test_train_adopts_queued_and_pending_runs(world, pending_status):
    """An earlier run in queued/pending state with recorded base model is adopted, not duplicated."""
    _, _, exports, _loras = world

    class QueuedForge(FakeForge):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.release = False

        def status(self, run_id):
            if self.release and self.runs.get(run_id, {}).get("status") == pending_status:
                self.runs[run_id]["status"] = "running"
                self.release = False
                return {"run_id": run_id, "status": pending_status, "export_dir": self.export}
            return super().status(run_id)

    forge = QueuedForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.end = "failed"
    step(c, "train", expect="failed")

    forge.runs["forge-1"]["status"] = pending_status
    forge.end = "succeeded"
    forge.polls = 1
    forge.release = True
    v = step(c, "train")
    assert v["record"]["lora"] is not None
    assert [k for k, _ in forge.calls].count("run") == 1 and list(forge.runs) == ["forge-1"]


def test_a_run_adopted_twice_is_still_checked_by_what_its_first_try_recorded(world):
    """A try that adopts a run and then loses forge records the base model and config hashes too, so the
    next try follows the same run rather than refusing it."""
    _, _, exports, _loras = world

    class DroppingForge(FakeForge):
        dropping = True

        def status(self, run_id):
            if self.dropping and self.polls >= 1:  # answers once, then the connection goes
                raise TrainingClientError("forge: connection reset")
            return super().status(run_id)

    forge = DroppingForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    first = step(c, "train", expect="failed")["record"]["runs"][-1]["sibling"]
    forge.polls = 0
    second = step(c, "train", expect="failed")["record"]["runs"][-1]["sibling"]
    checks = {"forge_run", "forge_base_model", "forge_config_toml_sha256", "forge_dataset_toml_sha256"}
    assert checks <= set(first)
    assert second == {k: first[k] for k in checks}

    forge.dropping, forge.polls = False, 0
    v = step(c, "train")
    assert v["record"]["lora"]["forge_run"] == "forge-1"
    assert [k for k, _ in forge.calls].count("run") == 1 and list(forge.runs) == ["forge-1"]


@pytest.mark.parametrize("pending_status", ["queued", "pending"])
def test_train_blocks_uncheckable_queued_and_pending_runs(world, pending_status):
    """An earlier run in queued/pending state without recorded base model blocks a second run."""
    _, _, exports, _loras = world
    forge = FakeForge(exports)
    c, _sib, _ = make(world, upto=3, forge=forge)
    forge.end = "failed"
    step(c, "train", expect="failed")

    store = training.TrainingStore(world[0] / "training")
    r = store.all()[0]
    last = r.runs[-1]
    legacy = {k: v for k, v in last.sibling.items() if k == "forge_run"}
    store.save(r.model_copy(update={"runs": (*r.runs[:-1], last.model_copy(update={"sibling": legacy}))}))
    forge.runs["forge-1"]["status"] = pending_status
    forge.polls = -100
    v = step(c, "train", expect="failed")
    assert "forge-1 an earlier try started is still running" in v["record"]["runs"][-1]["error"]
    assert [k for k, _ in forge.calls].count("run") == 1 and list(forge.runs) == ["forge-1"]


def test_train_rejects_structured_dry_run_flag(world):
    _, _, exports, _loras = world

    class DryRunForge(FakeForge):
        def config(self, body):
            out = super().config(body)
            return out | {"dry_run": True, "warnings": []}

    forge = DryRunForge(exports)
    c, _sib, _ = make(world, forge=forge, upto=3)
    v = step(c, "train", expect="failed")
    assert "previewed the config" in v["record"]["runs"][-1]["error"]
    assert [k for k, _ in forge.calls].count("run") == 0


def test_pinning_never_replaces_a_draft_saved_while_it_was_being_checked(world):
    _, root, _, _ = world
    theirs = root / "identities" / "keeper-v2.yaml"

    class Racing(Stub):
        racing = False

        def check_text(self, text, policy=None):
            if self.racing and not theirs.exists():  # a moderator saves the same version first
                doc = yaml.safe_load((root / "identities" / "keeper-v1.yaml").read_text())
                for k in ("approved_by", "approved_at", "guard"):
                    doc.pop(k, None)
                tmp = theirs.with_suffix(".tmp")
                tmp.write_text(yaml.safe_dump(doc | {"version": 2, "status": "draft", "prompt": "theirs"}))
                tmp.replace(theirs)
            return super().check_text(text, policy)

    darkroom = Racing()
    c, _sib, _ = make(world, upto=-1, darkroom=darkroom)
    darkroom.racing = True
    v = step(c, "pin", expect="failed")
    assert "save a new version" in v["record"]["runs"][-1]["error"]
    assert yaml.safe_load(theirs.read_text())["prompt"] == "theirs"


def test_training_store_update_returns_validated_coerced_record(tmp_path):
    from datetime import UTC, datetime

    store = TrainingStore(tmp_path)
    rec = TrainingRecord(
        project="p", identity="keeper", identity_version=1, identity_hash="0x" + "0" * 64, metric="identity"
    )
    store.save(rec)
    run_dict = StepRun(step="candidates", job="0" * 16, status="done", started_at=datetime.now(UTC)).model_dump()
    updated = store.update("p", "keeper", 1, runs=[run_dict])
    assert isinstance(updated.runs, tuple)
    assert len(updated.runs) == 1 and isinstance(updated.runs[0], StepRun)


def test_reference_image_missing_file_raises_training_error(tmp_path):
    from types import SimpleNamespace

    ref = SimpleNamespace(file="missing.png", sha256="0" * 64)
    ctx = SimpleNamespace(identity_dir=tmp_path)
    with pytest.raises(TrainingError, match=r"reference missing\.png can't be read"):
        training._reference_image(ctx, ref)  # type: ignore[arg-type]


def test_select_rejects_candidates_with_duplicate_basenames(world):
    _, _, exports, _ = world
    curator = FakeCurator(exports)
    c, _sib, _ = make(world, upto=1, curator=curator)
    store = TrainingStore(world[0] / "training")
    r = store.all()[0]
    d = store.dir(r.project, r.identity, r.identity_version)
    a, b = d / "candidates" / "a" / "dup.png", d / "candidates" / "b" / "dup.png"
    a.parent.mkdir(parents=True, exist_ok=True)
    b.parent.mkdir(parents=True, exist_ok=True)
    img_a, img_b = png(8, 8, (101, 0, 0)), png(8, 8, (102, 0, 0))
    a.write_bytes(img_a)
    b.write_bytes(img_b)
    c0 = r.candidates[0].model_copy(
        update={"file": "candidates/a/dup.png", "sha256": hashlib.sha256(img_a).hexdigest()}
    )
    c1 = r.candidates[1].model_copy(
        update={"file": "candidates/b/dup.png", "sha256": hashlib.sha256(img_b).hexdigest()}
    )
    store.save(r.model_copy(update={"candidates": (c0, c1, *r.candidates[2:])}))

    v = step(c, "select", expect="failed")
    assert "duplicate candidate filename 'dup.png'" in v["record"]["runs"][-1]["error"]
    assert [k for k, _ in curator.calls] == []

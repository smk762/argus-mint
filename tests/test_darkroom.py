"""DarkroomClient against a fake darkroom (httpx MockTransport speaking its SSE API)."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from argus_mint.darkroom import DarkroomClient, DarkroomError, check_template, final_prompt, request_body
from argus_mint.render import Outcome, RenderError, render, render_requests
from argus_mint.templates import Template, fill

VALUES = {"role": "ranger", "colour": "crimson", "pose": "on guard"}
PNG = b"\x89PNG fake image bytes"


@pytest.fixture
def tdoc(template_doc):
    return {
        **template_doc,
        "loras": [{"name": "fantasy-portrait.safetensors", "weight": 0.8, "trigger_words": ["fp style"]}],
        "sampling": {"sampler": "euler", "scheduler": "normal", "steps": 20, "cfg": 5.0},
    }


class FakeDarkroom:
    """Answers /generate/stream with a scripted outcome per call, and serves /image/{id}."""

    def __init__(self, *outcomes: str, busy: int = 0, tamper: str | None = None):
        self.outcomes = list(outcomes)
        self.busy = busy
        self.tamper = tamper
        self.bodies: list[dict] = []
        self.images: dict[str, bytes] = {}
        self.priorities: list[str | None] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/generate/stream":
            self.priorities.append(request.headers.get("X-Argus-Priority"))
            if self.busy:
                self.busy -= 1
                return httpx.Response(409, json={"detail": "a generation is already running"})
            body = json.loads(request.content)
            self.bodies.append(body)
            return self._stream(body, self.outcomes.pop(0))
        if path.startswith("/image/"):
            rid = path.rsplit("/", 1)[1]
            return httpx.Response(200, content=self.images[rid]) if rid in self.images else httpx.Response(404)
        if path == "/preflight":
            return httpx.Response(
                200, json={"outcome": "ok", "final_prompt": json.loads(request.content)["user_prompt"]}
            )
        return httpx.Response(404)

    def _stream(self, body: dict, outcome: str) -> httpx.Response:
        rid = f"rec{len(self.bodies)}"
        triggers = [w for lo in body["loras"] for w in lo["trigger_words"]]
        final = ", ".join([body["user_prompt"], *triggers])
        record = {
            "id": rid,
            "outcome": outcome,
            "outcome_reason": {"deleted": "default:A", "omitted": "sfw-exposed", "review": "default:S1"}.get(outcome),
            "request": {
                "final_prompt": final,
                "expanded_prompt": None,
                "seed": body["seed"],
                "negative_prompt": body["negative_prompt"],
                "checkpoint": {"name": body["checkpoint"], "sha256": "cd" * 32},
                "sampling": {"guidance": None, **body["sampling"]},
                "loras": [{**lo, "sha256": "ef" * 32} for lo in body["loras"]],
                "workflow": f"sdxl+lora{len(body['loras'])}" if body["loras"] else "sdxl",
                "workflow_sha256": "ab" * 32,
            },  # fmt: skip
            "guard": {"enforcing_policy": body["enforcing_policy"]},
            "image": None,
            "darkroom_version": "0.1.3",
        }
        if outcome in ("passed", "review"):
            self.images[rid] = PNG
            record["image"] = {"sha256": hashlib.sha256(PNG).hexdigest()}
        request_tampers = {
            "final_prompt": "x",
            "expanded_prompt": "x",
            "seed": body["seed"] + 1,
            "init_image": {"source_sha256": "00" * 32},
            "negative_prompt": "x",
            "checkpoint": {"name": "flux/other.safetensors"},
            "sampling": body["sampling"] | {"steps": 1},
            "loras": [],
        }
        if self.tamper in request_tampers:
            record["request"][self.tamper] = request_tampers[self.tamper]
        if self.tamper == "image":
            self.images[rid] = b"something else"
        if self.tamper == "no_guard":
            del record["guard"]
        if self.tamper == "other_policy":
            record["guard"]["enforcing_policy"] = "nsfw"
        if self.tamper == "no_policy":
            record["guard"] = {}
        events = [("preflight", {"outcome": "ok"}), ("progress", {"step": 1, "total": 20})]
        events.append(("error", {"detail": "comfyui down"}) if outcome == "error" else ("complete", {"record": record}))
        if self.tamper == "no_record":
            events[-1] = ("complete", {"detail": "where did it go"})
        if self.tamper == "null_record":
            events[-1] = ("complete", {"record": None})
        if self.tamper == "string_error":
            events[-1] = ("error", "gpu on fire")
        if self.tamper == "list_error":
            events[-1] = ("error", [])
        text = "".join(f"event: {k}\ndata: {json.dumps(v)}\n\n" for k, v in events)
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


def client(fake: FakeDarkroom, **kw) -> DarkroomClient:
    return DarkroomClient("http://darkroom:8106", client=httpx.Client(transport=httpx.MockTransport(fake)), **kw)


def test_request_body(tdoc):
    req = fill(Template.model_validate(tdoc), VALUES, 7)
    body = request_body(req)
    assert body["expand"] is False
    assert body["enforcing_policy"] == "default"
    assert body["seed"] == 7 and body["checkpoint"] == "juggernaut-xl"
    assert body["sampling"] == {
        "sampler": "euler", "scheduler": "normal", "steps": 20, "cfg": 5.0, "clip_skip": 1, "width": 1024, "height": 1024
    }  # fmt: skip
    assert body["loras"] == [{"name": "fantasy-portrait.safetensors", "weight": 0.8, "trigger_words": ["fp style"]}]
    assert final_prompt(req) == req.prompt + ", fp style"


def test_template_without_sampling_is_refused(template_doc):
    req = fill(Template.model_validate(template_doc), VALUES, 7)
    with pytest.raises(DarkroomError, match="sampling"):
        request_body(req)


def test_passed_returns_verified_image(tdoc):
    fake = FakeDarkroom("passed")
    r = render(client(fake), Template.model_validate(tdoc), VALUES, seed=5)
    assert r.image == PNG
    assert r.attempts[0].ref == "rec1"
    # darkroom's workflow is kept with the attempt, so a draft and its publish record name it
    assert r.attempts[0].workflow == {"name": "sdxl+lora1", "sha256": "ab" * 32}
    assert r.attempts[0].to_json()["workflow"] == {"name": "sdxl+lora1", "sha256": "ab" * 32}
    assert r.renderer_version == "0.1.3"  # from the record, for the draft's made_with


def _models(*checkpoints, workflows=(), loras=("fantasy-portrait.safetensors",)):
    return {
        "checkpoints": [{"name": n, "family": n.split("/")[0], "lora_counts": counts} for n, counts in checkpoints],
        "loras": list(loras),
        "workflows": list(workflows),
        "samplers": ["euler"],
        "schedulers": ["normal", "simple"],
    }


def _wf(name, family, loras, *slots):
    return {"name": name, "family": family, "loras": loras, "slots": ["$positive", "$seed", *slots]}


def test_check_template_against_darkroom_models(tdoc):
    sdxl, flux = "sdxl/a/a.safetensors", "flux/f/f.safetensors"
    flux_sampling = {"sampler": "euler", "scheduler": "simple", "steps": 20, "cfg": 1.0, "guidance": 3.5}
    t = Template.model_validate(
        {**tdoc, "model": sdxl, "models": [flux], "negative": "blurry", "negative_by_family": {"flux": ""},
         "sampling_by_family": {"flux": flux_sampling}}
    )  # fmt: skip
    workflows = [
        _wf("sdxl+lora1", "sdxl", 1, "$negative", "$clip_skip"),
        _wf("flux+lora1", "flux", 1, "$guidance"),
    ]
    good = _models((sdxl, [0, 1]), (flux, [0, 1]), workflows=workflows)
    assert check_template(t, good) == []
    # Flux would get the negative prompt and no guidance; a LoRA darkroom lacks; a checkpoint it lacks
    bad = Template.model_validate({**t.model_dump(mode="json"), "negative_by_family": {}, "sampling_by_family": {
        "flux": {**flux_sampling, "guidance": None}}, "models": [flux, "sdxl/gone/gone.safetensors"]})  # fmt: skip
    problems = check_template(bad, _models((sdxl, [0, 1]), (flux, [0, 1]), workflows=workflows, loras=["other"]))
    assert any("takes no negative prompt" in p and "flux" in p for p in problems)
    assert any("needs guidance" in p for p in problems)
    assert any("LoRA fantasy-portrait.safetensors" in p for p in problems)
    assert any("sdxl/gone/gone.safetensors: darkroom has no such checkpoint" in p for p in problems)
    # a checkpoint without a workflow for the template's LoRA count
    assert any(
        "with [1] LoRA(s)" in p for p in check_template(t, _models((sdxl, [0]), (flux, [0, 1]), workflows=workflows))
    )
    # darkroom with no LoRA files at all can't render the template's LoRA
    no_loras = check_template(t, _models((sdxl, [0, 1]), (flux, [0, 1]), workflows=workflows, loras=[]))
    assert any("LoRA fantasy-portrait.safetensors" in p for p in no_loras)
    # a family-agnostic workflow listed first doesn't hide the family's own (which lacks $guidance)
    generic_first = [_wf("any+lora1", None, 1, "$guidance", "$negative", "$clip_skip"), *workflows]
    generic_first[2] = _wf("flux+lora1", "flux", 1)
    assert any(
        "flux+lora1" in p and "takes no guidance" in p
        for p in check_template(t, _models((sdxl, [0, 1]), (flux, [0, 1]), workflows=generic_first))
    )
    # a checkpoint listed without a family still gets its path's family's workflow checked
    unlabelled = _models((sdxl, [0, 1]), (flux, [0, 1]), workflows=[workflows[0], _wf("flux+lora1", "flux", 1)])
    for c in unlabelled["checkpoints"]:
        del c["family"]
    assert any("flux+lora1" in p and "takes no guidance" in p for p in check_template(t, unlabelled))


def test_safety_outcomes_retry_with_new_seeds(tdoc):
    fake = FakeDarkroom("deleted", "omitted", "review", "passed")
    r = render(client(fake), Template.model_validate(tdoc), VALUES, seed=5)
    assert [a.outcome for a in r.attempts][:3] == [Outcome.SAFETY_REJECTED] * 3
    assert len({b["seed"] for b in fake.bodies}) == 4
    assert {b["user_prompt"] for b in fake.bodies} == {fake.bodies[0]["user_prompt"]}  # never loosened
    assert r.attempts[0].detail == "deleted: default:A"


def test_review_accepted_when_configured(tdoc):
    r = render(client(FakeDarkroom("review"), accept_review=True), Template.model_validate(tdoc), VALUES, seed=5)
    assert r.image == PNG


@pytest.mark.parametrize(
    ("outcome", "match"), [("refused", "template needs review"), ("failed", "failed"), ("error", "comfyui down")]
)
def test_non_safety_outcomes_are_errors(tdoc, outcome, match):
    res = client(FakeDarkroom(outcome)).generate(fill(Template.model_validate(tdoc), VALUES, 1))
    assert res.outcome is Outcome.ERROR
    assert match in res.detail


@pytest.mark.parametrize(
    ("tamper", "match"),
    [
        ("final_prompt", "different prompt"),
        ("expanded_prompt", "expanded the prompt"),
        ("seed", "seed"),
        ("init_image", "nobody sent"),
        ("negative_prompt", "different negative prompt"),
        ("checkpoint", "different checkpoint"),
        ("sampling", "different sampling"),
        ("loras", "different LoRAs"),
        ("image", "sha256"),
        ("no_guard", "does not state its enforcing policy"),
        ("other_policy", "different policy"),
        ("no_policy", "does not state its enforcing policy"),
        ("no_record", "no record"),
        ("null_record", "no record"),
    ],
)
def test_mismatched_record_is_an_error(tdoc, tamper, match):
    res = client(FakeDarkroom("passed", tamper=tamper)).generate(fill(Template.model_validate(tdoc), VALUES, 1))
    assert res.outcome is Outcome.ERROR
    assert match in res.detail


def test_waits_while_busy(tdoc):
    fake = FakeDarkroom("passed", busy=2)
    res = client(fake, busy_wait=0).generate(fill(Template.model_validate(tdoc), VALUES, 1))
    assert res.outcome is Outcome.OK


def test_gives_up_when_busy_too_long(tdoc):
    c = client(FakeDarkroom(busy=100), busy_wait=0, busy_timeout=0)
    res = c.generate(fill(Template.model_validate(tdoc), VALUES, 1))
    assert res.outcome is Outcome.ERROR and "409" in res.detail


def test_an_error_event_whose_data_isnt_an_object_is_an_error_not_a_crash(tdoc):
    req = fill(Template.model_validate(tdoc), VALUES, 1)
    for tamper, match in (("string_error", "gpu on fire"), ("list_error", "unknown error")):
        res = client(FakeDarkroom("passed", tamper=tamper)).generate(req)
        assert res.outcome is Outcome.ERROR and match in res.detail


def test_unreachable_is_an_error(tdoc):
    def boom(request):
        raise httpx.ConnectError("refused")

    c = DarkroomClient(client=httpx.Client(transport=httpx.MockTransport(boom)))
    assert c.generate(fill(Template.model_validate(tdoc), VALUES, 1)).outcome is Outcome.ERROR


def test_a_refused_request_is_a_recorded_error_not_a_crash(tdoc):
    c = DarkroomClient(client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"detail": "no workflow takes 2 LoRAs"})
    )))  # fmt: skip
    t = Template.model_validate(tdoc)
    res = c.generate(fill(t, VALUES, 1))
    assert res.outcome is Outcome.ERROR and "refused the request" in res.detail and "2 LoRAs" in res.detail
    # the render loop records the attempt and raises its own error, so a batch job carries on
    with pytest.raises(RenderError) as e:
        render_requests(c, lambda s: fill(t, VALUES, s), 1, 3, label="refused")
    assert len(e.value.attempts) == 1


def test_preflight(tdoc):
    out = client(FakeDarkroom()).preflight(fill(Template.model_validate(tdoc), VALUES, 1))
    assert out["outcome"] == "ok"


def test_batch_sends_the_priority_and_shares_the_connection(tdoc):
    fake = FakeDarkroom("passed", "passed", busy=1)
    c = client(fake, busy_wait=0)
    batch = c.batch()
    assert batch.client is c.client and c.priority is None
    assert batch.generate(fill(Template.model_validate(tdoc), VALUES, 1)).outcome is Outcome.OK
    assert c.generate(fill(Template.model_validate(tdoc), VALUES, 2)).outcome is Outcome.OK
    # the 409 retry still runs, and keeps the header
    assert fake.priorities == ["batch", "batch", None]


def test_trigger_words_match_darkroom_assemble_prompt(tdoc):
    # darkroom >= 0.2.0: present means a whole word or phrase, in any case, in the prompt or the triggers added so far.
    doc = {
        **tdoc,
        "loras": [
            {"name": "a.safetensors", "weight": 1, "trigger_words": ["MyStyle", "sks"]},
            {"name": "b.safetensors", "weight": 1, "trigger_words": ["mystyle", "Warrior", "rang"]},
        ],
    }
    req = fill(Template.model_validate(doc), VALUES, 1)
    assert "ranger" in req.prompt and "warrior" in req.prompt
    assert final_prompt(req) == req.prompt + ", MyStyle, sks, rang"
    # an edge without a word character needs no boundary
    doc["loras"] = [{"name": "a.safetensors", "weight": 1, "trigger_words": ["<sks>", "style:", "<other>"]}]
    req = fill(Template.model_validate({**doc, "prompt": "a<sks> {role}, style:ink, {colour} {pose}"}), VALUES, 1)
    assert final_prompt(req) == req.prompt + ", <other>"


def test_trigger_words_normalize_compatibility_and_decomposed_unicode(tdoc):
    # Fullwidth characters (NFKC) and decomposed accents (NFD vs NFC) match the phrase, while a combining mark on an
    # otherwise matching stem folds to an accented letter rather than being treated as a non-\w boundary.
    doc = {
        **tdoc,
        "loras": [
            {"name": "a.safetensors", "weight": 1, "trigger_words": ["sks", "caf\u00e9", "anime\u0301"]},
            {"name": "b.safetensors", "weight": 1, "trigger_words": ["\uff53\uff4b\uff53", "cafe\u0301", "keep"]},
        ],
    }
    prompt = "\uff53\uff4b\uff53 {role}, cafe\u0301, anim\u00e9, keeps\u0301 {colour} {pose}"
    req = fill(Template.model_validate({**doc, "prompt": prompt}), VALUES, 1)
    assert final_prompt(req) == req.prompt + ", keep"
    # A combining mark attached to the trigger in the prompt produces a different letter after NFKC, not a match.
    doc["loras"] = [{"name": "a.safetensors", "weight": 1, "trigger_words": ["sks"]}]
    req = fill(Template.model_validate({**doc, "prompt": "sks\u0301 {role}, {colour} {pose}"}), VALUES, 1)
    assert final_prompt(req) == req.prompt + ", sks"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>bad gateway</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(503),
    ],
)
def test_text_check_turns_a_bad_answer_into_a_darkroom_error(tdoc, response):
    c = DarkroomClient("http://darkroom:8106", client=httpx.Client(transport=httpx.MockTransport(lambda r: response)))
    with pytest.raises(DarkroomError, match="text check"):
        c.check_text("{name} hums")
    with pytest.raises(DarkroomError, match="text check"):
        c.preflight(fill(Template.model_validate(tdoc), VALUES, 1))

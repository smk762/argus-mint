"""Bios: reviewed bio templates, the name token, screening and retries, the writer client, and the CLI."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from argus_mint import cli
from argus_mint.bios import BioError, BioFailed, BioTemplate, ChatWriter, clean, load_bio, write_bio
from argus_mint.darkroom import DarkroomClient
from argus_mint.frames import FrameError, load_frame
from argus_mint.templates import Template, load_template
from argus_mint.workflow import check_texts

runner = CliRunner()
VALUES = {"role": "ranger", "colour": "none", "pose": "standing"}


@pytest.fixture
def bio_doc():
    return {
        "id": "test-bio",
        "version": 1,
        "status": "approved",
        "approved_by": "reviewer",
        "approved_at": "2026-11-09",
        "model": "mistral-nemo",
        "system": "Fruity flavour text. Call the character {{name}} only.",
        "prompt": "Write about {{name}}, a {role} with {colour} heraldry, {pose}.",
        "max_attempts": 3,
    }


class Writer:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def write(self, *, model, system, prompt, temperature, max_tokens):  # ChatWriter's own signature
        self.calls.append(
            {"model": model, "system": system, "prompt": prompt, "temperature": temperature, "max_tokens": max_tokens}
        )
        return self.replies.pop(0)


class Guard:
    def __init__(self, *verdicts):
        self.verdicts = list(verdicts)
        self.seen = []

    def check_text(self, text):
        self.seen.append(text)
        return self.verdicts.pop(0) if self.verdicts else (True, "")


def test_name_goes_in_after_the_model_and_never_to_it(bio_doc, template_doc):
    bt = BioTemplate.model_validate({**bio_doc, "temperature": 0.3, "max_tokens": 77})
    t = Template.model_validate(template_doc)
    w, g = Writer("  “{Name} strides forth, {name}!”  "), Guard()
    b = write_bio(w, g, bt, VALUES, t, "Hana of the Strait")
    assert b.text == "Hana of the Strait strides forth, Hana of the Strait!"
    assert all("Hana" not in v for call in w.calls for v in map(str, call.values()))  # never sent to the writer
    assert [w.calls[0][k] for k in ("model", "temperature", "max_tokens")] == ["mistral-nemo", 0.3, 77]
    assert w.calls[0]["system"] == "Fruity flavour text. Call the character {name} only."
    assert w.calls[0]["prompt"] == "Write about {name}, a ranger with none heraldry, standing."
    assert g.seen == ["{name} strides forth, {name}!"]  # screened with the token, not the name


def test_flagged_and_unusable_replies_are_retried_then_fail(bio_doc, template_doc):
    bt, t = BioTemplate.model_validate(bio_doc), Template.model_validate(template_doc)
    b = write_bio(Writer("{name} and {friend}", "bad", "{name} is fine."), Guard((False, "B")), bt, VALUES, t, "Hana")
    assert [a.outcome for a in b.attempts] == ["unusable", "rejected", "ok"] and b.text == "Hana is fine."
    with pytest.raises(BioFailed) as e:
        write_bio(Writer("a", "b", "c"), Guard((False, "A"), (False, "A"), (False, "A")), bt, VALUES, t, "Hana")
    assert len(e.value.attempts) == 3


def test_a_bio_with_a_number_is_retried_and_never_reaches_the_card(bio_doc, template_doc):
    """Hard rule 4: a bio is display text, never a number a game could read back as a stat."""
    bt, t = BioTemplate.model_validate(bio_doc), Template.model_validate(template_doc)
    guard = Guard()
    b = write_bio(
        Writer("{name} has 12 strength.", "{name} is ٣ feet tall.", "{name} hums."), guard, bt, VALUES, t, "R2"
    )
    assert [(a.outcome, a.detail) for a in b.attempts] == [("unusable", "contains a number")] * 2 + [("ok", "")]
    assert b.text == "R2 hums."  # the name may hold digits: it goes in after the check
    assert guard.seen == ["{name} hums."]  # a reply with a number is never even screened


def test_bio_templates_are_reviewed_and_keep_the_name_out(bio_doc, template_doc):
    t = Template.model_validate(template_doc)
    draft = BioTemplate.model_validate({**bio_doc, "status": "draft", "approved_by": None, "approved_at": None})
    with pytest.raises(BioError, match="only approved"):
        write_bio(Writer("x"), Guard(), draft, VALUES, t, "Hana")
    assert write_bio(Writer("{name}."), Guard(), draft, VALUES, t, "Hana", review=True).text == "Hana."
    with pytest.raises(ValueError, match="never goes to the model"):
        BioTemplate.model_validate({**bio_doc, "prompt": "About {name}, a {role}."})
    with pytest.raises(ValueError, match="system prompt"):
        BioTemplate.model_validate({**bio_doc, "system": "Be {mood}."})
    with pytest.raises(BioError, match="doesn't have"):
        BioTemplate.model_validate({**bio_doc, "prompt": "A {weapon}."}).fill(VALUES, t)


def test_clean_cuts_long_replies_at_a_sentence():
    text = "First sentence here. Second one goes on. " + "and on " * 40
    out = clean(text, 60)
    assert out == "First sentence here. Second one goes on."
    assert clean("x " * 100, 50).endswith("…")


def test_clean_never_exceeds_max_chars():
    for text in ("x" * 200, "https://example.org/" + "a" * 200, "名前" * 100, "word " * 60):
        for n in (1, 2, 10, 49, 50):
            out = clean(text, n)
            assert len(out) <= n, (text[:20], n, out)
    assert clean("anything", 0) == "" and clean("anything", -1) == ""


def test_max_chars_holds_once_the_name_is_in(bio_doc, template_doc):
    bt = BioTemplate.model_validate({**bio_doc, "max_chars": 60})
    t = Template.model_validate(template_doc)
    reply = "{name} walks the long road home. {name} sings of rain and stone. " * 3
    b = write_bio(Writer(reply), Guard(), bt, VALUES, t, "Hana of the Strait, Warden of the Northern Reach")
    assert len(b.text) <= 60 and b.text.startswith("Hana of the Strait")


def test_chat_writer_and_darkroom_text_check(monkeypatch):
    seen = []
    monkeypatch.setenv(
        "ARGUS_PLAIN_HTTP_KEY_HOSTS", "writer"
    )  # cortex sends a key over plain http only to a listed host

    def chat(request):
        seen.append((request.url.path, request.headers.get("authorization"), json.loads(request.content)))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{name} sings."}}]})

    assert (
        _chat_writer(chat).write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=10) == "{name} sings."
    )
    path, auth, body = seen[0]
    assert (
        path == "/v1/chat/completions"
        and auth == "Bearer k"
        and body["messages"][1] == {"role": "user", "content": "p"}
    )
    monkeypatch.setenv("ARGUS_PLAIN_HTTP_KEY_HOSTS", "")
    _chat_writer(chat).write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=10)
    assert seen[-1][1] is None  # an unlisted plain-http writer is not sent the key

    def preflight(request):
        body = json.loads(request.content)
        refused = "blood" in body["user_prompt"]
        assert body["enforcing_policy"] == "default" and body["expand"] is False
        return httpx.Response(
            200, json={"outcome": "refused" if refused else "ok", "refusal": {"rule": "B. Crimes"} if refused else None}
        )

    d = DarkroomClient("http://darkroom", client=httpx.Client(transport=httpx.MockTransport(preflight)))
    assert d.check_text("{name} sings.") == (True, "")
    assert d.check_text("blood everywhere") == (False, "B. Crimes")


def _chat_writer(handler, url="http://writer/") -> ChatWriter:
    return ChatWriter(url, api_key="k", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_chat_writer_errors_name_the_host_never_the_url_or_its_credentials():
    def down(request):
        return httpx.Response(500, text="boom at " + str(request.url))

    w = _chat_writer(down, "http://user:s3cret@writer.lan:9150/")
    with pytest.raises(BioError) as e:
        w.write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=10)
    msg = str(e.value)
    assert "writer.lan" in msg and "HTTP 500" in msg
    assert "s3cret" not in msg and "user" not in msg and "http://" not in msg

    w = _chat_writer(lambda r: httpx.Response(200, json={"choices": []}))
    with pytest.raises(BioError, match="sent no reply text"):
        w.write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=10)


def test_chat_writer_resends_a_bio_request_only_when_it_never_reached_the_writer():
    calls = []

    def flaky_connect(request):
        calls.append("connect")
        if len(calls) < 3:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{name} sings."}}]})

    assert _chat_writer(flaky_connect).write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=1)
    assert len(calls) == 3  # never reached the writer: re-sent

    calls.clear()

    def read_timeout(request):
        calls.append("read")
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(BioError):
        _chat_writer(read_timeout).write(model="m", system="s", prompt="p", temperature=0.5, max_tokens=1)
    assert calls == ["read"]  # the writer may have taken it: one bio per request, never a second generation


def test_draft_with_bio_frame_and_display_text(tmp_path, template_doc, bio_doc, monkeypatch):
    from .test_cli import approve, draft_args, publish_args
    from .test_frames import ART, _frame

    frame = _frame(tmp_path)  # slots: name, bio
    (tmp_path / "bio.yaml").write_text(yaml.safe_dump(bio_doc))
    image = tmp_path / "render.png"
    image.write_bytes(ART)
    (tmp_path / "t.yaml").write_text(yaml.safe_dump(template_doc))
    monkeypatch.setattr(cli, "ChatWriter", lambda url, **kw: Writer("{name} hums a tune."))
    monkeypatch.setattr(cli, "DarkroomClient", lambda url, **kw: Guard())
    base = draft_args(tmp_path / "t.yaml", tmp_path / "d", "--image", str(image), "--frame", str(frame))

    result = runner.invoke(cli.app, [*base, "--bio", str(tmp_path / "bio.yaml"), "--writer", "http://w"])
    assert result.exit_code == 2 and "needs --darkroom" in result.output
    result = runner.invoke(cli.app, [*base, "--text", "stats=3/2"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert "has no text slot ['stats']" in result.output  # the test frame has name and bio only
    monkeypatch.delenv("ARGUS_MINT_WRITER_URL", raising=False)
    result = runner.invoke(cli.app, [*base, "--bio", str(tmp_path / "bio.yaml"), "--darkroom", "http://dr"])
    assert result.exit_code == 2 and isinstance(result.exception, SystemExit)
    assert "--bio needs --writer" in result.output
    result = runner.invoke(
        cli.app, [*base, "--bio", str(tmp_path / "bio.yaml"), "--writer", "http://w", "--darkroom", "http://dr"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["bio"] == "Hana of the Strait hums a tune."
    approve(tmp_path / "d")
    monkeypatch.setenv("ARGUS_MINT_SIGNER_KEY", "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")
    pub = json.loads(runner.invoke(cli.app, publish_args(tmp_path / "d", "--dry-run")).stdout)
    assert pub["metadata"]["description"] == "Hana of the Strait hums a tune."
    assert pub["metadata"]["provenance"]["bio"]["id"] == "test-bio"
    assert pub["metadata"]["provenance"]["bio"]["model"] == "mistral-nemo"


def test_draft_text_needs_a_frame(tmp_path, template_doc):
    from .test_cli import draft_args

    (tmp_path / "t.yaml").write_text(yaml.safe_dump(template_doc))
    for text, why in (("class=Ranger", "needs a --frame"), ("name=Other", "the name slot is filled by argus-mint")):
        result = runner.invoke(
            cli.app, draft_args(tmp_path / "t.yaml", tmp_path / "d", "--placeholder", "--text", text)
        )
        plain = " ".join(re.sub(r"[│╭╮╰╯─]", " ", re.sub(r"\x1b\[[0-9;]*m", "", result.output)).split())
        assert result.exit_code == 2 and why in plain


@pytest.mark.parametrize("slot", ["name", "bio"])
def test_display_text_never_fills_the_name_or_bio_slot(tmp_path, slot):
    from .test_frames import _frame

    frame = load_frame(_frame(tmp_path))  # its slots: name, bio
    with pytest.raises(FrameError, match=f"the {slot} slot is filled by argus-mint"):
        check_texts({slot: "Other"}, frame)


def test_repo_example_bios_are_valid():
    root = Path(__file__).resolve().parents[1]
    t = load_template(root / "templates" / "example-portrait-v2.yaml")
    bios = sorted([*(root / "bios").glob("*.yaml"), *(root / "bios").glob("*.yml")])
    assert bios, "no example bios found"
    for f in bios:
        bt = load_bio(f)
        bt.fill({k: v[0] for k, v in t.variables.items()}, t)


def test_a_sample_keeps_its_art_when_the_bio_fails(tmp_path, template_doc, bio_doc, monkeypatch):
    from . import test_darkroom
    from .test_darkroom import FakeDarkroom
    from .test_frames import ART, _frame

    monkeypatch.setattr(test_darkroom, "PNG", ART)  # a real image, to frame
    doc = {**template_doc, "status": "draft", "approved_by": None, "approved_at": None}
    doc["sampling"] = {"sampler": "euler", "scheduler": "normal", "steps": 20, "cfg": 5.0}
    (tmp_path / "t.yaml").write_text(yaml.safe_dump(doc))
    (tmp_path / "bio.yaml").write_text(yaml.safe_dump(bio_doc))
    fake = FakeDarkroom("passed")
    monkeypatch.setattr(
        cli,
        "DarkroomClient",
        lambda url, **kw: DarkroomClient(url, client=httpx.Client(transport=httpx.MockTransport(fake)), **kw),
    )
    monkeypatch.setattr(cli, "ChatWriter", lambda url, **kw: Writer(*["{name} meets {friend}"] * 3))
    args = [
        "sample", str(tmp_path / "t.yaml"), "--out", str(tmp_path / "s"), "--count", "1",
        "--darkroom", "http://darkroom:8106", "--bio", str(tmp_path / "bio.yaml"), "--writer", "http://w",
        "--frame", str(_frame(tmp_path)),
    ]  # fmt: skip
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    s = json.loads(result.stdout)["samples"][0]
    assert "all 3 attempts" in s["error"] and len(s["bio_attempts"]) == 3
    assert s["seed"] and len(s["attempts"]) == 1  # the render and its seed are kept
    assert (tmp_path / "s").joinpath(s["art"]).exists() and (tmp_path / "s").joinpath(s["framed"]).exists()

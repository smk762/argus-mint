"""Edge cases from the 2026-11 audit: the capture script, background ids, frame effects, catalogue
edits and whole floats in hashed metadata."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import types
from pathlib import Path

import pytest
import yaml
from argus_cortex.hashing import sha256_hex
from PIL import Image

from argus_mint.backgrounds import Background
from argus_mint.catalogue import record_decision
from argus_mint.metadata import _whole_as_int
from tests.test_project_frames import SPEC_FRAME, capture_frame
from tests.test_project_frames import spec as spec
from tests.test_teasers import rendered_background, world  # noqa: F401 - a fixture

# -- the capture script ---------------------------------------------------------------------------


def _png(icc: bytes | None = None, colour=(10, 200, 10, 255)) -> bytes:
    im = Image.new("RGBA", (200, 100), colour)
    out = io.BytesIO()
    im.save(out, format="PNG", **({"icc_profile": icc} if icc else {}))
    return out.getvalue()


def _chunks(png: bytes) -> list[bytes]:
    out, i = [], 8
    while i < len(png):
        n = int.from_bytes(png[i : i + 4], "big")
        out.append(png[i + 4 : i + 8])
        i += 12 + n
    return out


def renderer(png: bytes | None = None, loaded=()):
    """A page that loaded itself and ``loaded``."""

    def render(html: Path, width: int, height: int):
        return capture_frame.Rendered(
            png=png or _png(), loaded={Path(p): sha256_hex(Path(p).read_bytes()) for p in (html, *loaded)}, versions={}
        )

    return render


def test_a_non_object_spec_or_frame_is_a_capture_error(spec):
    spec.write_text("[1, 2]")
    with pytest.raises(capture_frame.CaptureError, match="the spec is a JSON object"):
        capture_frame.load_spec(spec)
    doc = {"html": "a", "png": "b", "yaml": "c", "width": 1, "height": 1, "frame": "harbour"}
    spec.write_text(json.dumps(doc))
    with pytest.raises(capture_frame.CaptureError, match="frame is a JSON object"):
        capture_frame.load_spec(spec)


def test_a_spec_that_isnt_utf8_is_a_capture_error(spec):
    spec.write_bytes(b'{"html": "\xff\xfe"}')
    with pytest.raises(capture_frame.CaptureError):
        capture_frame.load_spec(spec)


def test_the_frame_yaml_always_says_draft_and_names_the_new_overlay():
    text = capture_frame._frame_yaml("", SPEC_FRAME | {"status": "approved", "overlay": "old.png"}, "new.png")
    doc = yaml.safe_load(text)
    assert doc["status"] == "draft" and doc["overlay"] == "new.png"


def test_the_overlay_carries_no_icc_profile(spec):
    png, _ = capture_frame.capture(spec, renderer=renderer(_png(icc=b"\x00" * 128)))
    assert _chunks(png.read_bytes()) == [b"IHDR", b"IDAT", b"IEND"]


def test_the_frame_yaml_gets_the_files_usual_mode(spec):
    png, frame = capture_frame.capture(spec, renderer=renderer())
    assert stat.S_IMODE(frame.stat().st_mode) == stat.S_IMODE(png.stat().st_mode)
    os.chmod(frame, 0o640)
    _, frame = capture_frame.capture(spec, renderer=renderer())  # a draft updated keeps its mode
    assert stat.S_IMODE(frame.stat().st_mode) == 0o640


def test_a_png_write_that_fails_partway_never_truncates_the_old_one(spec, monkeypatch):
    png, _ = capture_frame.capture(spec, renderer=renderer())
    before = png.read_bytes()
    real = Path.write_bytes

    def half_then_enospc(self, data):
        if self.name.endswith(".tmp") or self == png:
            real(self, data[: len(data) // 2])
            raise OSError(28, "ENOSPC")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", half_then_enospc)
    with pytest.raises(OSError, match="ENOSPC"):
        capture_frame.capture(spec, renderer=renderer(_png(colour=(200, 10, 10, 255))))
    assert png.read_bytes() == before


def test_a_file_loaded_from_outside_the_frame_is_refused(spec, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("key")
    with pytest.raises(capture_frame.CaptureError, match="outside"):
        capture_frame.capture(spec, renderer=renderer(loaded=[secret]))
    assert not (spec.parent.parent / "test-feed-v1.yaml").exists()
    # the frame's own directory (its shared fonts) is fine
    font = spec.parent.parent / "fonts" / "f.ttf"
    font.parent.mkdir()
    font.write_bytes(b"font")
    _, frame = capture_frame.capture(spec, renderer=renderer(loaded=[spec.parent / ".." / "fonts" / "f.ttf"]))
    assert "# capture.source: fonts/f.ttf sha256" in frame.read_text()


def test_the_route_check_resolves_dot_dot(tmp_path):
    roots = [tmp_path / "frames"]
    assert capture_frame._inside(tmp_path / "frames" / "src" / ".." / "fonts", roots)
    assert not capture_frame._inside(tmp_path / "frames" / ".." / "secret", roots)


class _Route:
    def __init__(self, url: str):
        self.request = type("Request", (), {"url": url})()
        self.served: bytes | Path | None = None
        self.content_type: str | None = None
        self.status: int | None = None
        self.aborted = False

    def fulfill(self, *, path=None, body=None, content_type=None, status=200):
        self.served = path if path is not None else body  # a path would be reopened by name: never sent
        self.content_type = content_type
        self.status = status

    def abort(self):
        self.aborted = True


def test_the_route_serves_and_records_the_resolved_file_it_checked(tmp_path):
    root, outside = tmp_path / "frames", tmp_path / "keys"
    root.mkdir()
    outside.mkdir()
    (root / "font.ttf").write_bytes(b"font")
    (outside / "wallet").write_text("key")
    (root / "link.ttf").symlink_to(root / "font.ttf")
    loaded, refused = {}, []
    route = capture_frame._router([root.resolve()], loaded, refused)

    r = _Route((root / "src" / ".." / "link.ttf").as_uri().replace("/src/../", "/src/%2E%2E/"))
    route(r)
    # Chromium is handed the bytes of the file that was checked, and its resolved path is what is recorded
    assert (
        r.served == b"font"
        and r.content_type == "font/ttf"
        and loaded == {(root / "font.ttf").resolve(): sha256_hex(b"font")}
    )
    assert r.status == 200

    # a symlink inside the root that points out of it is refused, not followed
    (root / "escape").symlink_to(outside / "wallet")
    r = _Route((root / "escape").as_uri())
    route(r)
    assert r.aborted and r.served is None and refused == [r.request.url]

    # a missing file inside the root just fails to load; it isn't a refusal
    r = _Route((root / "missing.woff2").as_uri())
    route(r)
    assert r.aborted and len(refused) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/style.css",
        "https://fonts.googleapis.com/css2?family=Inter",
        "http://127.0.0.1:8108/health",
        "https://[::1]/overlay.png",
        "data:image/png;base64,iVBORw0KGgo=",
        "blob:null/1234",
        "ftp://example.com/font.ttf",
        "ws://example.com/socket",
        "wss://example.com/socket",
        "//example.com/style.css",
    ],
)
def test_the_route_refuses_every_non_file_url(tmp_path, url):
    """Any network or non-file URL is aborted and recorded as refused so the capture fails."""
    loaded, refused = {}, []
    route = capture_frame._router([tmp_path.resolve()], loaded, refused)
    r = _Route(url)
    route(r)
    assert r.aborted and r.served is None and loaded == {} and refused == [url]


def test_playwright_render_aborts_network_and_websocket_requests_and_fails(tmp_path, monkeypatch):
    """playwright_render installs the route and WebSocket blockers and raises CaptureError if any URL is refused."""
    html = tmp_path / "overlay.html"
    html.write_text("<html></html>", encoding="utf-8")
    route_handlers = []
    ws_handlers = []
    http_req = _Route("https://example.com/tracker.js")

    class _FakeWS:
        def __init__(self, url: str):
            self.url = url
            self.closed = False

        def close(self):
            self.closed = True

    ws_req = _FakeWS("wss://example.com/live")

    class _FakePage:
        def goto(self, _uri, *, wait_until=None):
            for h in route_handlers:
                h(http_req)
            for h in ws_handlers:
                h(ws_req)

        def evaluate(self, _expr):
            pass

        def screenshot(self, **_kwargs):
            return _png()

    class _FakeContext:
        def route(self, pattern, handler):
            assert pattern == "**/*"
            route_handlers.append(handler)

        def route_web_socket(self, pattern, handler):
            assert pattern == "**/*"
            ws_handlers.append(handler)

        def new_page(self):
            return _FakePage()

    class _FakeBrowser:
        version = "0.0"

        def new_context(self, **_kwargs):
            return _FakeContext()

        def close(self):
            pass

    class _FakePlaywright:
        def __enter__(self):
            self.chromium = types.SimpleNamespace(launch=lambda: _FakeBrowser())
            return self

        def __exit__(self, *_exc):
            pass

    fake_sync_api = types.ModuleType("playwright.sync_api")
    fake_sync_api.sync_playwright = lambda: _FakePlaywright()  # type: ignore[attr-defined]
    fake_playwright = types.ModuleType("playwright")
    fake_playwright.sync_api = fake_sync_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync_api)

    with pytest.raises(capture_frame.CaptureError, match="https://example.com/tracker.js"):
        capture_frame.playwright_render(html, 200, 100)
    assert http_req.aborted and http_req.served is None
    assert ws_req.closed


# -- backgrounds ----------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["../../other/x", "/abs/x", "a\\b", ""])
def test_a_background_id_never_names_a_path(world, bad):  # noqa: F811
    root, _, store = world
    bg, _ = rendered_background(store, root, "lamp-room", approved=False)
    with pytest.raises(ValueError, match="id is a file name"):
        Background.model_validate(bg.model_dump() | {"id": bad, "file": f"{bad}.png"})


# -- catalogue ------------------------------------------------------------------------------------


def test_a_catalogue_edit_keeps_the_files_mode(tmp_path, template_doc):
    path = tmp_path / "t.yaml"
    path.write_text(yaml.safe_dump(template_doc | {"status": "draft"}, sort_keys=False))
    os.chmod(path, 0o604)  # neither mkstemp's 0600 nor what a umask-respecting open() makes
    from datetime import date

    decided = record_decision(path, "approve", by="moderator", today=date(2026, 11, 21), validate=lambda p: None)
    assert decided == "approved"
    assert stat.S_IMODE(path.stat().st_mode) == 0o604


# -- metadata -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "x,want",
    [(1.0, 1), (2.0**53, 2**53), (2.0**60, 1152921504606847000), (-(2.0**60), -1152921504606847000),
     (1e20, 10**20), (0.5, 0.5), (1e21, 1e21)],
)  # fmt: skip
def test_whole_floats_are_written_as_javascript_writes_them(x, want):
    got = _whole_as_int(x)
    assert got == want and type(got) is type(want)


@pytest.mark.parametrize("name", ["signer.key", "keystore.json", ".env", "wallet.pem", "notes.txt", "id_ed25519"])
def test_the_capture_never_serves_a_secret_beside_the_page(tmp_path, name):
    """The page's own directory is allowed, but only for what a page renders: a key or keystore beside it
    is refused (and recorded, so the capture fails), not served into the PNG."""
    (tmp_path / name).write_text("0x" + "11" * 32)
    loaded, refused = {}, []
    route = capture_frame._router([tmp_path], loaded, refused)
    r = _Route((tmp_path / name).as_uri())
    route(r)
    assert r.aborted and r.served is None and loaded == {} and refused == [(tmp_path / name).as_uri()]


@pytest.mark.parametrize("name", ["page.html", "page.css", "font.woff2", "Overlay.PNG", "icon.svg"])
def test_the_capture_serves_page_assets_inside_its_roots(tmp_path, name):
    (tmp_path / name).write_bytes(b"x")
    loaded, refused = {}, []
    route = capture_frame._router([tmp_path], loaded, refused)
    r = _Route((tmp_path / name).as_uri())
    route(r)
    assert (
        r.served == b"x"
        and r.status == 200
        and loaded == {(tmp_path / name).resolve(): sha256_hex(b"x")}
        and refused == []
    )


@pytest.mark.parametrize("swapped", ["fonts/font.woff2", "fonts"])
def test_a_path_swapped_for_a_symlink_after_the_check_is_refused_not_followed(tmp_path, monkeypatch, swapped):
    """O_NOFOLLOW guards only the last component: a file, or a directory on the way to it, put back as a symlink
    between the check and the read is refused, not followed out of the roots."""
    root, outside = tmp_path / "frames", tmp_path / "outside"
    page = root / "fonts" / "font.woff2"
    page.parent.mkdir(parents=True)
    page.write_bytes(b"font")
    (outside / "fonts").mkdir(parents=True)
    (outside / "fonts" / "font.woff2").write_bytes(b"not the page's")
    real = capture_frame._inside

    def swap_after_check(path, roots):
        ok = real(path, roots)
        (root / swapped).rename(tmp_path / "checked")
        (root / swapped).symlink_to(outside / swapped)
        return ok

    monkeypatch.setattr(capture_frame, "_inside", swap_after_check)
    loaded, refused = {}, []
    r = _Route(page.as_uri())
    capture_frame._router([root], loaded, refused)(r)
    assert r.aborted and r.served is None and loaded == {} and refused == [page.as_uri()]


@pytest.mark.parametrize("name", ["a%00.png", "loop.png"])
def test_a_file_url_that_is_no_path_is_refused(tmp_path, name):
    """A NUL in a path, or (before Python 3.13) a symlink loop, raises on resolve: refused and recorded like any
    other, not raised in the browser's callback."""
    (tmp_path / "loop.png").symlink_to(tmp_path / "loop.png")
    loaded, refused = {}, []
    r = _Route(f"{tmp_path.as_uri()}/{name}")
    capture_frame._router([tmp_path], loaded, refused)(r)
    assert r.aborted and r.served is None and loaded == {} and refused == [r.request.url]


@pytest.mark.parametrize("overlay", ["bad\x00name.png", "loop.png"])
def test_a_malformed_or_looping_overlay_is_not_the_same_file(tmp_path, overlay):
    """A frame JSON's overlay with a NUL in it, or a symlink loop: not this PNG, and no exception."""
    (tmp_path / "loop.png").symlink_to(tmp_path / "loop.png")
    (tmp_path / "ours.png").write_bytes(b"x")
    assert capture_frame._same_file(tmp_path, overlay, tmp_path / "ours.png") is False


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_the_capture_reads_an_asset_under_a_directory_it_can_search_but_not_list(tmp_path):
    """Walking a path takes search permission only: a home directory at 0711 still serves the page."""
    (tmp_path / "home" / "frames").mkdir(parents=True)
    (tmp_path / "home" / "frames" / "page.css").write_bytes(b"x")
    os.chmod(tmp_path / "home", 0o311)
    try:
        assert capture_frame._read_checked(tmp_path / "home" / "frames" / "page.css") == b"x"
    finally:
        os.chmod(tmp_path / "home", 0o755)


@pytest.mark.parametrize(("width", "height"), [(True, 100), (100, True), (False, 100), (100, False)])
def test_load_spec_rejects_boolean_dimensions(tmp_path, width, height):
    spec = tmp_path / "capture.json"
    spec.write_text(
        json.dumps(
            {
                "html": "overlay.html",
                "png": "overlay.png",
                "yaml": "frame.yaml",
                "width": width,
                "height": height,
                "frame": {"id": "f", "version": 1, "window": {"x": 0, "y": 0, "width": 10, "height": 10}},
            }
        )
    )
    with pytest.raises(capture_frame.CaptureError, match="positive integers"):
        capture_frame.load_spec(spec)


def test_load_spec_catches_deeply_nested_json(tmp_path):
    spec = tmp_path / "deep.json"
    spec.write_text("[" * 12000 + "]" * 12000, encoding="utf-8")
    with pytest.raises(capture_frame.CaptureError, match="recursion"):
        capture_frame.load_spec(spec)


@pytest.mark.parametrize("raw", [b":\n  - [unclosed", b"\xff\xfe"])
def test_capture_refuses_corrupt_or_undecodable_existing_yaml(tmp_path, raw):
    (tmp_path / "overlay.html").write_text("<html></html>", encoding="utf-8")
    (tmp_path / "frame.yaml").write_bytes(raw)
    spec = tmp_path / "capture.json"
    spec.write_text(
        json.dumps(
            {
                "html": "overlay.html",
                "png": "overlay.png",
                "yaml": "frame.yaml",
                "width": 10,
                "height": 10,
                "frame": {"id": "f", "version": 1, "window": {"x": 0, "y": 0, "width": 10, "height": 10}},
            }
        )
    )
    with pytest.raises(capture_frame.CaptureError, match="can't be read or parsed"):
        capture_frame.capture(spec)

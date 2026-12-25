"""Frames: validation, hashing, compositing, and framed cards through draft → review → publish."""

from __future__ import annotations

import io
import json

import pytest
import yaml
from PIL import Image
from typer.testing import CliRunner

from argus_mint.cli import app
from argus_mint.frames import FrameError, compose, fit_text, load_frame, require_approved
from argus_mint.metadata import Provenance

from .test_cli import approve, make_draft, publish_args

runner = CliRunner()
WINDOW = {"x": 30, "y": 30, "width": 240, "height": 240}


def _png(size, colour, window=None) -> bytes:
    im = Image.new("RGBA", size, colour)
    if window:
        im.paste(
            (0, 0, 0, 0), (window["x"], window["y"], window["x"] + window["width"], window["y"] + window["height"])
        )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _frame(tmp_path, *, status="approved", name=True, **over):
    (tmp_path / "f.png").write_bytes(_png((300, 420), (200, 180, 140, 255), WINDOW))
    doc = {"id": "test-frame", "version": 1, "status": status, "overlay": "f.png", "window": WINDOW}
    if status != "draft":
        doc |= {"approved_by": "reviewer", "approved_at": "2026-11-09"}
    if name:
        doc["texts"] = {
            "name": {"x": 10, "y": 300, "width": 280, "height": 60, "size": 40, "colour": "#102030"},
            "bio": {"x": 10, "y": 362, "width": 280, "height": 50, "size": 20, "min_size": 10, "wrap": True},
        }
    doc |= over
    path = tmp_path / "f.yaml"
    path.write_text(yaml.safe_dump(doc))
    return path


ART = _png((64, 64), (0, 0, 255, 255))


def test_compose_puts_art_in_the_window_under_the_overlay(tmp_path):
    f = load_frame(_frame(tmp_path))
    out = Image.open(io.BytesIO(compose(f, ART, {"name": "Hana"}))).convert("RGBA")
    assert out.size == (300, 420)
    assert out.getpixel((150, 150)) == (0, 0, 255, 255)  # art shows through the window
    assert out.getpixel((2, 2)) == (200, 180, 140, 255)  # overlay elsewhere
    assert any(
        out.getpixel((x, y)) != (200, 180, 140, 255) for x in range(10, 290) for y in range(300, 360)
    )  # the name is drawn


def test_text_slots_shrink_wrap_and_clip(tmp_path):
    f = load_frame(_frame(tmp_path))
    plain = compose(f, ART)  # slots may be left empty
    assert compose(f, ART, {"name": "Hana"}) != plain
    with pytest.raises(FrameError, match="no text slot"):
        compose(f, ART, {"stats": "3/2"})

    from PIL import ImageFont

    slot = f.frame.texts["bio"]
    load = ImageFont.load_default
    font, lines = fit_text(load, "A short bio.", slot)
    assert lines == ["A short bio."] and font.size == slot.size
    long = "word " * 200
    font, lines = fit_text(load, long, slot)
    assert font.size == slot.min_size and lines[-1].endswith("…")  # clipped at the smallest size
    assert all(font.getlength(line) <= slot.width for line in lines)
    unbroken = slot.model_copy(update={"width": 100, "height": 200})
    font, lines = fit_text(load, "Supercalifragilisticexpialidocious foo", unbroken)
    assert lines[0].endswith("…") and font.getlength(lines[0]) <= 100 and lines[1:] == ["foo"]
    name_slot = f.frame.texts["name"]
    font, lines = fit_text(load, "an extremely long name that cannot possibly fit on one line at all", name_slot)
    assert len(lines) == 1 and lines[0].endswith("…") and font.getlength(lines[0]) <= name_slot.width


def test_frame_validation(tmp_path):
    with pytest.raises(FrameError, match="outside"):
        load_frame(_frame(tmp_path, window={"x": 150, "y": 150, "width": 240, "height": 240}))
    with pytest.raises(FrameError, match="approved_by"):
        load_frame(_frame(tmp_path, approved_by=None))
    with pytest.raises(FrameError, match="cannot read"):
        load_frame(_frame(tmp_path, overlay="missing.png"))
    path = _frame(tmp_path)
    overlay = tmp_path / "f.png"
    overlay.write_bytes(overlay.read_bytes()[: overlay.stat().st_size // 2])
    with pytest.raises(FrameError, match="overlay is not a readable image"):
        load_frame(path)
    with pytest.raises(FrameError, match="only approved frames"):
        require_approved(load_frame(_frame(tmp_path, status="draft")))


def test_frame_hash_covers_the_overlay_but_not_status(tmp_path):
    a = load_frame(_frame(tmp_path))
    retired = load_frame(_frame(tmp_path, status="retired"))
    assert a.hash() == retired.hash()
    (tmp_path / "f.png").write_bytes(_png((300, 420), (1, 2, 3, 255), WINDOW))
    changed = load_frame(tmp_path / "f.yaml")
    assert changed.hash() != a.hash()


def test_repo_example_frames_are_valid():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "frames"
    files = sorted([*root.rglob("*.yaml"), *root.rglob("*.yml")])
    assert files, f"no example frames found under {root}"
    for f in files:
        load_frame(f)


def test_framed_card_records_frame_and_art(tmp_path, template_doc):
    frame = _frame(tmp_path)
    image = tmp_path / "render.png"
    image.write_bytes(ART)
    out, d = make_draft(tmp_path, template_doc, "--image", str(image), "--frame", str(frame))
    assert d["image"].endswith("card.png") and (out / "card.png").exists()
    approve(out)
    result = runner.invoke(app, publish_args(out, "--dry-run"))
    assert result.exit_code == 0, result.output
    pub = json.loads(result.stdout)
    prov = pub["metadata"]["provenance"]
    assert prov["frame"]["id"] == "test-frame" and prov["frame"]["hash"] == "0x" + load_frame(frame).hash().hex()
    assert prov["art"] == f"ipfs://{pub['render']['art_cid']}"
    assert pub["metadata"]["image"] == f"ipfs://{pub['render']['image_cid']}" != prov["art"]


def test_draft_refuses_a_draft_frame(tmp_path, template_doc):
    frame = _frame(tmp_path, status="draft")
    path = tmp_path / "t.yaml"
    path.write_text(yaml.safe_dump(template_doc))
    from .test_cli import draft_args

    result = runner.invoke(app, draft_args(path, tmp_path / "d", "--placeholder", "--frame", str(frame)))
    assert result.exit_code == 1 and "only approved frames" in result.output


def test_provenance_frame_and_art_go_together():
    base = {
        "template": "t", "template_version": 1, "template_hash": "0x" + "11" * 32, "seed": 1, "attempts": 1,
        "asset_id": "0x" + "22" * 32, "consumer": "c",
    }  # fmt: skip
    assert "frame" not in Provenance(**base).to_json()  # unframed cards hash as before
    with pytest.raises(ValueError, match="go together"):
        Provenance(**base, frame={"id": "f", "version": 1, "hash": "0x" + "33" * 32})


def test_existing_demo_metadata_still_hashes_to_its_voucher():
    from pathlib import Path

    from argus_mint.metadata import content_hash

    root = Path(__file__).resolve().parents[1] / "demo"
    files = [*root.glob("base-sepolia/mint-*.json"), *root.glob("base/mint-*.json")]
    assert files, f"no demo mint files found under {root}"
    for f in files:
        out = json.loads(f.read_text())
        assert Provenance.model_validate(out["metadata"]["provenance"]).to_json() == out["metadata"]["provenance"]
        assert "0x" + content_hash(out["metadata"]).hex() == out["voucher"]["content_hash"]


def test_style_tints_and_paints_slots_deterministically(tmp_path):
    from argus_mint.frames import tint_matrix
    from argus_mint.metadata import CardStyle

    f = load_frame(_frame(tmp_path))
    style = CardStyle.model_validate(
        {
            "tint": {"colour": "#ff0000", "strength": 1.0},
            "slots": {
                "name": {"colour": "#00ff00", "effect": "glow", "effect_colour": "#0000ff",
                         "background": {"colour": "#123456", "opacity": 1, "radius": 0, "padding": 0}},
                "bio": {"effect": "shadow"},
            },
        }
    )  # fmt: skip
    plain = Image.open(io.BytesIO(compose(f, ART, {"name": "Hana"}))).convert("RGBA")
    styled_png = compose(f, ART, {"name": "Hana", "bio": "x"}, style)
    assert styled_png == compose(f, ART, {"name": "Hana", "bio": "x"}, style)
    styled = Image.open(io.BytesIO(styled_png)).convert("RGBA")
    r, g, b, _ = styled.getpixel((2, 2))  # the overlay, tinted fully red at its own brightness
    assert r > g and r > b and plain.getpixel((2, 2)) != styled.getpixel((2, 2))
    assert styled.getpixel((11, 301)) == (0x12, 0x34, 0x56, 255)  # the name slot's background corner
    assert styled.getpixel((150, 150)) == plain.getpixel((150, 150))  # the art isn't tinted
    assert tint_matrix(style.tint)[:4] == (0.299, 0.587, 0.114, 0.0)


def test_locked_frames_refuse_styles(tmp_path):
    from argus_mint.metadata import CardStyle

    f = load_frame(_frame(tmp_path, style_locked=True))
    with pytest.raises(FrameError, match="can't be restyled"):
        compose(f, ART, {}, CardStyle.model_validate({"tint": {"colour": "#000000"}}))
    assert compose(f, ART, {}, CardStyle())  # a plain style is no style


@pytest.mark.parametrize("bad", ["/etc/passwd", "../secret.png", "a/../../b.png", "C:/x.png", "a\\b.png"])
def test_frame_files_must_stay_in_the_frame_directory(tmp_path, bad):
    with pytest.raises(FrameError, match="inside the frame's directory"):
        load_frame(_frame(tmp_path, overlay=bad))
    slot = {"x": 10, "y": 300, "width": 280, "height": 60, "font": bad}
    with pytest.raises(FrameError, match="inside the frame's directory"):
        load_frame(_frame(tmp_path, texts={"name": slot}))


def test_a_symlink_out_of_the_frame_directory_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.png").write_bytes(_png((300, 420), (1, 2, 3, 255), WINDOW))
    inside = tmp_path / "frame"
    inside.mkdir()
    (inside / "link.png").symlink_to(outside / "o.png")
    path = _frame(inside, overlay="link.png")
    with pytest.raises(FrameError, match="outside the frame's directory"):
        load_frame(path)


def test_unreadable_or_oversized_art_is_a_frame_error(tmp_path, monkeypatch):
    import argus_mint.frames as frames_mod

    f = load_frame(_frame(tmp_path))
    with pytest.raises(FrameError, match="^the render is 64x64"):
        monkeypatch.setattr(frames_mod, "MAX_ART_PIXELS", 63 * 63)
        compose(f, ART)
    monkeypatch.undo()
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # 64x64 is now a "decompression bomb"
    with pytest.raises(FrameError, match="not a readable image"):
        compose(f, ART)


def test_cover_resize_bounds_extreme_aspect_and_rejects_non_positive_dimensions(tmp_path, template_doc):
    """Extreme-aspect art under MAX_ART_PIXELS resizes only the cover crop to the window, never allocating
    an unbounded full-scale bitmap, and zero-dimension headers become FrameError."""
    from .test_cli import draft_args

    # 1x500_000 is 500k pixels (well under MAX_ART_PIXELS), yet scaling by 240x to cover a 240x240 window
    # would allocate a 240 x 120_000_000 (~115 GB) intermediate RGBA bitmap if not cropped in source space.
    tall = _png((1, 500_000), (10, 120, 220, 255))
    frame_path = _frame(tmp_path)
    f = load_frame(frame_path)
    out = Image.open(io.BytesIO(compose(f, tall))).convert("RGBA")
    assert out.size == (300, 420)
    assert out.getpixel((150, 150)) == (10, 120, 220, 255)

    t_path = tmp_path / "t.yaml"
    t_path.write_text(yaml.safe_dump(template_doc))
    tall_path = tmp_path / "tall.png"
    tall_path.write_bytes(tall)
    res = runner.invoke(
        app, draft_args(t_path, tmp_path / "d_tall", "--image", str(tall_path), "--frame", str(frame_path))
    )
    assert res.exit_code == 0, res.output

    zero_w = b"P5\n0 10\n255\n"
    with pytest.raises(FrameError):
        compose(f, zero_w)
    zero_path = tmp_path / "zero.pgm"
    zero_path.write_bytes(zero_w)
    res_zero = runner.invoke(
        app, draft_args(t_path, tmp_path / "d_zero", "--image", str(zero_path), "--frame", str(frame_path))
    )
    assert res_zero.exit_code == 1 and not isinstance(res_zero.exception, ZeroDivisionError)


def test_load_frame_refuses_directory_and_loop_symlinks(tmp_path):
    """safe_join rejects a symlink to the frame directory itself and symlink loops."""
    from argus_mint.frames import load_frame

    doc = {
        "id": "loop-frame",
        "version": 1,
        "status": "draft",
        "overlay": "overlay.png",
        "window": {"x": 0, "y": 0, "width": 10, "height": 10},
    }
    (tmp_path / "f.yaml").write_text(yaml.safe_dump(doc))
    (tmp_path / "overlay.png").symlink_to(tmp_path)  # resolves to the frame root itself
    with pytest.raises(FrameError, match="lies outside the frame's directory"):
        load_frame(tmp_path / "f.yaml")

    (tmp_path / "overlay.png").unlink()
    (tmp_path / "overlay.png").symlink_to(tmp_path / "b.png")
    (tmp_path / "b.png").symlink_to(tmp_path / "overlay.png")
    with pytest.raises(FrameError, match="lies outside the frame's directory"):
        load_frame(tmp_path / "f.yaml")

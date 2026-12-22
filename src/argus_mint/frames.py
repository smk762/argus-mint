"""Card frames: reviewed overlays composited onto a clean render before it is pinned.

A frame is a YAML file next to a PNG overlay (and optionally fonts). The overlay is
transparent inside its art ``window``. The render is scaled to cover the window and drawn
underneath, the overlay goes on top, then each text slot is filled: the card's name, its
bio, and whatever display text the consumer supplies (a class line, stats...). Text is
wrapped and shrunk to fit its slot, and clipped with an ellipsis if it still doesn't fit at
the slot's smallest size. Card text is drawn onto the image; none of it is sent to the image
model, so hard rule 1 is untouched.

Frames are reviewed like templates (hard rule 2): ``draft | approved | retired``, and only
``approved`` frames go on a minted card (:func:`require_approved`). Drafts may be used by
``argus-mint sample`` for review. A frame's :meth:`LoadedFrame.hash` covers its YAML (minus
``status``) and the bytes of its overlay and fonts, and is recorded in the card's provenance.

A teaser project may keep its own frames, in ``<projects>/<project>/frames/``. Their ids are
scoped by the project, ``<project>/<name>`` (e.g. ``example-teasers/harbour-feed``), and that is
how they are referenced, served and recorded: a global frame's id has no ``/``, so the two never
collide, and since the id is part of the hash a project's frame hashes as that project's. Where a
file lives decides its scope (:func:`frame_scope`): :func:`load_frame` refuses a scoped id in the
global directory, and an id in a project's directory that isn't scoped by that project.

Compositing needs Pillow (the ``frames`` extra). Apart from reading the frame's files this
module does no I/O.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from argus_cortex.fs import PathRefused, safe_join
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from argus_mint._codec import canonical, keccak256
from argus_mint.frame_effects import MAX_EFFECTS, Effect, apply_effects, check_window
from argus_mint.metadata import CardStyle, FrameRef, SlotStyle, Tint

__all__ = [
    "FRAME_ID_PATTERN",
    "Frame",
    "FrameError",
    "LoadedFrame",
    "Rect",
    "TextSlot",
    "check_style",
    "compose",
    "effect_sizes",
    "fit_text",
    "layout",
    "tint_matrix",
    "frame_files_of",
    "frame_scope",
    "load_frame",
    "project_frame_files",
    "require_approved",
]

_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"
_NAME = r"[a-z0-9][a-z0-9-]{0,63}"
# A global frame's id, or a project's frame: ``<project>/<name>``.
FRAME_ID_PATTERN = rf"^(?:{_NAME}/)?{_NAME}$"
_SLOT_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
SAFE_REL_PATH_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 ._-]*(?:/[A-Za-z0-9][A-Za-z0-9 ._-]*)*$"
MAX_ART_PIXELS = 8192 * 8192  # a template's largest render (templates.Template width/height)


def _inside_path(v: Any) -> Any:
    """A file path relative to the frame file that stays in its directory: no absolute path, drive,
    backslash or ``..`` (the frame's files are read, hashed and served back)."""
    if not isinstance(v, str):
        return v
    p = PurePosixPath(v)
    if not p.parts or "\\" in v or p.is_absolute() or ".." in p.parts or ":" in p.parts[0]:
        raise ValueError(f"{v!r} must be a path inside the frame's directory (relative, no '..')")
    return v


_COLOUR_PATTERN = r"^#[0-9a-fA-F]{6}$"
ELLIPSIS = "…"


class FrameError(ValueError):
    """A frame file is invalid, unusable for this card, or Pillow is missing."""


class Rect(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)

    def box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.x + self.width, self.y + self.height)


class TextSlot(Rect):
    """A box for one piece of card text.

    The text is drawn at ``size`` if it fits, else at the largest size down to ``min_size``
    that fits; with ``wrap`` it breaks across lines. If it doesn't fit even at ``min_size``,
    it is clipped and ends in an ellipsis.
    """

    font: str | None = Field(
        default=None, min_length=1, max_length=256, pattern=SAFE_REL_PATH_PATTERN
    )  # TTF/OTF path, relative to the frame file; Pillow's built-in font if unset
    size: int = Field(default=48, ge=6, le=512)
    min_size: int = Field(default=12, ge=6, le=512)
    colour: str = Field(default="#000000", pattern=_COLOUR_PATTERN)
    align: Literal["left", "center", "right"] = "center"
    valign: Literal["top", "middle"] = "middle"
    wrap: bool = False
    line_spacing: float = Field(default=1.15, ge=0.8, le=3.0)

    _font_inside = field_validator("font", mode="before")(_inside_path)

    @model_validator(mode="after")
    def _sizes(self) -> TextSlot:
        if self.min_size > self.size:
            raise ValueError("min_size is larger than size")
        return self


class Frame(BaseModel):
    """One version of a frame, as reviewed and recorded in its YAML file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=FRAME_ID_PATTERN)  # ``<project>/<name>`` for a project's frame
    version: int = Field(ge=1)
    status: Literal["draft", "approved", "retired"]
    approved_by: str | None = None
    approved_at: date | None = None
    overlay: str = Field(
        min_length=1, max_length=256, pattern=SAFE_REL_PATH_PATTERN
    )  # PNG path, relative to the frame file
    window: Rect
    # slot name -> box; "name" and "bio" are filled by argus-mint
    texts: dict[str, TextSlot] = Field(default_factory=dict)
    style_locked: bool = False  # true: owners can't restyle cards in this frame
    # applied in order to the art inside the window, before the overlay (argus_mint.frame_effects)
    effects: tuple[Effect, ...] = Field(default=(), max_length=MAX_EFFECTS)

    _overlay_inside = field_validator("overlay", mode="before")(_inside_path)

    @model_validator(mode="after")
    def _check(self) -> Frame:
        import re

        for slot in self.texts:
            if not re.fullmatch(_SLOT_PATTERN, slot):
                raise ValueError(f"text slot name {slot!r} must match {_SLOT_PATTERN}")
        if self.status != "draft" and (not self.approved_by or self.approved_at is None):
            raise ValueError(f"status {self.status!r} requires approved_by and approved_at (approval is a human step)")
        return self

    @property
    def project(self) -> str | None:
        """The project whose frame this is, or None for a global frame."""
        return self.id.split("/", 1)[0] if "/" in self.id else None


@dataclass(frozen=True)
class LoadedFrame:
    """A validated frame with its overlay and font bytes."""

    frame: Frame
    overlay: bytes
    size: tuple[int, int]  # the overlay's (width, height): the finished card's size
    fonts: dict[str, bytes] = field(default_factory=dict)  # by the path the frame names them with

    def hash(self) -> bytes:
        """keccak256 of the canonical frame (minus ``status``) plus its files' sha256.

        ``effects`` is left out while empty, so a frame without effects hashes as it did before
        they existed."""
        doc: dict[str, Any] = {
            "frame": self.frame.model_dump(
                mode="json", exclude={"status"} | ({"effects"} if not self.frame.effects else set())
            ),
            "overlay_sha256": hashlib.sha256(self.overlay).hexdigest(),
            "fonts_sha256": {p: hashlib.sha256(b).hexdigest() for p, b in sorted(self.fonts.items())},
        }
        return keccak256(canonical(doc))

    def ref(self) -> FrameRef:
        """What a card's provenance records about this frame."""
        return FrameRef(id=self.frame.id, version=self.frame.version, hash=self.hash())


def _pil() -> Any:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as e:  # pragma: no cover - depends on the environment
        raise FrameError('frames need Pillow: pip install "argus-mint[frames]"') from e
    return Image, ImageDraw, ImageFont


def frame_scope(path: Path) -> str | None:
    """The project a frame file belongs to, from where it lives: ``<project>/frames/<file>`` beside
    that project's ``project.yaml``. None for any other file: a global frame."""
    parent = Path(path).parent
    if parent.name == "frames" and (parent.parent / "project.yaml").is_file():
        return parent.parent.name
    return None


def project_frame_files(projects_dir: Path) -> list[Path]:
    """Every project's frame files: ``<projects_dir>/<project>/frames/*.yaml`` (not nested)."""
    projects_dir = Path(projects_dir)
    if not projects_dir.is_dir():
        return []
    out: list[Path] = []
    for d in sorted(p for p in projects_dir.iterdir() if p.is_dir() and (p / "project.yaml").is_file()):
        out += frame_files_of(d)
    return out


def frame_files_of(project_root: Path) -> list[Path]:
    """One project's frame files: ``<project_root>/frames/*.yaml`` (not nested)."""
    fdir = Path(project_root) / "frames"
    return sorted([*fdir.glob("*.yaml"), *fdir.glob("*.yml")]) if fdir.is_dir() else []


def load_frame(path: Path) -> LoadedFrame:
    """Load and validate a frame YAML file and the files it names.

    A frame in a project's ``frames/`` directory must be named ``<project>/<name>`` by that
    project; any other frame must not be scoped (:func:`frame_scope`).
    """
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise FrameError(f"{path}: not valid YAML: {e}") from e
    if not isinstance(raw, dict):
        raise FrameError(f"{path}: expected a mapping at the top level")
    try:
        frame = Frame.model_validate(raw)
    except ValidationError as e:
        raise FrameError(f"{path}: {e}") from e
    scope = frame_scope(path)
    if scope is None and frame.project is not None:
        raise FrameError(f"{path}: {frame.id} is a project's frame: it lives in <projects>/{frame.project}/frames/")
    if scope is not None and frame.project != scope:
        raise FrameError(f"{path}: a frame of project {scope} is named {scope}/<name>, not {frame.id!r}")

    base = path.parent.resolve()

    def read(rel: str) -> bytes:
        try:
            f = safe_join(base, rel, label=rel)
        except PathRefused:
            raise FrameError(f"{path}: {rel} lies outside the frame's directory") from None
        try:
            return f.read_bytes()
        except OSError as e:
            raise FrameError(f"{path}: cannot read {rel}: {e}") from e

    overlay = read(frame.overlay)
    fonts = {s.font: read(s.font) for s in frame.texts.values() if s.font}
    image_mod, _, font_mod = _pil()
    try:
        with image_mod.open(io.BytesIO(overlay)) as im:
            if im.format != "PNG":
                raise FrameError(f"{path}: overlay must be a PNG, got {im.format}")
            size = im.size
    except OSError as e:
        raise FrameError(f"{path}: overlay is not a readable image: {e}") from e
    for rel, data in fonts.items():
        try:
            font_mod.truetype(io.BytesIO(data), 12)
        except OSError as e:
            raise FrameError(f"{path}: {rel} is not a usable font: {e}") from e
    w, h = size
    for label, rect in (("window", frame.window), *frame.texts.items()):
        if rect.x + rect.width > w or rect.y + rect.height > h:
            raise FrameError(f"{path}: {label} {rect.box()} lies outside the {w}x{h} overlay")
    unusable = check_window(frame.effects, frame.window.width, frame.window.height)
    if unusable:
        raise FrameError(f"{path}: {'; '.join(unusable)}")
    return LoadedFrame(frame=frame, overlay=overlay, size=size, fonts=fonts)


def require_approved(f: LoadedFrame) -> LoadedFrame:
    """Return ``f`` if its frame is approved; a minted card may only use an approved frame."""
    if f.frame.status != "approved":
        raise FrameError(
            f"frame {f.frame.id} v{f.frame.version} is {f.frame.status}; only approved frames go on a card"
        )
    return f


LUMA = (0.299, 0.587, 0.114)


def tint_matrix(tint: Tint | None) -> tuple[float, ...]:
    """The 3x4 colour matrix of ``tint`` (row-major, offsets zero), as Pillow's ``convert`` takes it.

    Each channel moves toward ``colour`` scaled by the pixel's luma, by ``strength``: the
    texture survives, the hue changes. The browser applies the same numbers as an SVG
    ``feColorMatrix`` (with ``color-interpolation-filters="sRGB"``), so its preview matches.
    """
    if tint is None:
        return (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    s = tint.strength
    target = [int(tint.colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    rows: list[float] = []
    for channel, t in enumerate(target):
        row = [s * t * w for w in LUMA]
        row[channel] += 1 - s
        rows += [round(v, 6) for v in row] + [0.0]
    return tuple(rows)


def effect_sizes(size: int) -> dict[str, int]:
    """Pixel sizes of the text effects at font ``size``: shared with the browser preview."""
    return {
        "shadow": max(1, round(size * 0.06)),
        "outline": max(1, round(size * 0.05)),
        "glow": max(2, round(size * 0.18)),
    }


def check_style(f: LoadedFrame, style: CardStyle | None) -> None:
    """A style may only name the frame's slots, and only a frame that allows restyling."""
    if style is None or style.is_plain():
        return
    if f.frame.style_locked:
        raise FrameError(f"frame {f.frame.id} v{f.frame.version} can't be restyled")
    unknown = sorted(style.slots.keys() - f.frame.texts.keys())
    if unknown:
        raise FrameError(f"frame {f.frame.id} v{f.frame.version} has no text slot {unknown}")


def layout(f: LoadedFrame, texts: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Where each slot's text goes, exactly as :func:`compose` draws it.

    Per slot: the font file (or None for Pillow's built-in one), its size, ascent and descent,
    the effect sizes, and each line with its left ``x`` and top ``y`` (in overlay pixels).
    """
    _, draw_mod, font_mod = _pil()
    probe = draw_mod.Draw(_pil()[0].new("RGBA", (1, 1)))
    out: dict[str, dict[str, Any]] = {}
    for slot_name, text in sorted(texts.items()):
        if not text:
            continue
        slot = f.frame.texts[slot_name]
        font, lines = _place(f, font_mod, probe, slot, text)
        ascent, descent = font.getmetrics()
        out[slot_name] = {
            "font": slot.font,
            "size": font.size,
            "ascent": ascent,
            "descent": descent,
            "effects": effect_sizes(font.size),
            "lines": [{"text": t, "x": x, "y": y} for t, x, y in lines],
        }
    return out


def _place(
    f: LoadedFrame, font_mod: Any, draw: Any, slot: TextSlot, text: str
) -> tuple[Any, list[tuple[str, int, int]]]:
    """The fitted font and each line's text with its top-left position."""
    font_bytes = f.fonts.get(slot.font) if slot.font else None

    def load(size: int) -> Any:
        return font_mod.truetype(io.BytesIO(font_bytes), size) if font_bytes else font_mod.load_default(size)

    font, lines = fit_text(load, text, slot)
    ascent, descent = font.getmetrics()
    line_h = round((ascent + descent) * slot.line_spacing)
    block_h = line_h * (len(lines) - 1) + ascent + descent
    y = slot.y if slot.valign == "top" else slot.y + (slot.height - block_h) // 2
    placed = []
    for line in lines:
        width = font.getlength(line)
        x = {"left": slot.x, "center": slot.x + (slot.width - width) / 2, "right": slot.x + slot.width - width}[
            slot.align
        ]
        placed.append((line, round(x), y))
        y += line_h
    return font, placed


def compose(f: LoadedFrame, art: bytes, texts: dict[str, str] | None = None, style: CardStyle | None = None) -> bytes:
    """The finished card: ``art`` scaled to cover the window, the frame's ``effects`` applied to it
    there, the overlay on top, then ``texts``.

    ``texts`` maps the frame's slot names to the text drawn in them; a slot without text is
    left empty, and text for a slot the frame doesn't have is an error. ``style`` tints the
    overlay and sets each slot's colour, effect and background. Deterministic for a given
    Pillow version. Returns PNG bytes without ancillary metadata.
    """
    texts = {k: v for k, v in (texts or {}).items() if v}
    unknown = texts.keys() - f.frame.texts.keys()
    if unknown:
        raise FrameError(
            f"frame {f.frame.id} v{f.frame.version} has no text slot {sorted(unknown)}; "
            f"its slots: {sorted(f.frame.texts)}"
        )
    check_style(f, style)
    style = style or CardStyle()
    image_mod, draw_mod, font_mod = _pil()
    filter_mod = _filters()
    try:
        src = image_mod.open(io.BytesIO(art))
        if src.width * src.height > MAX_ART_PIXELS:
            raise FrameError(f"the render is {src.width}x{src.height}: larger than any template renders")
        src.load()
    except (OSError, ValueError, SyntaxError, image_mod.DecompressionBombError) as e:
        raise FrameError(f"the render is not a readable image: {e}") from e

    win = f.frame.window
    scale = max(win.width / src.width, win.height / src.height)
    scaled = src.convert("RGBA").resize(
        (max(win.width, round(src.width * scale)), max(win.height, round(src.height * scale))),
        image_mod.Resampling.LANCZOS,
    )
    left, top = (scaled.width - win.width) // 2, (scaled.height - win.height) // 2
    window_art = scaled.crop((left, top, left + win.width, top + win.height))
    if f.frame.effects:  # on the art's own pixels, inside the window only; noise seeded by the art's sha256
        window_art = apply_effects(window_art, f.frame.effects, hashlib.sha256(art).digest())
    card = image_mod.new("RGBA", f.size, (0, 0, 0, 0))
    card.paste(window_art, (win.x, win.y))
    overlay = image_mod.open(io.BytesIO(f.overlay)).convert("RGBA")
    if style.tint is not None:
        alpha = overlay.getchannel("A")
        overlay = overlay.convert("RGB").convert("RGB", tint_matrix(style.tint))
        overlay.putalpha(alpha)
    card = image_mod.alpha_composite(card, overlay)

    backgrounds = image_mod.new("RGBA", f.size, (0, 0, 0, 0))
    bg_draw = draw_mod.Draw(backgrounds)
    for slot_name, slot_style in sorted(style.slots.items()):
        bg = slot_style.background
        if bg is None:
            continue
        slot = f.frame.texts[slot_name]
        box = (
            slot.x - bg.padding,
            slot.y - bg.padding,
            slot.x + slot.width + bg.padding,
            slot.y + slot.height + bg.padding,
        )
        bg_draw.rounded_rectangle(box, radius=bg.radius, fill=_rgba(bg.colour, bg.opacity))
    card = image_mod.alpha_composite(card, backgrounds)

    draw = draw_mod.Draw(card)
    for slot_name, text in sorted(texts.items()):
        slot = f.frame.texts[slot_name]
        slot_style = style.slots.get(slot_name, SlotStyle())
        colour = slot_style.colour or slot.colour
        font, lines = _place(f, font_mod, draw, slot, text)
        sizes = effect_sizes(font.size)
        if slot_style.effect == "glow":
            glow = image_mod.new("RGBA", f.size, (0, 0, 0, 0))
            glow_draw = draw_mod.Draw(glow)
            for line, x, y in lines:
                glow_draw.text((x, y), line, font=font, fill=slot_style.effect_colour, anchor="la",
                               stroke_width=sizes["outline"], stroke_fill=slot_style.effect_colour)  # fmt: skip
            card = image_mod.alpha_composite(card, glow.filter(filter_mod.GaussianBlur(sizes["glow"])))
            draw = draw_mod.Draw(card)
        for line, x, y in lines:
            if slot_style.effect == "shadow":
                d = sizes["shadow"]
                draw.text((x + d, y + d), line, font=font, fill=slot_style.effect_colour, anchor="la")
            if slot_style.effect == "outline":
                draw.text((x, y), line, font=font, fill=colour, anchor="la",
                          stroke_width=sizes["outline"], stroke_fill=slot_style.effect_colour)  # fmt: skip
            else:
                draw.text((x, y), line, font=font, fill=colour, anchor="la")

    out = io.BytesIO()
    card.save(out, format="PNG", optimize=False, compress_level=6)
    return out.getvalue()


def _rgba(hex_colour: str, opacity: float) -> tuple[int, int, int, int]:
    return (*(int(hex_colour[i : i + 2], 16) for i in (1, 3, 5)), round(opacity * 255))  # type: ignore[return-value]


def _filters() -> Any:
    from PIL import ImageFilter

    return ImageFilter


def fit_text(load: Any, text: str, slot: TextSlot) -> tuple[Any, list[str]]:
    """The font and lines for ``text`` in ``slot``: the largest size that fits, else clipped at ``min_size``.

    ``load(size)`` returns a font at that size.
    """
    text = " ".join(text.split())
    for size in range(slot.size, slot.min_size - 1, -1):
        font = load(size)
        lines = _wrap(font, text, slot.width) if slot.wrap else [text]
        if _fits(font, lines, slot):
            return font, lines
    font = load(slot.min_size)
    lines = _wrap(font, text, slot.width) if slot.wrap else [text]
    ascent, descent = font.getmetrics()
    line_h = round((ascent + descent) * slot.line_spacing)
    max_lines = max(1, 1 + (slot.height - ascent - descent) // line_h) if slot.wrap else 1
    kept = lines[:max_lines]
    kept[-1] = _ellipsize(font, " ".join([kept[-1], *lines[max_lines:]]), slot.width)
    return font, kept


def _fits(font: Any, lines: list[str], slot: TextSlot) -> bool:
    ascent, descent = font.getmetrics()
    line_h = round((ascent + descent) * slot.line_spacing)
    height = line_h * (len(lines) - 1) + ascent + descent
    return height <= slot.height and all(font.getlength(line) <= slot.width for line in lines)


def _wrap(font: Any, text: str, width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if current and font.getlength(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _ellipsize(font: Any, text: str, width: int) -> str:
    """``text`` cut back to fit ``width`` with a trailing ellipsis (at a word boundary when possible)."""
    if font.getlength(text) <= width:
        return text
    words = text.split(" ")
    while len(words) > 1 and font.getlength(" ".join(words) + ELLIPSIS) > width:
        words.pop()
    clipped = " ".join(words).rstrip(",;:—-")
    while clipped and font.getlength(clipped + ELLIPSIS) > width:
        clipped = clipped[:-1]
    return clipped + ELLIPSIS

"""Capture a frame overlay from a local HTML page, and write the frame's YAML beside it.

An overlay can be built as HTML and CSS (by hand, or from a framework-free component kit
vendored into the frame's source directory at a pinned commit, with its licence). This renders
the page to a transparent PNG at the frame's size with Playwright's Chromium, then writes the
frame YAML: the window and text slots from a small JSON spec, plus a comment header recording
how to rebuild the overlay. Comments aren't part of a frame's hash, so recording them changes
no hash; the PNG's bytes are what the hash covers.

    uv run --with playwright python scripts/capture_frame.py SPEC.json

The spec (JSON; paths relative to it)::

    {
      "html": "overlay.html",                       # the page; it may load only local files
      "png": "../harbour-feed-v1.png",              # the overlay to write
      "yaml": "../harbour-feed-v1.yaml",            # the frame to write (or update, while a draft)
      "width": 1024, "height": 1024,                # the overlay's size, in CSS pixels at scale 1
      "kit": {"name": "monohud", "commit": "<sha>", "license": "MIT"},   # optional: what the page vendors
      "frame": {"id": "<project>/<name>", "version": 1, "window": {...}, "texts": {...}, "style_locked": true}
    }

``frame`` is everything in the YAML but ``status`` (always ``draft``: approval is a review
step), ``overlay`` (the PNG's name) and the approval fields. An approved or retired frame is
never overwritten: a change is a new version, a new file.

No network: the page is opened from ``file://`` and every other request is refused, so a page
that reaches for a CDN fails to capture rather than capture something unrecorded. Recorded in
the YAML's header: the sha256 of the HTML and of every local file the page loaded (its CSS,
fonts, images), the kit's name and commit, and the Playwright and Chromium versions.

Playwright isn't a dependency of argus-mint (not even a test one): the renderer is injectable,
and the tests pass a stub. Install it for a capture with ``uv run --with playwright …`` and
``uv run --with playwright playwright install chromium-headless-shell``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import stat
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import yaml
from argus_cortex.hashing import sha256_hex

INSTALL = (
    "capture_frame needs Playwright, which argus-mint doesn't depend on. Run it with\n"
    "  uv run --with playwright python scripts/capture_frame.py SPEC.json\n"
    "after installing its browser once:\n"
    "  uv run --with playwright playwright install chromium-headless-shell"
)


class CaptureError(RuntimeError):
    """The spec, the page or the frame it would write is unusable."""


@dataclass
class Rendered:
    """What a renderer returns: the PNG, the sha256 of each local file as the page got it (the page itself
    included), and what rendered it."""

    png: bytes
    loaded: dict[Path, str] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)  # e.g. {"playwright": "1.65.1", "chromium": "158…"}


Renderer = Callable[[Path, int, int], Rendered]


def _inside(path: Path, roots: Sequence[Path]) -> bool:
    """True when ``path`` is under one of ``roots``, both resolved first, so ``..`` and symlinks can't step out."""
    path = Path(path).resolve()
    return any(path.is_relative_to(Path(root).resolve()) for root in roots)


# The kinds of file a page renders from: itself (and a frame of its own), stylesheets, scripts, fonts
# and images. A key, a keystore (JSON), a .env or anything else beside the page is never served.
# Each is served with its content type.
PAGE_ASSETS = {
    ".html": "text/html", ".htm": "text/html", ".css": "text/css",
    ".js": "text/javascript", ".mjs": "text/javascript",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".avif": "image/avif", ".svg": "image/svg+xml",
}  # fmt: skip


def _open_nofollow(path: Path) -> int:
    """A descriptor for the absolute ``path``, opened one component at a time from the directory before
    it, none of them followed if it is a symlink: ``O_NOFOLLOW`` alone guards only the last one, so a
    directory on the way swapped for a symlink after the check would otherwise still be followed. Directories
    are opened with ``O_PATH`` where there is one, which needs only the search permission walking a path needs."""
    nofollow, nonblock = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_NONBLOCK", 0)
    walk = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0)
    *dirs, name = Path(path).parts
    dfd = os.open(dirs[0], walk)
    try:
        for part in dirs[1:]:
            nxt = os.open(part, walk | nofollow, dir_fd=dfd)
            os.close(dfd)
            dfd = nxt
        return os.open(name, os.O_RDONLY | nofollow | nonblock, dir_fd=dfd)
    finally:
        os.close(dfd)


def _read_checked(path: Path) -> bytes | None:
    """``path``'s bytes (absolute, resolved), read through one descriptor opened without following a
    symlink at any component (:func:`_open_nofollow`); None if it is missing. Raises OSError if it is no
    longer the regular file that was checked (it, or a directory on the way, is now a symlink; a FIFO)."""
    try:
        fd = _open_nofollow(path)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return f.read()


def _router(allowed: Sequence[Path], loaded: dict[Path, str], refused: list[str]) -> Callable[[Any], None]:
    """The Playwright route handler: a ``file://`` request for a page asset (``PAGE_ASSETS``) inside
    ``allowed`` is answered with that file.

    The path is resolved once; that one path is checked, read once (without following a symlink at any
    component, so a file or directory swapped for one after the check is refused, not followed),
    recorded in ``loaded`` with its sha256, and its bytes are served (``fulfill(body=…)``): Chromium never reads the request's own path, and nothing
    reopens the file by name. Anything else is recorded in ``refused`` and aborted.
    """

    def route(r: Any) -> None:
        url = r.request.url
        parsed = urlparse(url)
        if parsed.scheme == "file":
            try:
                path = Path(unquote(parsed.path)).resolve()
            except (OSError, RuntimeError, ValueError):  # a %00 in it; a symlink loop (RuntimeError before 3.13)
                refused.append(url)
                r.abort()
                return
            if path.suffix.lower() in PAGE_ASSETS and _inside(path, allowed):
                try:
                    data = _read_checked(path)
                except OSError:  # no longer the file that was checked: refused below
                    pass
                else:
                    if data is None:  # missing: it fails to load, as it would have from disk
                        r.abort()
                    else:
                        loaded[path] = sha256_hex(data)
                        r.fulfill(status=200, body=data, content_type=PAGE_ASSETS[path.suffix.lower()])
                    return
        refused.append(url)
        r.abort()

    return route


def playwright_render(html: Path, width: int, height: int, roots: Sequence[Path] = ()) -> Rendered:
    """Render ``html`` at ``width`` x ``height`` (scale 1) to a PNG with a transparent background.

    The page may load local files only of the kinds a page renders (``PAGE_ASSETS``: stylesheets,
    scripts, fonts, images) and only from its own directory and ``roots`` (resolved, so ``..`` and
    symlinks can't step out): anything else, a key, keystore or ``.env`` beside it included, is refused.
    """
    try:
        from importlib.metadata import version

        from playwright.sync_api import sync_playwright
    except ImportError:
        raise CaptureError(INSTALL) from None
    loaded: dict[Path, str] = {}
    refused: list[str] = []
    allowed = [html.resolve().parent, *(Path(r).resolve() for r in roots)]
    route = _router(allowed, loaded, refused)

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # the browser isn't installed
            raise CaptureError(f"{e}\n\n{INSTALL}") from e
        try:
            ctx = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
            ctx.route("**/*", route)
            # Playwright's route() never sees a WebSocket.
            ctx.route_web_socket("**/*", lambda ws: (refused.append(ws.url), ws.close()))
            page = ctx.new_page()
            page.goto(html.resolve().as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            png = page.screenshot(omit_background=True, full_page=False, animations="disabled")
            chromium = browser.version
        finally:
            browser.close()
    if refused:
        raise CaptureError(
            f"{html}: the page asked for {sorted(set(refused))}; only files in {sorted(map(str, allowed))} may be used"
        )
    return Rendered(png=png, loaded=loaded, versions={"playwright": version("playwright"), "chromium": chromium})


def _clean_png(png: bytes, width: int, height: int) -> bytes:
    """The capture as RGBA, at the spec's size, saved with no ancillary chunks."""
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        if im.size != (width, height):
            raise CaptureError(f"the capture is {im.size[0]}x{im.size[1]}, not {width}x{height}")
        rgba = im.convert("RGBA")
    rgba.info = {}  # convert() keeps the source's info (an ICC profile, a dpi), which save() would write back
    out = io.BytesIO()
    rgba.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _rel(yaml_path: Path, p: Path) -> str:
    return Path(os.path.relpath(p, yaml_path.parent)).as_posix()


def _header(spec_path: Path, yaml_path: Path, html: Path, sources: dict[str, str], kit: dict | None,
            versions: dict[str, str]) -> str:  # fmt: skip
    rel = partial(_rel, yaml_path)
    lines = [
        "# Captured by scripts/capture_frame.py; to rebuild the overlay:",
        f"#   uv run --with playwright python scripts/capture_frame.py {rel(spec_path)}",
        "# (paths here are relative to this file). Not part of the frame's hash: the overlay's bytes are.",
        f"# capture.html: {rel(html)}",
        f"# capture.html_sha256: {sources[rel(html)]}",
    ]
    lines += [f"# capture.source: {name} sha256 {digest}" for name, digest in sorted(sources.items())]
    if kit:
        lines.append(
            f"# capture.kit: {kit.get('name')} @ {kit.get('commit') or 'unpinned'}"
            + (f" ({kit['license']})" if kit.get("license") else "")
        )
    else:
        lines.append("# capture.kit: none (the page's own CSS)")
    lines += [f"# capture.{k}: {v}" for k, v in sorted(versions.items())]
    return "\n".join(lines) + "\n"


def _frame_yaml(header: str, frame: dict[str, Any], png_name: str) -> str:
    doc: dict[str, Any] = {"id": frame["id"], "version": frame["version"], "status": "draft", "overlay": png_name}
    doc |= {k: v for k, v in frame.items() if k not in ("id", "version", "status", "overlay")}

    def flow(v: Any) -> str:
        return yaml.safe_dump(v, default_flow_style=True, sort_keys=False, allow_unicode=True, width=10**6).strip()

    out = []
    for k, v in doc.items():  # as the hand-written frames are laid out: a box per line
        if isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
            out.append(f"{k}:")
            out += [f"  {name}: {flow(box)}" for name, box in v.items()]
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):  # effects: one per line
            out.append(f"{k}:")
            out += [f"  - {flow(x)}" for x in v]
        elif isinstance(v, (dict, list)):
            out.append(f"{k}: {flow(v)}")
        else:
            out.append(yaml.safe_dump({k: v}, allow_unicode=True, width=10**6).strip())
    body = "\n".join(out) + "\n"
    # Keys go in as written (to keep the hand-written layout), so check they read back as themselves:
    # a key YAML reads as another type (`on`, `no`) or as structure (`a: b`, `#`) is refused.
    try:
        faithful = yaml.safe_load(body) == doc
    except yaml.YAMLError:
        faithful = False
    if not faithful:
        raise CaptureError("the frame's keys aren't plain names: YAML would read them back as something else")
    return header + body


def load_spec(spec_path: Path) -> dict[str, Any]:
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as e:  # ValueError: bad JSON, or bytes that aren't UTF-8
        raise CaptureError(f"{spec_path}: {e}") from e
    if not isinstance(spec, dict):
        raise CaptureError(f"{spec_path}: the spec is a JSON object")
    missing = sorted({"html", "png", "yaml", "width", "height", "frame"} - spec.keys())
    if missing:
        raise CaptureError(f"{spec_path}: missing {missing}")
    frame = spec["frame"]
    if not isinstance(frame, dict):
        raise CaptureError(f"{spec_path}: frame is a JSON object")
    reserved = sorted({"status", "overlay", "approved_by", "approved_at"} & frame.keys())
    if reserved:
        raise CaptureError(f"{spec_path}: frame may not set {reserved} (the script writes them; approval is a review)")
    if not {"id", "version", "window"} <= frame.keys():
        raise CaptureError(f"{spec_path}: frame needs id, version and window")
    if not (type(spec["width"]) is int and type(spec["height"]) is int) or min(spec["width"], spec["height"]) < 1:
        raise CaptureError(f"{spec_path}: width and height are positive integers")
    return spec


def _same_file(frame_dir: Path, overlay: Any, png_path: Path) -> bool:
    """Does a frame in ``frame_dir`` whose ``overlay`` is this name use ``png_path``? Resolved as the frame
    loader resolves it (relative to the frame), and compared as files where both exist, so ``./x.png``,
    ``sub/../x.png`` or, on a case-insensitive disk, ``X.PNG`` is the same overlay."""
    if not isinstance(overlay, str) or not overlay:
        return False
    try:
        theirs, ours = (frame_dir / overlay).resolve(), png_path.resolve()
        if theirs == ours:
            return True
        return theirs.exists() and ours.exists() and os.path.samefile(theirs, ours)
    except (OSError, RuntimeError, ValueError):  # a symlink loop (RuntimeError before 3.13), a NUL in the name
        return False


def capture(spec_path: Path, renderer: Renderer | None = None) -> tuple[Path, Path]:
    """Render the spec's page and write its overlay PNG and frame YAML; return their paths.

    The default renderer is Playwright, letting the page load files from its own directory and the
    frame's (its shared fonts); a file the page loaded from anywhere else is refused.

    The YAML is validated with :func:`argus_mint.frames.load_frame` before it replaces anything;
    on failure the files are left as they were.
    """
    from argus_mint.frames import FrameError, load_frame

    spec_path = Path(spec_path).resolve()
    spec = load_spec(spec_path)
    base = spec_path.parent
    html = (base / spec["html"]).resolve()
    png_path = (base / spec["png"]).resolve()
    yaml_path = (base / spec["yaml"]).resolve()
    if not html.is_file():
        raise CaptureError(f"{html}: no such page")
    if png_path.parent != yaml_path.parent:
        raise CaptureError("the PNG and the YAML go in the same directory (a frame names its overlay beside it)")
    if yaml_path.is_file():
        try:
            current = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError) as e:
            raise CaptureError(
                f"{yaml_path.name} can't be read or parsed ({e}), so whether it is reviewed is unknown"
            ) from e
        if not isinstance(current, dict) or current.get("status", "draft") != "draft":
            raise CaptureError(
                f"{yaml_path.name} is {current.get('status') if isinstance(current, dict) else 'not a frame'}: "
                "an approved or retired frame never changes; capture a new version instead"
            )
    # Nor does the overlay of one: a spec copied for a new version that still names the old PNG
    # would change an approved frame's bytes, and so its hash.
    for other in sorted([*yaml_path.parent.glob("*.yaml"), *yaml_path.parent.glob("*.yml")]):
        if other == yaml_path:
            continue
        # Fail closed: a sibling that can't be read, or that doesn't parse but names this PNG, may be
        # a reviewed frame whose overlay this would overwrite.
        try:
            raw = other.read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            raise CaptureError(
                f"{other.name} can't be read ({e}), so it may be a reviewed frame naming {png_path.name}"
            ) from e
        try:
            doc = yaml.safe_load(raw)
        except yaml.YAMLError as e:
            if png_path.name.lower() in raw.lower():  # in any spelling: "./x.png", "sub/../X.PNG"
                raise CaptureError(
                    f"{other.name} names {png_path.name} but doesn't parse, so whether it is reviewed is unknown"
                ) from e
            continue
        if (
            isinstance(doc, dict)
            and _same_file(other.parent, doc.get("overlay"), png_path)
            and doc.get("status", "draft") != "draft"
        ):
            raise CaptureError(
                f"{png_path.name} is the overlay of {other.name}, which is {doc.get('status')}: "
                "an approved or retired frame's overlay never changes; name a new PNG"
            )

    width, height = spec["width"], spec["height"]
    roots = (html.parent, yaml_path.parent)
    out = (renderer or partial(playwright_render, roots=roots))(html, width, height)
    png = _clean_png(out.png, width, height)

    rel = partial(_rel, yaml_path)
    sources: dict[str, str] = {}
    for f, digest in out.loaded.items():
        f = f.resolve()
        if not _inside(f, roots):
            raise CaptureError(f"the page loaded {f}, outside {sorted(map(str, roots))}; nothing was written")
        sources[rel(f)] = digest
    header = _header(spec_path, yaml_path, html, sources, spec.get("kit"), out.versions)
    text = _frame_yaml(header, spec["frame"], png_path.name)

    old_png = png_path.read_bytes() if png_path.is_file() else None
    tmp: Path | None = None
    replaced = False
    try:  # from the first write on: whatever fails (a write, stat, mkstemp), the finally below puts the PNG back
        _swap_in(png_path, png)
        # mkstemp makes the file 0600: give it the old YAML's mode, or the PNG's (just written, so the umask's).
        mode = (yaml_path if yaml_path.is_file() else png_path).stat().st_mode & 0o777
        fd, tmp_name = tempfile.mkstemp(dir=yaml_path.parent, prefix=f".{yaml_path.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            load_frame(tmp)
        except FrameError as e:
            raise CaptureError(f"the frame doesn't validate, so nothing was written: {e}") from e
        os.replace(tmp, yaml_path)
        replaced = True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        if not replaced:  # whatever stopped it, the PNG goes back as it was
            if old_png is None:
                png_path.unlink(missing_ok=True)
            else:
                _swap_in(png_path, old_png)
    return png_path, yaml_path


def _swap_in(path: Path, data: bytes) -> None:
    """Write ``data`` beside ``path`` and rename it over it, so a failed write never truncates the file there.

    The new file keeps the old one's mode, or gets the umask's when there was none.
    """
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        staged.write_bytes(data)
        if path.is_file():
            os.chmod(staged, path.stat().st_mode & 0o777)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("spec", type=Path, help="the capture spec (JSON)")
    args = ap.parse_args(argv)
    try:
        png, frame = capture(args.spec)
    except CaptureError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps({"png": str(png), "yaml": str(frame), "png_sha256": sha256_hex(png.read_bytes())}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

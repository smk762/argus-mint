"""HTTP routes for teaser projects: list, read, author (draft files only), check and review.

Authoring is the one place prompt text reaches argus-mint from a client, so it is held tight:

- only the moderator writes, and only ``draft`` files (an approved or retired file never
  changes except the server-written ``guard`` block, left out of the hash; the author saves
  a new version);
- every save is checked: the file's schema, the project's cross-file problems, the private
  spoiler list (reported by rule number only) and SingGuard, through darkroom's text pre-flight
  under the project's own policy;
- SingGuard's verdicts are stored in the file itself (its ``guard`` block, left out of its hash).
  A verdict counts while the text and the policy are the ones it judged, so a restart keeps it
  and an edit or a new policy drops it;
- approval is refused while a spoiler rule matches, or while any of the file's texts lacks a
  passing verdict; with no darkroom configured, a missing verdict can't be made, so that file
  can't be approved;
- teaser links (``teasers/<project>-v<n>.json``) are reviewed like the rest, and are approved
  only when every file they link is approved and nothing in them is wrong;
- nothing renders from a file until it is approved (hard rule 2); renders are another module's.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any

import structlog
import yaml
from argus_cortex.fs import is_safe_name, write_atomic
from argus_cortex.hashing import sha256_hex
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ValidationError

from argus_mint._codec import hex0x
from argus_mint.catalogue import CatalogueError, record_decision, record_guard
from argus_mint.darkroom import DarkroomError
from argus_mint.frames import frame_files_of
from argus_mint.projects import (
    REVIEW_KEYS,
    GuardVerdict,
    Identity,
    Line,
    Pose,
    Project,
    ProjectBundle,
    ProjectError,
    Scene,
    TeaserLinks,
    file_strings,
    fresh_verdicts,
    load_bundle,
    load_identity,
    load_line,
    load_pose,
    load_project,
    load_scene,
    load_teasers,
    problems,
    teaser_problems,
)
from argus_mint.references import ConsentStore, reference_problems
from argus_mint.spoilers import SpoilerList
from argus_mint.wire import (
    CatalogueDecision,
    ProjectChecks,
    ProjectDetail,
    ProjectFile,
    ProjectList,
    ProjectSummary,
    SavedProjectFile,
    SaveProjectFile,
    TextCheck,
)

log = structlog.get_logger()

# A project, scene or identity id: a directory name under the projects root. Checked by argus-cortex's safe_name
# with this pattern in place of its default, which also takes capitals, "." and "_", and up to 128 characters.
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def is_id(value: object) -> bool:
    """Whether *value* is a project, scene or identity id: lower-case letters, digits and hyphens, at most 64."""
    return isinstance(value, str) and is_safe_name(value, pattern=_ID)


class _Kind:
    def __init__(self, subdir: str | None, loader: Callable[[Path], Any], model: type[BaseModel], ext: str = "yaml"):
        self.subdir = subdir  # None: project.yaml at the project's root
        self.loader = loader
        self.model = model
        self.ext = ext


KINDS: dict[str, _Kind] = {
    "project": _Kind(None, load_project, Project),
    "identity": _Kind("identities", load_identity, Identity),
    "scene": _Kind("scenes", load_scene, Scene),
    "line": _Kind("lines", load_line, Line),
    "pose": _Kind("poses", load_pose, Pose, ext="json"),
    "teasers": _Kind("teasers", load_teasers, TeaserLinks, ext="json"),
}
_OWN_ID = ("project", "teasers")  # kinds whose id is the project's own


def _doc(obj: BaseModel) -> dict[str, Any]:
    doc = obj.model_dump(mode="json")
    if not doc.get("guard"):
        doc.pop("guard", None)
    return doc


def _file_text(path: Path, obj: BaseModel) -> str:
    if path.suffix == ".json":
        return json.dumps(_doc(obj), indent=2, ensure_ascii=False) + "\n"
    return yaml.safe_dump(_doc(obj), sort_keys=False, allow_unicode=True, width=100)


def project_bundle(projects_dir: Path, pid: str) -> ProjectBundle:
    """Load project ``pid``, or raise the 404 or 422 a route answers with."""
    if not is_id(pid) or not (projects_dir / pid / "project.yaml").is_file():
        raise HTTPException(404, f"no project {pid!r}")
    try:
        return load_bundle(projects_dir / pid)
    except ProjectError as e:
        raise HTTPException(422, str(e)) from e


def add_project_routes(
    app: FastAPI,
    *,
    projects_dir: Path,
    spoilers: SpoilerList,
    darkroom: Any,
    require_token: Callable[[str | None], None],
    lock: threading.Lock,
    frame_keys: Callable[[], set[tuple[str, int]]],
    approved_frames: Callable[[], set[tuple[str, int]]],
    consent_dir: Path | None = None,
    vouch: Callable[[str, Identity], str | None] | None = None,
) -> Callable[[str, str, str, int, dict[str, Any]], SavedProjectFile]:
    """Add the routes; returns the save function (``save(pid, kind, id, version, doc)``) the
    route uses, so a training run's pin saves its draft identity through the same checks.

    ``vouch(pid, identity)``: why an identity's pinned LoRA may not be approved (no passing
    training run pinned it), or None.
    """
    bundle = partial(project_bundle, projects_dir)
    can_guard = hasattr(darkroom, "check_text")
    consent = ConsentStore(consent_dir) if consent_dir is not None else None

    def identity_problems(b: ProjectBundle) -> list[str]:
        """Reference provenance and consent, checked now (a release can expire or be revoked)."""
        now = datetime.now(UTC)
        return [p for ident, _ in b.identities.values() if ident.status != "retired"
                for p in reference_problems(ident, consent, at=now)]  # fmt: skip

    def table(b: ProjectBundle, kind: str) -> dict[tuple[str, int], tuple[Any, Path]]:
        if kind == "project":
            return {b.project.key: (b.project, b.root / "project.yaml")}
        tables = {"identity": b.identities, "scene": b.scenes, "line": b.lines, "pose": b.poses, "teasers": b.teasers}
        return tables[kind]

    def project_file(b: ProjectBundle, kind: str, obj: Any, path: Path) -> ProjectFile:
        return ProjectFile(
            kind=kind,  # type: ignore[arg-type]
            id=obj.id,
            version=obj.version,
            status=obj.status,
            hash=hex0x(obj.hash()),
            file=path.relative_to(b.root).as_posix(),
            doc=_doc(obj),
        )

    def judge(texts: list[tuple[str, str]], policy: str) -> list[GuardVerdict]:
        """New verdicts on ``texts`` (darkroom's text pre-flight under ``policy``); none without a darkroom."""
        if not can_guard:
            return []
        now = datetime.now(UTC)
        out = []
        for f, text in texts:
            try:
                passed, detail = darkroom.check_text(text, policy=policy)
            except DarkroomError as e:
                raise HTTPException(502, str(e)) from e
            out.append(
                GuardVerdict(
                    field=f,
                    sha256=sha256_hex(text.encode()),
                    policy=policy,
                    passed=passed,
                    detail=detail,
                    checked_at=now,
                )
            )
        return out

    def merged(obj: Any, new: list[GuardVerdict], policy: str) -> tuple[GuardVerdict, ...]:
        """The file's verdicts that still hold, plus ``new``: stale ones are dropped."""
        fresh, _ = fresh_verdicts(obj, policy)
        by_field = {**fresh, **{v.field: v for v in new}}
        return tuple(by_field[f] for f, _ in obj.guarded_texts() if f in by_field)

    def text_checks(kind: str, obj: Any, policy: str) -> list[TextCheck]:
        fresh, _ = fresh_verdicts(obj, policy)
        label = f"{kind} {obj.id} v{obj.version}"
        return [TextCheck(field=f"{label}: {f}", passed=v.passed, detail=v.detail) for f, v in fresh.items()]

    def frame_texts(b: ProjectBundle) -> list[str]:
        """The project's own frame files as raw text: every string in the YAML and its comments
        (a capture's comments name its sources). Text drawn into an overlay PNG can't be read here."""
        return [f.read_text(encoding="utf-8", errors="replace") for f in frame_files_of(b.root)]

    def checks(
        b: ProjectBundle, files: list[tuple[str, Any]], *, with_frames: bool = False, public: bool = False
    ) -> ProjectChecks:
        # A public read hides draft files, so bundle-wide problems, consent status and spoiler hits in the project's
        # frame files (drafts among them) stay with the moderator.
        if public:
            found: list[str] = []
        else:
            try:
                found = problems(b, frame_keys())
            except HTTPException as e:  # a broken frames directory: report it, don't hide the project's own
                found = [f"frames can't be listed: {e.detail}"]
            found += identity_problems(b)
        policy = b.project.policy
        return ProjectChecks(
            problems=found,
            spoiler_rules=spoilers.hits(
                *(s for _, obj in files for s in file_strings(_doc(obj))),
                *(frame_texts(b) if with_frames and not public else []),
            ),
            guard=[c for kind, obj in files for c in text_checks(kind, obj, policy)],
            guard_ran=can_guard,
        )

    def all_files(b: ProjectBundle) -> list[tuple[str, Any]]:
        return [(kind, obj) for kind in KINDS for obj, _ in table(b, kind).values()]

    def moderator_read(authorization: str | None) -> bool:
        """True when the caller sent the moderator token. A missing header is a public read."""
        if not authorization:
            return False
        require_token(authorization)
        return True

    @app.get("/projects")
    def list_projects(authorization: Annotated[str | None, Header()] = None) -> ProjectList:
        moderator = moderator_read(authorization)
        out: list[ProjectSummary] = []
        if projects_dir.is_dir():
            # nosemgrep: handler-scans-all - the answer is every project; each request parses every project.yaml, so cache by mtime if projects grow
            for d in sorted(p for p in projects_dir.iterdir() if p.is_dir() and is_id(p.name)):
                if not (d / "project.yaml").is_file():
                    continue
                try:
                    p = load_project(d / "project.yaml")
                except ProjectError:
                    log.warning("project_invalid", project=d.name)
                    continue
                if not moderator and (p.status == "draft" or spoilers.hits(*file_strings(_doc(p)))):
                    continue
                out.append(ProjectSummary(id=d.name, title=p.title, status=p.status))
        return ProjectList(projects=out)

    def public_doc(doc: dict[str, Any]) -> dict[str, Any]:
        """A project file for anyone: of a reference to a real person, only that it is one. Its file name, image hash and
        source can lead to them as well as the subject's name can."""
        refs = doc.get("references")
        if not isinstance(refs, list):
            return doc
        out = dict(doc)
        cleaned = []
        for ref in refs:
            if not isinstance(ref, dict):
                cleaned.append(ref)
                continue
            prov = ref.get("provenance")
            if isinstance(prov, dict) and (
                prov.get("kind") == "consented" or prov.keys() & {"subject", "release_sha256"}
            ):
                ref = {"provenance": {"kind": prov.get("kind")}}
            cleaned.append(ref)
        out["references"] = cleaned
        return out

    @app.get("/projects/{pid}")
    def get_project(pid: str, authorization: Annotated[str | None, Header()] = None) -> ProjectDetail:
        b = bundle(pid)
        moderator = moderator_read(authorization)
        files = []
        visible: list[tuple[str, Any]] = []
        for kind in KINDS:
            for obj, path in table(b, kind).values():
                if not moderator and (obj.status == "draft" or spoilers.hits(*file_strings(_doc(obj)))):
                    continue
                item = project_file(b, kind, obj, path)
                if not moderator:
                    item = item.model_copy(update={"doc": public_doc(item.doc)})
                files.append(item)
                visible.append((kind, obj))
        shown = all_files(b) if moderator else visible
        return ProjectDetail(id=pid, files=files, checks=checks(b, shown, with_frames=True, public=not moderator))

    @app.post("/projects/{pid}/files/{kind}/{item_id}/{version}")
    def save_file(
        pid: str,
        kind: str,
        item_id: str,
        version: int,
        body: SaveProjectFile,
        authorization: Annotated[str | None, Header()] = None,
    ) -> SavedProjectFile:
        require_token(authorization)
        return save(pid, kind, item_id, version, body.doc)

    def save(
        pid: str, kind: str, item_id: str, version: int, given_doc: dict[str, Any], *, create: bool = False
    ) -> SavedProjectFile:
        """Save a draft. ``create`` refuses to replace one that is already there."""
        if kind not in KINDS:
            raise HTTPException(404, f"no project file kind {kind!r}")
        if not is_id(pid):
            raise HTTPException(404, f"no project {pid!r}")
        root = projects_dir / pid
        if not is_id(item_id) or version < 1:
            raise HTTPException(422, "an id is lower-case letters, digits and hyphens, and a version is 1 or more")
        if kind in _OWN_ID and item_id != pid:
            raise HTTPException(422, f"a {kind} file's id is the project's own ({pid})")
        given = [k for k in REVIEW_KEYS if k in given_doc]
        if given:
            raise HTTPException(422, f"a saved file is a draft, checked here: leave out {', '.join(given)}")
        for key, want in (("id", item_id), ("version", version), *((("project", pid),) if kind != "project" else ())):
            if key in given_doc and given_doc[key] != want:
                raise HTTPException(422, f"`{key}` is {given_doc[key]!r} in the file but {want!r} in the path")
        doc = {"id": item_id, "version": version, "status": "draft"}
        if kind != "project":
            doc["project"] = pid
        doc |= {k: v for k, v in given_doc.items() if k not in doc}
        spec = KINDS[kind]
        try:
            obj = spec.model.model_validate(doc)
        except ValidationError as e:
            raise HTTPException(422, f"{kind} {item_id} v{version}: {e}") from e

        if kind != "project" and not (root / "project.yaml").is_file():
            raise HTTPException(404, f"no project {pid}: save its project.yaml first")
        existing = table(bundle(pid), kind).get((item_id, version)) if (root / "project.yaml").is_file() else None
        if existing is not None and existing[0].status != "draft":
            raise HTTPException(409, f"{kind} {item_id} v{version} is {existing[0].status}; save a new version")
        # SingGuard judges the texts before anything is written (and outside the lock: it's a network call).
        policy = obj.policy if kind == "project" else bundle(pid).project.policy
        obj = obj.model_copy(update={"guard": tuple(judge(obj.guarded_texts(), policy))})
        with lock:
            existing = table(bundle(pid), kind).get((item_id, version)) if (root / "project.yaml").is_file() else None
            if existing is not None and (create or existing[0].status != "draft"):
                raise HTTPException(409, f"{kind} {item_id} v{version} is {existing[0].status}; save a new version")
            if kind == "project" and existing is None and (root / "project.yaml").is_file():
                # One project.yaml holds every version: a new version would overwrite the reviewed one.
                current = bundle(pid).project
                if current.status != "draft":
                    raise HTTPException(
                        409, f"project.yaml holds {current.status} v{current.version}; only a draft one can be replaced"
                    )
            if existing is not None:
                path = existing[1]
            elif spec.subdir is None:
                path = root / "project.yaml"
            else:
                path = root / spec.subdir / f"{item_id}-v{version}.{spec.ext}"
                if path.exists():  # a file's name is the author's choice: this one holds another id or version
                    raise HTTPException(409, f"{path.relative_to(root)} already holds another file; rename it first")
            if path.exists() and not os.access(path, os.W_OK):
                raise HTTPException(503, f"{path.relative_to(projects_dir)} is not writable on this server")
            original = path.read_text(encoding="utf-8") if path.exists() else None
            path.parent.mkdir(parents=True, exist_ok=True)
            # By rename, so a concurrent read or a crash never meets half a file.
            write_atomic(path, _file_text(path, obj), mode=0o644 if original is None else None, preserve_mode=True)
            try:
                b = load_bundle(root)
            except ProjectError as e:
                if original is None:
                    path.unlink()
                else:
                    write_atomic(path, original, preserve_mode=True)
                raise HTTPException(422, f"the project wouldn't load with this file, so it wasn't saved: {e}") from e
        saved_obj, saved_path = table(b, kind)[(item_id, version)]
        return SavedProjectFile(
            file=project_file(b, kind, saved_obj, saved_path), checks=checks(b, [(kind, saved_obj)])
        )

    @app.post("/projects/{pid}/files/{kind}/{item_id}/{version}/review")
    def review_file(
        pid: str,
        kind: str,
        item_id: str,
        version: int,
        body: CatalogueDecision,
        authorization: Annotated[str | None, Header()] = None,
    ) -> ProjectFile:
        require_token(authorization)
        if kind not in KINDS:
            raise HTTPException(404, f"no project file kind {kind!r}")
        b = bundle(pid)
        found = table(b, kind).get((item_id, version))
        if found is None:
            raise HTTPException(404, f"no {kind} {item_id} v{version} in project {pid}")
        obj, path = found
        checked = obj.hash()  # what the checks below judge; the decision is recorded only for this content
        if not os.access(path, os.W_OK):
            raise HTTPException(503, f"{path.relative_to(projects_dir)} is not writable on this server")
        if body.hash is not None and hex0x(checked) != body.hash:
            raise HTTPException(409, f"{kind} {item_id} v{version} changed since it was shown; review it again")
        if body.decision == "approve" and obj.status != "draft":
            raise HTTPException(409, f"only a draft can be approved; this one is {obj.status}")
        if body.decision == "retire" and obj.status != "approved":
            raise HTTPException(409, f"only an approved file can be retired; this one is {obj.status}")
        if body.decision == "approve":
            hits = spoilers.hits(*file_strings(_doc(obj)))
            if hits:
                raise HTTPException(409, "held by spoiler rule " + ", ".join(map(str, hits)))
            if kind == "identity":
                refused = reference_problems(obj, consent, at=datetime.now(UTC))
                if refused:
                    raise HTTPException(409, "its references can't be approved: " + "; ".join(refused))
            if kind == "teasers":
                wrong = teaser_problems(b, obj)
                if wrong:
                    raise HTTPException(409, "the teaser links have problems: " + "; ".join(wrong))
                usable = approved_frames()  # a draft needs its frame approved too
                unapproved = sorted(
                    {
                        f"{k} {ref.id} v{ref.version}"
                        for t in obj.teasers.values()
                        for k, ref, tab in (
                            ("line", t.line, b.lines),
                            ("identity", t.identity, b.identities),
                            ("scene", t.scene, b.scenes),
                            *((("pose", t.pose, b.poses),) if t.pose is not None else ()),
                        )  # fmt: skip
                        if ref.key not in tab or tab[ref.key][0].status != "approved"
                    }
                    | {
                        f"frame {t.frame.id} v{t.frame.version}"
                        for t in obj.teasers.values()
                        if t.frame.key not in usable
                    }
                )
                if unapproved:
                    raise HTTPException(409, "teasers link files that aren't approved: " + ", ".join(unapproved))
            if kind == "identity" and obj.lora is not None:
                why = vouch(pid, obj) if vouch is not None else "LoRAs are pinned by a training run"
                if why:
                    raise HTTPException(409, f"the identity's LoRA can't be approved: {why}")
            policy = b.project.policy if kind != "project" else obj.policy
            _fresh, missing = fresh_verdicts(obj, policy)
            if missing and not can_guard:
                raise HTTPException(
                    409, "no darkroom is configured, so SingGuard can't check this text and it can't be approved"
                )
            new = judge(missing, policy)
            if new:  # keep them in the file, whatever they say, so the next look needn't ask again
                with lock:
                    if body.hash is not None:
                        try:
                            cur = KINDS[kind].loader(path).hash()
                        except (ProjectError, OSError):
                            cur = None
                        if cur is None or hex0x(cur) != body.hash:
                            raise HTTPException(
                                409, f"{kind} {item_id} v{version} changed since it was shown; review it again"
                            )
                    try:
                        record_guard(path, [v.model_dump(mode="json") for v in merged(obj, new, policy)],
                                     validate=KINDS[kind].loader)  # fmt: skip
                    except CatalogueError as e:
                        raise HTTPException(409, str(e)) from e
                obj = KINDS[kind].loader(path)
            failed = [c for c in text_checks(kind, obj, policy) if not c.passed]
            if failed:
                raise HTTPException(409, "SingGuard refused: " + "; ".join(f"{c.field} ({c.detail})" for c in failed))
        with lock:
            # A save may have rewritten the draft since it was checked: approve only what was checked.
            try:
                now = KINDS[kind].loader(path).hash()
            except (ProjectError, OSError):
                now = None
            if body.hash is not None and (now is None or hex0x(now) != body.hash):
                raise HTTPException(409, f"{kind} {item_id} v{version} changed since it was shown; review it again")
            if body.decision == "approve" and now != checked:
                raise HTTPException(409, f"{kind} {item_id} v{version} changed while it was checked; review it again")
            try:
                record_decision(
                    path, body.decision, by=body.by, today=datetime.now(UTC).date(), validate=KINDS[kind].loader
                )
            except CatalogueError as e:
                raise HTTPException(409, str(e)) from e
        b = bundle(pid)
        obj, path = table(b, kind)[(item_id, version)]
        return project_file(b, kind, obj, path)

    return save

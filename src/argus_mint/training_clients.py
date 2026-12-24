"""Thin HTTP clients for the training steps (``training.py``): argus-curator, argus-lens, argus-forge
and argus-proof. Each sends exactly what the sibling's server takes and returns its JSON as is;
``training`` checks what comes back.

Each client sends its own sibling's service token and no other (cortex ADR-0012): argus-cortex's
``peers.peer_auth_headers`` finds it, mint's own variable first, then the suite-wide
``ARGUS_<PEER>_API_TOKEN``, each from the environment and then the suite file. Lens, bound anywhere
but loopback, takes it on every ``POST`` (lens ADR 0020): ``ARGUS_MINT_LENS_TOKEN``, else
``LENS_API_TOKEN``, else ``ARGUS_LENS_API_TOKEN``. Proof does the same for its write routes, ``/score``
and ``/run/stream`` among them (proof ADR 0019): ``ARGUS_MINT_PROOF_API_TOKEN``, else
``ARGUS_PROOF_API_TOKEN``. Curator and forge are sent ``ARGUS_CURATOR_API_TOKEN`` and
``ARGUS_FORGE_API_TOKEN`` when set, ahead of those services requiring them. A token is never sent over
plain ``http://`` to a host that is
neither loopback nor in ``ARGUS_PLAIN_HTTP_KEY_HOSTS`` (cortex warns once and the sibling answers
401), and it never appears in an error or ``repr``. Long calls (a scan, a batch of captions, a proof
run) block until the sibling answers, so their timeouts are long.

What the siblings can't do, which ``training`` works around:

- curator: ``/scan/{id}/select`` returns rows in scan order (mint ranks them by the scan's face
  distances), has no train/held-out split, and no consistency measure without a face.
  ``require_adult`` needs ``faces.mivolo``.
- lens: ``/caption/folder`` and its sidecars hold the ``identity`` caption (``target_category``
  can't name ``training``), so mint uses ``/caption/batch`` and writes ``<stem>.txt`` itself.
- forge: ``/run`` only runs a config ``/config`` wrote (``dry_run: false``); with training off
  (``ARGUS_FORGE_READONLY``, its default) ``/config`` silently previews and ``/run`` is 403. No
  route returns the LoRA: it is ``<export>/forge/kohya/output/<output_name>.safetensors``. Runs
  live in memory, and forge trains every image under the export, so references live in a
  separate export.
- proof: no ``POST /run`` and no job route, so mint passes its own ``run_id`` and reads
  ``/report/{run}``. References are ``<export>/references/`` of an export under
  ``ARGUS_PROOF_EXPORTS_DIR``. Scorers and gate can't be chosen per run.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx
from argus_cortex.peers import peer_auth_headers, peer_token, peer_token_env

__all__ = [
    "LENS_TOKEN_ENV",
    "PROOF_TOKEN_ENV",
    "CuratorClient",
    "ForgeClient",
    "LensClient",
    "ProofClient",
    "TrainingClientError",
]

_SHORT = httpx.Timeout(30.0)
_LONG = httpx.Timeout(30.0, read=6 * 3600.0)  # a scan, a caption batch, a proof run: minutes to hours
_SCORE = httpx.Timeout(30.0, read=600.0)  # one teaser scored: a GPU lease and a model load, with a person waiting


class TrainingClientError(Exception):
    """A sibling answered with an error (``status``), or not at all (``status`` None)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _Http:
    service = "service"
    token_env: tuple[str, ...] = ()
    """mint's own variables for this sibling's service token, ahead of ``ARGUS_<PEER>_API_TOKEN``."""

    def __init__(self, base_url: str, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client()
        self._token = peer_token(self.service, *self.token_env) or ""
        self._auth = peer_auth_headers(self.service, self.base_url, *self.token_env)

    def __repr__(self) -> str:  # never the token
        return f"{type(self).__name__}({self.base_url!r})"

    def _redact(self, text: str) -> str:
        return text.replace(self._token, "***") if self._token else text

    def _unauthorized(self, method: str, path: str) -> TrainingClientError:
        """A 401 in words: which variables hold the token, and whether it was unset, withheld or refused."""
        *names, last = (*self.token_env, peer_token_env(self.service))
        variables = f"{', '.join(names)} or {last}" if names else last
        if not self._token:
            state = "is not set"
        elif not self._auth:
            state = (
                f"was not sent: the {self.service} URL is plain http to a host that is neither loopback nor in "
                "ARGUS_PLAIN_HTTP_KEY_HOSTS; use https, or list the host there"
            )
        else:
            state = "was refused"
        return TrainingClientError(
            f"{self.service} {method} {path}: 401: {self.service}'s API token ({variables}) {state}", 401
        )

    def _json(self, method: str, path: str, *, timeout: httpx.Timeout = _SHORT, **kw: Any) -> Any:
        headers = {**self._auth, **(kw.pop("headers", None) or {})}
        try:
            resp = self.client.request(method, f"{self.base_url}{path}", timeout=timeout, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise TrainingClientError(self._redact(f"{self.service}: {e}")) from e
        if resp.status_code >= 400:
            try:
                body = resp.json()
                detail = body.get("detail") if isinstance(body, dict) else None
            except (ValueError, AttributeError):
                detail = None
            if detail is None or detail == "":
                detail = resp.text[:500]
            message = f"{self.service} {method} {path}: {resp.status_code} {detail}"
            raise TrainingClientError(self._redact(message), resp.status_code)
        try:
            return resp.json()
        except ValueError as e:
            raise TrainingClientError(f"{self.service} {method} {path}: not JSON", resp.status_code) from e

    def _maybe(self, path: str) -> dict[str, Any] | None:
        try:
            resp = self.client.get(f"{self.base_url}{path}", timeout=_SHORT, headers=self._auth)
        except httpx.HTTPError as e:
            raise TrainingClientError(self._redact(f"{self.service}: {e}")) from e
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise TrainingClientError(
                self._redact(f"{self.service} GET {path}: {resp.status_code} {resp.text[:500]}"), resp.status_code
            )
        try:
            body = resp.json()
        except ValueError as e:
            raise TrainingClientError(f"{self.service} GET {path}: not JSON", resp.status_code) from e
        if not isinstance(body, dict):
            raise TrainingClientError(f"{self.service} GET {path}: not a JSON object", resp.status_code)
        return body


def _seg(value: str) -> str:
    """``value`` as one path segment: a ``/``, ``?``, ``#`` or ``..`` in a run id can't reach another route."""
    if value in ("", ".", ".."):
        raise TrainingClientError(f"not a run id: {value!r}")
    return quote(value, safe="")


def _files(field: str, files: list[tuple[str, bytes]]) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [
        (field, (name, data, "image/png" if name.lower().endswith(".png") else "image/jpeg")) for name, data in files
    ]


class CuratorClient(_Http):
    """argus-curator (:8101). ``POST /upload`` (multipart ``files`` + ``folder``), ``POST /scan/folder``
    (``ScanRequest`` -> ``ScanSummary``, synchronous), ``POST /scan/{id}/select`` (``SelectRequest``
    -> ``SelectResult``), ``POST /export`` (``ExportRequest`` -> ``ExportResult``). Sent
    ``ARGUS_CURATOR_API_TOKEN`` when set (cortex ADR-0012)."""

    service = "curator"

    def upload(self, folder: str, files: list[tuple[str, bytes]]) -> dict[str, Any]:
        return self._json("POST", "/upload", data={"folder": folder}, files=_files("files", files), timeout=_LONG)

    def scan(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", "/scan/folder", json=body, timeout=_LONG)

    def select(self, scan_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", f"/scan/{_seg(scan_id)}/select", json=body, timeout=_LONG)

    def export(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", "/export", json=body, timeout=_LONG)


LENS_TOKEN_ENV = ("ARGUS_MINT_LENS_TOKEN", "LENS_API_TOKEN")
"""mint's own name for lens's API token, then the one lens itself read before cortex ADR-0012; then
``ARGUS_LENS_API_TOKEN``, the suite-wide name."""


class LensClient(_Http):
    """argus-lens (:8100). ``POST /caption/batch``: multipart ``files`` plus form fields
    (``trigger_word``, ``target_style``, ``target_category``, ``target_backend``…) ->
    ``{results: {name: CaptionResult}, errors: {name: str}}``.

    Sent lens's API token (:data:`LENS_TOKEN_ENV`, then ``ARGUS_LENS_API_TOKEN``) as a bearer header.
    Lens answers 401 to a missing or wrong token and 503 when it has none configured; both name the
    variable, not the value."""

    service = "lens"
    token_env = LENS_TOKEN_ENV

    def caption_batch(self, files: list[tuple[str, bytes]], form: dict[str, str]) -> dict[str, Any]:
        try:
            return self._json("POST", "/caption/batch", data=form, files=_files("files", files), timeout=_LONG)
        except TrainingClientError as e:
            if e.status == 401:
                raise self._unauthorized("POST", "/caption/batch") from None
            message = str(e)  # lens's detail, already redacted
            if e.status == 503:
                message += (
                    " (a lens with no API token of its own, LENS_API_TOKEN or ARGUS_LENS_API_TOKEN, refuses every POST)"
                )
            raise TrainingClientError(message, e.status) from None


class ForgeClient(_Http):
    """argus-forge (:8103). ``GET /health`` (``training``: enabled|disabled), ``POST /config``
    (``ForgeRequest`` -> ``ForgeResult``), ``POST /run`` (``RunRequest`` -> 202 ``RunState``),
    ``GET /run/{id}`` (``RunState``, with ``lora`` once it succeeded; 404 once a forge without a state
    directory restarts). With training disabled, a ``/config`` that isn't a dry run is a 403. Sent
    ``ARGUS_FORGE_API_TOKEN`` when set (cortex ADR-0012)."""

    service = "forge"

    def health(self) -> dict[str, Any]:
        return self._json("GET", "/health")

    def config(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", "/config", json=body, timeout=_LONG)

    def run(self, body: dict[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Start a run. With ``idempotency_key``, a repeat of the request gets the run it started (forge's
        ``Idempotency-Key``), so a retry after a lost answer never trains twice."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        return self._json("POST", "/run", json=body, headers=headers)

    def status(self, run_id: str) -> dict[str, Any] | None:
        return self._maybe(f"/run/{_seg(run_id)}")


PROOF_TOKEN_ENV = ("ARGUS_MINT_PROOF_API_TOKEN",)
"""mint's own name for proof's API token; then ``ARGUS_PROOF_API_TOKEN``, the suite-wide name proof itself reads."""


class ProofClient(_Http):
    """argus-proof (:8104). ``POST /run/stream`` (``RunRequest``; NDJSON frames ending in
    ``complete`` or ``error``), ``GET /report/{run}`` (``EvalReport``), ``GET /report/{run}/manifest``
    (``RunManifest``), ``POST /score`` (multipart ``images`` plus a ``request`` part holding a
    ``ScoreRequest`` as JSON -> ``ScoreResult``; nothing stored).

    Sent proof's API token (:data:`PROOF_TOKEN_ENV`, then ``ARGUS_PROOF_API_TOKEN``) as a bearer
    header. Proof answers a write with 401 to a missing or wrong token, and with 503 off loopback when
    it has none configured (proof ADR 0019); its reads take none."""

    service = "proof"
    token_env = PROOF_TOKEN_ENV

    def score(self, images: list[tuple[str, bytes]], request: dict[str, Any]) -> dict[str, Any]:
        """Score ``images`` against an export's references (``identity_check.py``). A 503 is proof
        saying it can't score now (the scorer isn't installed, the GPU lease was refused, or proof has no
        API token of its own)."""
        form = {"request": json.dumps(request)}
        try:
            return self._json("POST", "/score", data=form, files=_files("images", images), timeout=_SCORE)
        except TrainingClientError as e:
            if e.status == 401:
                raise self._unauthorized("POST", "/score") from None
            raise

    def run(self, body: dict[str, Any]) -> dict[str, Any]:
        last: dict[str, Any] = {"type": "error", "message": "proof's stream ended without a result"}
        try:
            with self.client.stream(
                "POST", f"{self.base_url}/run/stream", json=body, timeout=_LONG, headers=self._auth
            ) as resp:
                if resp.status_code == 401:
                    raise self._unauthorized("POST", "/run/stream")
                if resp.status_code >= 400:
                    resp.read()
                    message = f"proof POST /run/stream: {resp.status_code} {resp.text[:500]}"
                    raise TrainingClientError(self._redact(message), resp.status_code)
                for line in resp.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(frame, dict) and frame.get("type") in ("complete", "error"):
                        last = frame
        except httpx.HTTPError as e:
            raise TrainingClientError(self._redact(f"proof: {e}")) from e
        return last

    def report(self, run_id: str) -> dict[str, Any] | None:
        return self._maybe(f"/report/{_seg(run_id)}")

    def manifest(self, run_id: str) -> dict[str, Any]:
        return self._json("GET", f"/report/{_seg(run_id)}/manifest")

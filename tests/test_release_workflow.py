"""Guard invariants on .github/workflows/release.yml."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _release_workflow() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))


def test_release_dispatch_verifies_tag_is_on_main():
    wf = _release_workflow()
    steps = wf["jobs"]["release-tag"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout.get("with", {}).get("fetch-depth") == 0
    tag_step = next(s for s in steps if s.get("id") == "tag")
    assert 'git merge-base --is-ancestor "$sha" origin/main' in tag_step["run"]


def test_prerelease_does_not_update_floating_major_minor_image_tag():
    wf = _release_workflow()
    steps = wf["jobs"]["publish-image"]["steps"]
    meta = next(s for s in steps if s.get("id") == "meta")
    tag_lines = [line.strip() for line in meta["with"]["tags"].splitlines() if line.strip()]
    major_minor = next(line for line in tag_lines if "{{major}}.{{minor}}" in line)
    assert "enable=${{ needs.release-tag.outputs.final == 'true' }}" in major_minor


def test_publish_image_checks_out_verified_sha():
    wf = _release_workflow()
    steps = wf["jobs"]["publish-image"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout.get("with", {}).get("ref") == "${{ needs.release-tag.outputs.sha }}"

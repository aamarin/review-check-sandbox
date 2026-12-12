"""Automatic collection: the label history it reads, and the commands that run it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from wfctl.tracker import _tracker

_FAKE_GH = r"""#!/usr/bin/env bash
expr=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--jq" ]]; then expr="$2"; shift; fi
  shift
done
[[ "${FAKE_EXIT:-0}" != 0 ]] && exit "$FAKE_EXIT"
printf '%s' "$FAKE_STDOUT" | jq -r "$expr"
"""

_needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq to stand in for gh's --jq")


def _label_events(tmp_path: Path, timeline: list[dict], *, exit: int = 0) -> subprocess.CompletedProcess:
    gh = tmp_path / "gh"
    gh.write_text(_FAKE_GH)
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "FAKE_EXIT": str(exit), "FAKE_STDOUT": json.dumps(timeline)}
    script = _tracker.builtin_backend_dir() / "github-label-events.sh"
    return subprocess.run(["bash", str(script), "1143", "measure"],
                          capture_output=True, text=True, env=env)


def _event(event: str, at: str, label: str = "measure") -> dict:
    return {"event": event, "created_at": at, "label": {"name": label}}


@_needs_jq
def test_label_events_prints_each_change_to_the_named_label_with_its_time(tmp_path: Path) -> None:
    """An interval starts when the label was added, so another label's changes
    and the timeline's other events must not change it."""
    result = _label_events(tmp_path, [
        _event("labeled", "2026-12-10T01:31:55Z"),
        _event("labeled", "2026-12-10T02:00:00Z", label="bug"),
        {"event": "commented", "created_at": "2026-12-10T03:00:00Z"},
        _event("unlabeled", "2026-12-11T09:00:00Z"),
    ])
    assert result.returncode == 0
    assert result.stdout == "labeled\t2026-12-10T01:31:55Z\nunlabeled\t2026-12-11T09:00:00Z\n"


@_needs_jq
def test_label_events_fails_when_the_timeline_cannot_be_read(tmp_path: Path) -> None:
    """Exit 0 with no output means the label was never added, so a failed query
    has to exit non-zero."""
    result = _label_events(tmp_path, [], exit=1)
    assert result.returncode != 0
    assert result.stdout == ""


def test_the_github_backend_declares_label_events() -> None:
    config = json.loads((_tracker.builtin_backend_dir() / "github.json").read_text())
    assert config["verbs"]["label-events"] == [
        "bash", "{backend_dir}/github-label-events.sh", "{id}", "{label}"]
    assert _tracker.validate_config(config) == []


def test_a_label_events_template_without_the_label_is_a_finding() -> None:
    """Without `{label}`, the backend can't tell which label to report, and
    measurement would start at whichever label was added first."""
    errs = _tracker.validate_config({"verbs": {"label-events": ["true", "{id}"]}})
    assert any("['label'] missing" in e for e in errs)

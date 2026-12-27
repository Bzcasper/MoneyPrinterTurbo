import hashlib
import json
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.services import reviewed_revision as rv


@pytest.fixture
def prepared(tmp_path):
    source, review = str(uuid4()), str(uuid4())
    video = tmp_path / "run" / "fixed.mp4"
    video.parent.mkdir()
    video.write_bytes(b"synthetic revised video")
    digest = hashlib.sha256(video.read_bytes()).hexdigest()
    folder = tmp_path / "tasks" / review
    folder.mkdir(parents=True)
    report = {
        "video_index": 1,
        "video_path": str(video),
        "sha256": digest,
        "status": "passed",
        "remote_review_completed": True,
    }
    report_file = folder / "twelvelabs-qa-1.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    docs = {
        source: {"script": "Black glass and a reflected ring."},
        review: {"source_task": source, "script": "Black glass and a reflected ring."},
    }
    with (
        patch.object(rv.utils, "storage_dir", return_value=str(tmp_path)),
        patch.object(
            rv.utils,
            "task_dir",
            side_effect=lambda task: str(tmp_path / "tasks" / task),
        ),
        patch.object(
            rv.task_artifacts,
            "read_script_data",
            side_effect=lambda task: docs.get(task, {}),
        ),
        patch.object(
            rv.task_artifacts, "patch_script_data", return_value=True
        ) as update,
    ):
        yield source, review, video, report, report_file, docs, update


def test_preview_selection_preserves_originals_and_other_outputs(prepared):
    source, review, video, report, _, docs, update = prepared
    rv.select_reviewed_revision(source, review)
    revision = update.call_args.kwargs["reviewed_revision"]
    assert update.call_args.args == (source,)
    docs[source]["reviewed_revision"] = revision
    original = {
        "videos": ["original.mp4", "second.mp4"],
        "twelvelabs_review": [
            {"video_index": 1, "status": "failed"},
            {"video_index": 2, "status": "passed"},
        ],
    }
    resolved = rv.resolve_reviewed_revision(source, original)
    assert resolved["videos"] == [str(video), "second.mp4"]
    assert original["videos"] == ["original.mp4", "second.mp4"]
    assert original["twelvelabs_review"][0]["status"] == "failed"
    assert resolved["twelvelabs_review"][0] == report
    assert resolved["twelvelabs_review"][1]["video_index"] == 2


@pytest.mark.parametrize("bad", ["failed", "incomplete", "changed", "wrong-script"])
def test_failed_incomplete_changed_or_wrong_script_reviews_are_not_selected(
    prepared, bad
):
    source, review, video, report, report_file, docs, update = prepared
    if bad == "failed":
        report["status"] = "failed"
    elif bad == "incomplete":
        report["remote_review_completed"] = False
    elif bad == "changed":
        video.write_bytes(b"changed since review")
    else:
        docs[review]["script"] = "Unrelated treatment"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError):
        rv.select_reviewed_revision(source, review)
    update.assert_not_called()


def test_preview_stops_using_revision_if_bytes_change_after_selection(prepared):
    source, review, video, _, _, docs, update = prepared
    rv.select_reviewed_revision(source, review)
    docs[source]["reviewed_revision"] = update.call_args.kwargs["reviewed_revision"]
    video.write_bytes(b"new unreviewed bytes")
    original = {"videos": ["original.mp4"]}
    assert rv.resolve_reviewed_revision(source, original) is original


def test_preview_supports_no_original_review_without_mutating_snapshot(prepared):
    source, review, video, _, _, docs, update = prepared
    rv.select_reviewed_revision(source, review)
    docs[source]["reviewed_revision"] = update.call_args.kwargs["reviewed_revision"]
    original = {"videos": ["original.mp4"], "twelvelabs_review": None}
    assert rv.resolve_reviewed_revision(source, original)["videos"] == [str(video)]
    assert original["twelvelabs_review"] is None

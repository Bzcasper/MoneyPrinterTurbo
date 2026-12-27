from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.services import revision_review as rr


@pytest.fixture
def revision(tmp_path):
    source = str(uuid4())
    run = tmp_path / "run"
    run.mkdir()
    video = run / "revision.mp4"
    video.write_bytes(b"synthetic video")
    return source, video, tmp_path


def test_no_upload_without_explicit_confirmation():
    with patch.object(rr.twelvelabs_qa, "review_final_videos") as review:
        with pytest.raises(PermissionError):
            rr.review_revision(str(uuid4()), "not-opened.mp4")
    review.assert_not_called()


def test_revision_reuses_original_script_and_stable_review_identity_without_publishing(
    revision,
):
    source, video, storage = revision
    script = {
        "script": "Black glass, floating slabs and a crimson ring.",
        "params": {"video_subject": "synthetic beat"},
    }
    reports = [{"status": "passed", "remote_review_completed": True}]
    with (
        patch.object(rr.utils, "storage_dir", return_value=str(storage)),
        patch.object(
            rr.task_artifacts,
            "read_script_data",
            side_effect=lambda task: script if task == source else {},
        ),
        patch.object(rr.task_artifacts, "write_script_data") as write,
        patch.object(rr.twelvelabs_qa, "is_enabled", return_value=True),
        patch.object(rr.twelvelabs_qa, "allows_remote_upload", return_value=True),
        patch.object(
            rr.twelvelabs_qa, "review_final_videos", return_value=reports
        ) as review,
    ):
        first = rr.review_revision(source, str(video), allow_remote_upload=True)
        second = rr.review_revision(source, str(video), allow_remote_upload=True)
    assert first == second and first[1] == reports
    assert review.call_args.args[2:] == (script["script"], [str(video)])
    assert write.call_args.args[1]["published"] is False
    assert write.call_args.args[1]["source_task"] == source


@pytest.mark.parametrize("kind", ["outside", "symlink", "other-task", "not-mp4"])
def test_unrelated_server_files_are_not_uploaded(revision, tmp_path, kind):
    source, video, storage = revision
    if kind == "outside":
        video = storage / "outside.mp4"
        video.write_bytes(b"synthetic")
    elif kind == "symlink":
        outside = storage / "outside.mp4"
        outside.write_bytes(b"synthetic")
        link = video.parent / "link.mp4"
        link.symlink_to(outside)
        video = link
    elif kind == "other-task":
        video = storage / "tasks" / str(uuid4()) / "final.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"synthetic")
    else:
        video = video.with_suffix(".txt")
        video.write_bytes(b"synthetic")
    with (
        patch.object(rr.utils, "storage_dir", return_value=str(storage)),
        patch.object(rr.twelvelabs_qa, "review_final_videos") as review,
    ):
        with pytest.raises(ValueError):
            rr.review_revision(source, str(video), allow_remote_upload=True)
    review.assert_not_called()


def test_revision_controls_run_after_the_existing_login_gate():
    import ast

    tree = ast.parse(Path("webui/Main.py").read_text(encoding="utf-8"))
    calls = [
        node.value.func.id
        for node in tree.body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert calls.index("require_login") < calls.index("render_revision_controls")


def _controls_app():
    from webui.revision_review import render_revision_controls

    render_revision_controls()


def test_controls_require_confirmation_and_do_not_submit_unapproved_media():
    from streamlit.testing.v1 import AppTest

    with patch.object(rr.twelvelabs_qa, "review_final_videos") as review:
        app = AppTest.from_function(_controls_app).run()
        app.sidebar.button[0].click().run()
    assert not app.exception
    assert "Confirm the TwelveLabs upload" in app.error[0].value
    review.assert_not_called()


def test_confirmed_revision_results_are_visible_in_the_live_review_controls():
    from streamlit.testing.v1 import AppTest

    reports = [{"video_index": 1, "status": "passed", "remote_review_completed": True}]
    with patch(
        "webui.revision_review.review_revision", return_value=("review-task", reports)
    ) as review:
        app = AppTest.from_function(_controls_app).run()
        app.sidebar.text_input[0].set_value("synthetic-source")
        app.sidebar.text_input[1].set_value("storage/run/revision.mp4")
        app.sidebar.checkbox[0].check()
        app.sidebar.button[0].click().run()
    assert not app.exception and app.success
    review.assert_called_once_with(
        "synthetic-source", "storage/run/revision.mp4", allow_remote_upload=True
    )

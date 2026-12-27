"""Local selection of hash-verified reviewed revisions; never uploads media."""

from pathlib import Path
from uuid import UUID

from app.services import task_artifacts, twelvelabs_qa
from app.utils import utils


def select_reviewed_revision(source_task: str, review_task: str) -> None:
    """Select a hash-verified passing revision for preview; retain originals."""
    import json

    source_task, review_task = str(UUID(source_task)), str(UUID(review_task))
    source = task_artifacts.read_script_data(source_task)
    reviewed = task_artifacts.read_script_data(review_task)
    report = json.loads(
        (Path(utils.task_dir(review_task)) / "twelvelabs-qa-1.json").read_text(
            encoding="utf-8"
        )
    )
    if reviewed.get("source_task") != source_task or reviewed.get(
        "script"
    ) != source.get("script"):
        raise ValueError("Revision review does not match the source script")
    video = Path(report["video_path"]).resolve(strict=True)
    storage = Path(utils.storage_dir()).resolve()
    if not any(
        video.is_relative_to(root)
        for root in (storage / "run", storage / "tasks" / source_task)
    ):
        raise ValueError("Revision video is outside the allowed project folders")
    if (
        report.get("status") != "passed"
        or report.get("remote_review_completed") is not True
        or report.get("sha256") != twelvelabs_qa._digest_file(video)
    ):
        raise ValueError(
            "Select only a completed passing review for the unchanged video"
        )
    task_artifacts.patch_script_data(
        source_task,
        reviewed_revision={
            "review_task": review_task,
            "video_path": str(video),
            "sha256": report["sha256"],
            "twelvelabs_review": twelvelabs_qa.public_report([report]),
        },
    )


def resolve_reviewed_revision(source_task: str, snapshot: dict) -> dict:
    """Resolve only a still-unchanged reviewed revision, without mutating state."""
    try:
        source_task = str(UUID(source_task))
        revision = task_artifacts.read_script_data(source_task).get("reviewed_revision")
        if not isinstance(revision, dict):
            return snapshot
        video = Path(revision["video_path"]).resolve(strict=True)
        storage = Path(utils.storage_dir()).resolve()
        if not any(
            video.is_relative_to(root)
            for root in (storage / "run", storage / "tasks" / source_task)
        ):
            return snapshot
        reports = revision["twelvelabs_review"]
        if (
            not reports
            or reports[0].get("status") != "passed"
            or reports[0].get("remote_review_completed") is not True
            or revision["sha256"] != twelvelabs_qa._digest_file(video)
        ):
            return snapshot
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return snapshot
    current = dict(snapshot)
    videos = list(snapshot.get("videos") or [str(video)])
    videos[0] = str(video)
    previous = [
        r
        for r in (snapshot.get("twelvelabs_review") or [])
        if isinstance(r, dict) and r.get("video_index") != 1
    ]
    current.update(
        videos=videos,
        twelvelabs_review=[*reports, *previous],
        reviewed_revision=revision,
    )
    return current

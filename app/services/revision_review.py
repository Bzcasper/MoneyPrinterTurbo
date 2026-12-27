"""Review a prepared local revision without generating or publishing media."""

from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from app.models.schema import VideoParams
from app.services import task_artifacts, twelvelabs_qa
from app.utils import utils


def review_revision(
    source_task: str, video_file: str, *, allow_remote_upload: bool = False
) -> tuple[str, list[dict]]:
    if not allow_remote_upload:
        raise PermissionError(
            "Confirm the TwelveLabs upload before reviewing a revision"
        )
    source_task = str(UUID(source_task))
    video = Path(video_file).resolve(strict=True)
    storage = Path(utils.storage_dir()).resolve()
    allowed = (storage / "run", storage / "tasks" / source_task)
    if (
        video.suffix.lower() != ".mp4"
        or not video.is_file()
        or not any(video.is_relative_to(root) for root in allowed)
    ):
        raise ValueError("Select an MP4 under storage/run or the source task folder")
    source = task_artifacts.read_script_data(source_task)
    script = source.get("script", "")
    if not isinstance(script, str) or not script.strip():
        raise ValueError("The source task has no saved reference script")
    if not twelvelabs_qa.is_enabled():
        raise ValueError("TwelveLabs QA is not connected/enabled in this running app")
    if not twelvelabs_qa.allows_remote_upload():
        raise ValueError("Enable the configured TwelveLabs QA upload setting first")
    params = VideoParams(**source.get("params", {}))
    digest = twelvelabs_qa._digest_file(video)
    review_id = str(uuid5(NAMESPACE_URL, f"mpt-review-revision:{source_task}:{digest}"))
    if not task_artifacts.read_script_data(review_id):
        task_artifacts.write_script_data(
            review_id,
            {
                "script": script,
                "params": params.model_dump(mode="json"),
                "source_task": source_task,
                "revision_video": str(video),
                "published": False,
            },
        )
    reports = twelvelabs_qa.review_final_videos(review_id, params, script, [str(video)])
    return review_id, reports

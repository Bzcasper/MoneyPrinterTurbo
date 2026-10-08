import json
import uuid
import mimetypes
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Union
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, Path, Query, Request, UploadFile
from fastapi.params import File
from fastapi.responses import FileResponse, Response, StreamingResponse
from loguru import logger
from starlette.background import BackgroundTask

from app.config import config
from app.config.runtime_integrations import redis_settings
from app.controllers import base
from app.controllers.manager.base_manager import TaskQueueFullError
from app.controllers.manager.memory_manager import InMemoryTaskManager
from app.controllers.manager.redis_manager import RedisTaskManager
from app.controllers.v1.base import new_router
from app.models import const
from app.models.exception import HttpException
from app.models.schema import (
    AudioRequest,
    BgmRetrieveResponse,
    BgmUploadResponse,
    SubtitleRequest,
    TaskDeletionResponse,
    TaskListResponse,
    TaskQueryRequest,
    TaskQueryResponse,
    TaskResponse,
    TaskVideoRequest,
    VideoMaterialRetrieveResponse,
    VideoMaterialUploadResponse,
)
from app.services import bgm as bgm_service
from app.services import material_upload as material_upload_service
from app.services import state as sm
from app.services import task as tm
from app.utils import file_security, utils


def _parse_json_cli_output(stdout: str) -> dict:
    """Decode a CLI JSON envelope despite harmless app startup log lines."""
    for line in reversed(str(stdout).splitlines()):
        try:
            result = json.loads(line.strip())
        except (ValueError, TypeError):
            continue
        if isinstance(result, dict):
            return result
    raise ValueError("media subprocess returned no JSON object")


# 统一在 V1 视频路由入口执行鉴权。verify_token 会在 api_key 为空时
# 保留现有免认证行为，只有管理员显式配置后才会影响客户端。
router = new_router(dependencies=[Depends(base.verify_token)])


def _autopilot_trusted_lan(request: Request) -> None:
    """Schedule/API calls are private to loopback and the canonical NUC.
    This route is deliberately not exposed through Cloudflare public domains.
    """
    addr = str(request.client.host) if request.client else ""
    if addr not in {"127.0.0.1", "::1", "10.0.0.242"}:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=403,
            message="autopilot control plane is LAN-only",
        )


@router.get(
    "/internal/type-beat/autopilot/status", summary="Safe queued music pipeline status"
)
def autopilot_status_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import candidate, status

    candidate(dry_run=True)
    return utils.get_response(200, status())


@router.get(
    "/internal/type-beat/autopilot/approved-upload-next",
    summary="Atomically reserve a fully approved private YouTube video",
)
def autopilot_approved_upload_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import claim_next_private_upload

    return utils.get_response(200, claim_next_private_upload())


@router.get(
    "/internal/type-beat/autopilot/next",
    summary="Read-only preview of next canonical beat/song",
)
def autopilot_next_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import candidate

    return utils.get_response(200, candidate(dry_run=True))


@router.post(
    "/internal/type-beat/autopilot/claim", summary="Claim rights-cleared WAV only"
)
def autopilot_claim_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import candidate

    if body.get("execute") is not True or body.get("publishing_approved") is True:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=400,
            message="explicit nonpublishing claim required",
        )
    check = candidate(dry_run=True)
    if not check.get("has_work"):
        return utils.get_response(200, check)
    if check.get("rights_ready") is not True:
        return utils.get_response(
            200,
            {
                "has_work": False,
                "reason": "rights_gate_blocked",
                "eligible_source": check["clip_id"],
            },
        )
    if check.get("source_format") != "wav":
        return utils.get_response(
            200,
            {
                "has_work": False,
                "reason": "official_wav_required",
                "eligible_source": check["clip_id"],
            },
        )
    return utils.get_response(200, candidate(dry_run=False))


@router.post(
    "/internal/type-beat/autopilot/report",
    summary="Record review-stage media generation, never auto-approve",
)
def autopilot_report_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import record_result

    result = record_result(
        str(body.get("clip_id")),
        stage=str(body.get("stage") or ""),
        details=body.get("details") or {},
    )
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/autopilot/private-upload-record",
    summary="Register YouTube private upload after approved release gate",
)
def autopilot_record_private_upload_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import record_private_upload

    try:
        result = record_private_upload(
            str(body.get("clip_id") or ""), str(body.get("youtube_video_id") or "")
        )
    except (ValueError, RuntimeError) as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=422, message=str(exc)
        ) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/autopilot/release-check",
    summary="Database-enforced publication hold",
)
def autopilot_release_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import release_check

    return utils.get_response(200, release_check(str(body.get("clip_id"))))


@router.get(
    "/internal/type-beat/autopilot/private-upload-next",
    summary="Select one database-approved private YouTube review upload",
)
def autopilot_next_private_upload_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import private_upload_candidates

    return utils.get_response(200, private_upload_candidates())


@router.post(
    "/internal/type-beat/autopilot/private-upload-claim",
    summary="Atomically reserve a verified private YouTube upload",
)
def autopilot_claim_private_upload_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.video_autopilot_queue import claim_private_upload

    return utils.get_response(200, claim_private_upload(str(body.get("clip_id") or "")))


@router.get(
    "/internal/type-beat/factory/next",
    summary="Next verified Modal WAV for either untagged vocal song or tagged beat",
)
def music_factory_next_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.music_factory_catalog import next_candidate

    return utils.get_response(200, next_candidate())


@router.post(
    "/internal/type-beat/factory/claim",
    summary="Atomically claim a playable library clip for nonpublishing motion generation",
)
def music_factory_claim_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    if body.get("execute") is not True or body.get("publishing_approved") is True:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=400,
            message="explicit unpublished draft-generation request required",
        )
    from scripts.music_factory_catalog import claim_draft

    try:
        result = claim_draft(str(body.get("clip_id") or ""))
    except (ValueError, TypeError) as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=422, message=str(exc)
        ) from exc
    return utils.get_response(200, result)


@router.get(
    "/internal/type-beat/factory/status",
    summary="Current worker health and active canonical media project",
)
def music_factory_status_internal(request: Request):
    _autopilot_trusted_lan(request)
    from scripts.music_factory_launcher import status

    return utils.get_response(200, status())


@router.post(
    "/internal/type-beat/factory/start",
    summary="Run one claimed music/video generation job in background",
)
def music_factory_start_internal(request: Request, body: dict):
    _autopilot_trusted_lan(request)
    from scripts.music_factory_launcher import start_job

    if body.get("publishing_approved") is True or body.get("execute") is not True:
        raise HttpException(
            task_id=base.get_task_id(request),
            status_code=400,
            message="explicit, nonpublishing production request required",
        )
    try:
        result = start_job(
            body.get("claimed_item") or {}, dry_run=body.get("dry_run") is True
        )
    except (ValueError, TypeError) as exc:
        raise HttpException(
            task_id=base.get_task_id(request), status_code=422, message=str(exc)
        ) from exc
    return utils.get_response(200, result)


_runtime_redis = redis_settings(config.app)
_enable_redis = _runtime_redis["enabled"]
_redis_host = _runtime_redis["host"]
_redis_port = _runtime_redis["port"]
_redis_db = _runtime_redis["db"]
_redis_password = _runtime_redis["password"]
_max_concurrent_tasks = config.app.get("max_concurrent_tasks", 5)
_max_queued_tasks = config.app.get("max_queued_tasks", 100)


def _build_redis_url(host: str, port: int, db: int, password: str | None) -> str:
    # Passwords are URL userinfo. Escape reserved characters so Redis receives
    # the exact configured secret rather than parsing part of it as a host,
    # port, path, query, or fragment.
    auth = f":{quote(password, safe='')}@" if password else ""
    # URL authorities require brackets around IPv6 literals. RedisState also
    # accepts a plain IPv6 host, so keep the queue client compatible with it.
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"redis://{auth}{url_host}:{port}/{db}"


redis_url = _build_redis_url(_redis_host, _redis_port, _redis_db, _redis_password)
# 根据配置选择合适的任务管理器
if _enable_redis:
    task_manager = RedisTaskManager(
        max_concurrent_tasks=_max_concurrent_tasks,
        redis_url=redis_url,
        max_queued_tasks=_max_queued_tasks,
    )
else:
    task_manager = InMemoryTaskManager(
        max_concurrent_tasks=_max_concurrent_tasks,
        max_queued_tasks=_max_queued_tasks,
    )


def _sanitize_upload_filename(filename: str, request_id: str) -> str:
    # 浏览器或客户端有时会附带目录信息，甚至可能夹带 ../ 这类穿越片段。
    # 这里只保留纯文件名，避免上传接口把文件写到目标目录之外。
    normalized_name = (filename or "").replace("\\", "/").split("/")[-1].strip()
    if not normalized_name or normalized_name in {".", ".."}:
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: invalid filename",
        )
    return normalized_name


def _resolve_path_within_directory(
    base_dir: str, unsafe_path: str, request_id: str
) -> str:
    try:
        return file_security.resolve_path_within_directory(base_dir, unsafe_path)
    except ValueError as exc:
        logger.warning(
            f"reject unsafe file path, request_id: {request_id}, path: {unsafe_path}, "
            f"error: {str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=404 if str(exc) == "file does not exist" else 403,
            message=f"{request_id}: invalid file path",
        )


def _public_task_data(task: dict) -> dict:
    """复制任务状态并移除仅用于服务端进程协调的内部字段。"""
    public_task = dict(task)
    public_task.pop("cross_post_owner", None)
    return public_task


def _task_file_to_uri(file: str, endpoint: str, task_dir: str, request_id: str) -> str:
    if not isinstance(file, str):
        return file

    if file.startswith(("http://", "https://")):
        return file

    try:
        resolved_path = file_security.resolve_path_within_directory(task_dir, file)
    except ValueError as exc:
        # 任务状态理论上只应保存任务目录内的产物路径。这里不再继续拼接 URL，
        # 避免把异常路径包装成可访问链接；同时保留原值，便于排查历史脏数据。
        logger.warning(
            f"skip unsafe task output path, request_id: {request_id}, path: {file}, "
            f"error: {str(exc)}"
        )
        return file

    relative_path = os.path.relpath(resolved_path, os.path.realpath(task_dir)).replace(
        "\\", "/"
    )
    uri_path = f"tasks/{quote(relative_path, safe='/')}"
    if endpoint:
        return f"{endpoint.rstrip('/')}/{uri_path}"
    return f"/{uri_path}"


def _task_response_data(
    task: dict, endpoint: str, task_dir: str, request_id: str
) -> dict:
    response_task = _public_task_data(task)
    for key in ("videos", "combined_videos"):
        if key in task:
            response_task[key] = [
                _task_file_to_uri(file, endpoint, task_dir, request_id)
                for file in task[key]
            ]
    for key in ("audio_file", "subtitle_path"):
        if task.get(key):
            response_task[key] = _task_file_to_uri(
                task[key], endpoint, task_dir, request_id
            )
    return response_task


def _parse_byte_range(
    range_header: str | None, file_size: int, request_id: str
) -> tuple[int, int]:
    """解析单段 HTTP Range，并把无效或越界请求稳定转换成 416。"""
    if file_size <= 0:
        raise HttpException(
            task_id=request_id,
            status_code=416,
            message=f"{request_id}: requested range is not satisfiable",
        )

    if not range_header:
        return 0, file_size - 1

    try:
        # 视频播放器这里只需要单段 bytes range。拒绝多段请求可以避免返回体
        # 与 Content-Range 不一致，也避免异常字符串落入 int() 产生 500。
        unit, separator, positions = range_header.strip(" \t").partition("=")
        if unit.lower() != "bytes" or not separator or "," in positions:
            raise ValueError("unsupported range format")
        start_text, end_text = positions.split("-", 1)
        if not start_text and not end_text:
            raise ValueError("empty range")
        # HTTP positions use ASCII DIGIT, not Python's broader int syntax.
        if any(value and not (value.isascii() and value.isdigit())
               for value in (start_text, end_text)):
            raise ValueError("invalid byte position")

        if not start_text:
            suffix_length = int(end_text)
            if suffix_length <= 0:
                raise ValueError("invalid suffix length")
            start = max(file_size - suffix_length, 0)
            end = file_size - 1
        else:
            start = int(start_text)
            end = int(end_text) if end_text else file_size - 1
            if start < 0 or start >= file_size or end < start:
                raise ValueError("range outside file")
            end = min(end, file_size - 1)
    except (TypeError, ValueError) as exc:
        logger.warning(
            f"reject invalid video range, request_id: {request_id}, "
            f"range: {range_header}, file_size: {file_size}, error: {str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=416,
            message=f"{request_id}: requested range is not satisfiable",
        ) from exc

    return start, end


@router.post("/videos", response_model=TaskResponse, summary="Generate a short video")
def create_video(
    background_tasks: BackgroundTasks, request: Request, body: TaskVideoRequest
):
    return create_task(request, body, stop_at="video")


@router.post("/subtitle", response_model=TaskResponse, summary="Generate subtitle only")
def create_subtitle(
    background_tasks: BackgroundTasks, request: Request, body: SubtitleRequest
):
    return create_task(request, body, stop_at="subtitle")


@router.post("/audio", response_model=TaskResponse, summary="Generate audio only")
def create_audio(
    background_tasks: BackgroundTasks, request: Request, body: AudioRequest
):
    return create_task(request, body, stop_at="audio")


def create_task(
    request: Request,
    body: Union[TaskVideoRequest, SubtitleRequest, AudioRequest],
    stop_at: str,
):
    task_id = utils.get_uuid()
    request_id = base.get_task_id(request)
    try:
        if (
            stop_at == "video"
            and isinstance(body, TaskVideoRequest)
            and body.subtitle_enabled
        ):
            tm.video.validate_subtitle_colors(body)
            # 字体名可由 API 客户端直接提交，不能等到后台渲染时才发现路径越界。
            # 这里与渲染层共用目录边界校验，让非法请求在创建付费任务前返回 400。
            file_security.resolve_path_within_directory(
                utils.font_dir(), body.font_name or "STHeitiMedium.ttc"
            )
        task = {
            "task_id": task_id,
            "request_id": request_id,
            "params": body.model_dump(),
        }
        sm.state.update_task(task_id)
        try:
            task_manager.add_task(
                tm.start, task_id=task_id, params=body, stop_at=stop_at
            )
        except Exception:
            # 状态记录在调度前创建，默认标记为 processing。如果调度器没能
            # 接管任务（例如线程启动失败或 Redis 队列不可用），必须回滚该
            # 记录，否则 API 和 WebUI 会永久展示一个实际从未运行的任务。
            sm.state.delete_task(task_id)
            raise
        logger.success(f"Task created: {utils.to_json(task)}")
        return utils.get_response(200, task)
    except TaskQueueFullError as e:
        logger.warning(
            f"reject task because queue is full, request_id: {request_id}, task_id: {task_id}"
        )
        raise HttpException(
            task_id=task_id, status_code=429, message=f"{request_id}: {str(e)}"
        )
    except ValueError as e:
        raise HttpException(
            task_id=task_id, status_code=400, message=f"{request_id}: {str(e)}"
        )


def _run_type_beat_project_render(task_id: str, project_id: str) -> None:
    root = pathlib.Path(config.root_dir)
    script = root / "scripts" / "render_typebeat_project.py"
    output_root = pathlib.Path(
        os.environ.get(
            "TYPEBEAT_OUTPUT_ROOT", "/srv/data/n8n-media/store/strictlybeats"
        )
    )
    output = output_root / project_id / "final" / "moneyprinterturbo-master.mp4"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    sm.state.patch_task(
        task_id, progress=5, project_id=project_id, output_path=str(output)
    )
    try:
        result = subprocess.run(
            [sys.executable, str(script), project_id, "--output", str(output)],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=7200,
            check=False,
        )
        if result.returncode != 0 or not output.is_file():
            detail = (
                result.stderr or result.stdout or "type-beat render failed"
            ).strip()[-4000:]
            sm.state.patch_task(
                task_id,
                state=const.TASK_STATE_FAILED,
                progress=100,
                failed_stage="type_beat_render",
                error=detail,
            )
            return
        sm.state.patch_task(
            task_id,
            state=const.TASK_STATE_COMPLETE,
            progress=100,
            videos=[str(output)],
            output_path=str(output),
            manifest_path=str(output.with_suffix(".manifest.json")),
            render_engine="moneyprinterturbo-type-beat",
        )
    except subprocess.TimeoutExpired:
        sm.state.patch_task(
            task_id,
            state=const.TASK_STATE_FAILED,
            progress=100,
            failed_stage="type_beat_render",
            error="type-beat render exceeded 7200 seconds",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.exception(
            f"type-beat project render failed: task_id={task_id}, project_id={project_id}"
        )
        sm.state.patch_task(
            task_id,
            state=const.TASK_STATE_FAILED,
            progress=100,
            failed_stage="type_beat_render",
            error=str(exc),
        )


@router.post(
    "/type-beat/projects/assemble",
    summary="Assemble a canonical type-beat project from 10 free motion clips",
)
def assemble_type_beat_project(request: Request, body: dict):
    request_id = base.get_task_id(request)
    root = pathlib.Path(config.root_dir)
    script = root / "scripts" / "assemble_typebeat_project.py"
    if not isinstance(body, dict):
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: JSON object body required",
        )
    payload_file = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".json",
            prefix="mpt-typebeat-assemble-",
            dir=str(root / "storage" / "temp"),
            delete=False,
        ) as handle:
            json.dump(body, handle)
            payload_file = pathlib.Path(handle.name)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(root)
        result = subprocess.run(
            [sys.executable, str(script), "--payload", str(payload_file)],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=1200,
            check=False,
        )
        if result.returncode != 0:
            detail = (
                result.stderr or result.stdout or "type-beat assembly failed"
            ).strip()[-4000:]
            raise HttpException(
                task_id=request_id,
                status_code=422,
                message=f"{request_id}: {detail}",
            )
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        payload = json.loads(lines[-1]) if lines else {}
        return utils.get_response(200, payload)
    except json.JSONDecodeError as exc:
        raise HttpException(
            task_id=request_id,
            status_code=500,
            message=f"{request_id}: invalid assembly response: {exc}",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HttpException(
            task_id=request_id,
            status_code=504,
            message=f"{request_id}: type-beat assembly exceeded 1200 seconds",
        ) from exc
    finally:
        if payload_file is not None:
            payload_file.unlink(missing_ok=True)


@router.post(
    "/internal/type-beat/canonical-image-motion",
    summary="Trusted-LAN cinematic camera motion from a canonical still",
)
def render_canonical_still_motion_internal(request: Request, body: dict):
    """This is exact-image camera motion, never unverified generative I2V."""
    request_id = base.get_task_id(request)
    project_id = str(body.get("project_id") or "") if isinstance(body, dict) else ""
    host_path = str(body.get("host_path") or "") if isinstance(body, dict) else ""
    slot = body.get("slot") if isinstance(body, dict) else None
    duration = body.get("duration", 5) if isinstance(body, dict) else None
    try:
        slot = int(slot)
        duration = float(duration)
    except (TypeError, ValueError) as exc:
        raise HttpException(
            task_id=request_id, status_code=400, message="invalid slot/duration"
        ) from exc
    if (
        not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id)
        or not host_path.startswith("/srv/data/n8n-media/store/")
        or ".." in pathlib.Path(host_path).parts
        or pathlib.Path(host_path).suffix.lower()
        not in {".png", ".jpg", ".jpeg", ".webp"}
        or not 1 <= slot <= 10
        or not 2 <= duration <= 10
    ):
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message="untrusted canonical image input",
        )
    root = pathlib.Path(config.root_dir)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.canonical_still_motion_bridge",
            "--host-path",
            host_path,
            "--project-id",
            project_id,
            "--slot",
            str(slot),
            "--duration",
            str(duration),
        ],
        cwd=str(root),
        env=env,
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )
    if result.returncode != 0:
        raise HttpException(
            task_id=request_id,
            status_code=422,
            message="canonical image-motion render failed; verify source and slot state",
        )
    return utils.get_response(200, _parse_json_cli_output(result.stdout))


@router.post(
    "/internal/type-beat/canonical-still-coverage",
    summary="Trusted-LAN still coverage from an existing canonical image",
)
def render_canonical_still_coverage_internal(request: Request, body: dict):
    request_id = base.get_task_id(request)
    if not isinstance(body, dict):
        raise HttpException(
            task_id=request_id, status_code=400, message="object required"
        )
    project_id = str(body.get("project_id") or "")
    host_path = str(body.get("host_path") or "")
    try:
        ordinal = int(body.get("ordinal"))
        variant = int(body.get("variant", 0))
    except (TypeError, ValueError) as exc:
        raise HttpException(
            task_id=request_id, status_code=400, message="invalid ordinal/variant"
        ) from exc
    if (
        not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id)
        or not host_path.startswith("/srv/data/n8n-media/store/")
        or ".." in pathlib.Path(host_path).parts
        or pathlib.Path(host_path).suffix.lower()
        not in {".png", ".jpg", ".jpeg", ".webp"}
        or not 1 <= ordinal <= 50
        or not 0 <= variant <= 9
    ):
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message="untrusted canonical coverage input",
        )
    root = pathlib.Path(config.root_dir)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,sys; from scripts.canonical_still_motion_bridge import derive_scene_still; print(json.dumps(derive_scene_still(sys.argv[1],sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))))",
            host_path,
            project_id,
            str(ordinal),
            str(variant),
        ],
        cwd=str(root),
        env=env,
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )
    if result.returncode != 0:
        raise HttpException(
            task_id=request_id,
            status_code=422,
            message="canonical scene coverage failed; inspect source and scene state",
        )
    return utils.get_response(200, _parse_json_cli_output(result.stdout))


@router.post(
    "/internal/type-beat/full-motion/verify",
    summary="Independently QA Adobe full-motion master and retain publishing hold",
)
def verify_full_motion_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    project_id = str(body.get("project_id") or "") if isinstance(body, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id):
        raise HttpException(
            task_id=task_id, status_code=400, message="invalid project ID"
        )
    root = pathlib.Path(config.root_dir)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.qa_full_motion_project",
            "--project-id",
            project_id,
        ],
        cwd=str(root),
        env={**os.environ, "PYTHONPATH": str(root)},
        text=True,
        capture_output=True,
        timeout=1200,
        check=False,
    )
    if result.returncode != 0:
        raise HttpException(
            task_id=task_id,
            status_code=422,
            message="independent motion QA failed; inspect server report",
        )
    return utils.get_response(200, _parse_json_cli_output(result.stdout))


@router.post(
    "/internal/type-beat/full-motion/assemble",
    summary="Assemble 30–50 real Adobe Firefly video scenes with canonical WAV",
)
def assemble_full_motion_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    if not isinstance(body, dict) or len(
        body.get("scene_video_assets", [])
    ) not in range(30, 51):
        raise HttpException(
            task_id=task_id, status_code=400, message="30–50 generated videos required"
        )
    if len(json.dumps(body)) > 230000:
        raise HttpException(
            task_id=task_id, status_code=413, message="motion manifest too large"
        )
    root = pathlib.Path(config.root_dir)
    manifest_dir = root / "storage" / "typebeat-motion-manifests"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    identifier = uuid.uuid4().hex
    path = manifest_dir / f"{identifier}.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.assemble_full_motion_project",
                "--payload",
                str(path),
            ],
            cwd=str(root),
            env={**os.environ, "PYTHONPATH": str(root)},
            text=True,
            capture_output=True,
            timeout=360,
            check=False,
        )
        if result.returncode != 0:
            raise HttpException(
                task_id=task_id,
                status_code=422,
                message="motion assembly failed: verify rights/source, completeness and media",
            )
        return utils.get_response(200, _parse_json_cli_output(result.stdout))
    finally:
        path.unlink(missing_ok=True)


@router.post(
    "/internal/type-beat/canonical-still-coverage",
    summary="Trusted-LAN still coverage from an existing canonical image",
)
def render_canonical_still_coverage_internal(request: Request, body: dict):
    request_id = base.get_task_id(request)
    if not isinstance(body, dict):
        raise HttpException(task_id=request_id, status_code=400, message="object required")
    project_id = str(body.get("project_id") or "")
    host_path = str(body.get("host_path") or "")
    try:
        ordinal = int(body.get("ordinal"))
        variant = int(body.get("variant", 0))
    except (TypeError, ValueError) as exc:
        raise HttpException(task_id=request_id, status_code=400, message="invalid ordinal/variant") from exc
    if (not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id)
            or not host_path.startswith("/srv/data/n8n-media/store/")
            or ".." in pathlib.Path(host_path).parts
            or pathlib.Path(host_path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}
            or not 1 <= ordinal <= 50 or not 0 <= variant <= 9):
        raise HttpException(task_id=request_id, status_code=400, message="untrusted canonical coverage input")
    root = pathlib.Path(config.root_dir)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [sys.executable, "-c", "import json,sys; from scripts.canonical_still_motion_bridge import derive_scene_still; print(json.dumps(derive_scene_still(sys.argv[1],sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))))",
         host_path, project_id, str(ordinal), str(variant)],
        cwd=str(root), env=env, text=True, capture_output=True, timeout=240, check=False,
    )
    if result.returncode != 0:
        raise HttpException(task_id=request_id, status_code=422, message="canonical scene coverage failed; inspect source and scene state")
    return utils.get_response(200, json.loads(result.stdout))


@router.post(
    "/internal/type-beat/projects/assemble",
    summary="Trusted-LAN type-beat project assembly",
)
def assemble_type_beat_project_internal(request: Request, body: dict):
    return assemble_type_beat_project(request, body)


@router.post(
    "/internal/type-beat/r2-media/inspect",
    summary="Import a private R2 asset with SHA-256 and FFprobe validation for n8n",
)
def inspect_private_r2_media_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    try:
        from scripts.r2_media_intake import fetch_verified_media

        result = fetch_verified_media(
            signed_url=str(body.get("signed_url") or ""),
            asset_key=str(body.get("asset_key") or ""),
            expected_sha256=str(body.get("expected_sha256") or ""),
            project_id=str(body.get("project_id") or ""),
            clip_id=str(body.get("clip_id") or ""),
        )
    except (ValueError, TypeError) as exc:
        raise HttpException(task_id=task_id, status_code=422, message=str(exc)) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise HttpException(
            task_id=task_id,
            status_code=503,
            message="R2 signed media import or FFprobe unavailable",
        ) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/scene-reference/resolve",
    summary="Find the exact previous Firefly final-frame Adobe reference for the next moving scene",
)
def resolve_scene_reference_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    try:
        from scripts.scene_reference_handoff import resolve_previous

        result = resolve_previous(
            str(body.get("project_id") or ""),
            body.get("slot"),
            str(body.get("prompt") or ""),
            float(body.get("duration") or 5),
        )
    except (ValueError, TypeError, OSError, KeyError) as exc:
        raise HttpException(task_id=task_id, status_code=422, message=str(exc)) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/scene-reference/register",
    summary="Extract real motion final-frame, upload to Adobe, and atomically lock its reference",
)
def register_scene_reference_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    try:
        from scripts.scene_reference_handoff import register_scene

        result = register_scene(
            str(body.get("project_id") or ""),
            body.get("scene_result") or {},
        )
    except (ValueError, TypeError, OSError, KeyError) as exc:
        raise HttpException(task_id=task_id, status_code=422, message=str(exc)) from exc
    except subprocess.SubprocessError as exc:
        raise HttpException(
            task_id=task_id,
            status_code=503,
            message="Firefly frame extraction unavailable",
        ) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/modal-wav/preflight",
    summary="Verify exact Modal Suno WAV exists before generating paid motion clips",
)
def preflight_modal_wav_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    clip_id = str(body.get("clip_id") or "").strip() if isinstance(body, dict) else ""
    title = str(body.get("title") or "").strip() if isinstance(body, dict) else ""
    try:
        from scripts.modal_wav_preflight import verify_song

        result = verify_song(clip_id, title)
    except ValueError as exc:
        raise HttpException(task_id=task_id, status_code=422, message=str(exc)) from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        raise HttpException(
            task_id=task_id,
            status_code=503,
            message="Modal WAV catalog preflight failed; media generation held",
        ) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/projects/{project_id}/render-modal-sync",
    summary="Render 30–50 real motion scenes with the exact Modal library WAV",
)
def render_modal_motion_internal(
    request: Request,
    project_id: str = Path(..., description="Canonical music video project ID"),
    body: dict | None = None,
):
    task_id = base.get_task_id(request)
    if (
        body is None
        or body.get("modal_render") is not True
        or body.get("publishing_approved") is True
    ):
        raise HttpException(
            task_id=task_id,
            status_code=400,
            message="explicit Modal render request required",
        )
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id):
        raise HttpException(
            task_id=task_id, status_code=400, message="invalid project ID"
        )
    try:
        from scripts.modal_motion_gateway import render_modal

        result = render_modal(
            project_id,
            width=int(body.get("width", 1920)),
            height=int(body.get("height", 1080)),
        )
    except (ValueError, TypeError) as exc:
        raise HttpException(task_id=task_id, status_code=422, message=str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise HttpException(
            task_id=task_id,
            status_code=504,
            message="Modal render exceeded worker timeout; check ROG job state",
        ) from exc
    except RuntimeError as exc:
        raise HttpException(task_id=task_id, status_code=503, message=str(exc)) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/full-motion/verify-modal",
    summary="Independently QA Modal WAV full-motion master and keep publication held",
)
def verify_modal_motion_internal(request: Request, body: dict):
    task_id = base.get_task_id(request)
    project_id = str(body.get("project_id") or "") if isinstance(body, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", project_id):
        raise HttpException(
            task_id=task_id, status_code=400, message="invalid project ID"
        )
    try:
        from scripts.qa_modal_motion_project import verify

        result = verify(project_id)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        raise HttpException(
            task_id=task_id,
            status_code=422,
            message="Modal motion QA failed: " + str(exc)[-500:],
        ) from exc
    return utils.get_response(200, result)


@router.post(
    "/internal/type-beat/projects/{project_id}/render-sync",
    summary="Trusted-LAN synchronous type-beat render",
)
def render_type_beat_project_internal_sync(
    request: Request,
    project_id: str = Path(..., description="Canonical media-video project ID"),
):
    request_id = base.get_task_id(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", project_id):
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: invalid project id",
        )

    root = pathlib.Path(config.root_dir)
    script = root / "scripts" / "render_typebeat_project.py"
    output_root = pathlib.Path(
        os.environ.get(
            "TYPEBEAT_OUTPUT_ROOT", "/srv/data/n8n-media/store/strictlybeats"
        )
    )
    output = output_root / project_id / "final" / "moneyprinterturbo-master.mp4"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root)

    try:
        result = subprocess.run(
            [sys.executable, str(script), project_id, "--output", str(output)],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=7200,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HttpException(
            task_id=request_id,
            status_code=504,
            message=f"{request_id}: type-beat render exceeded 7200 seconds",
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise HttpException(
            task_id=request_id,
            status_code=500,
            message=f"{request_id}: type-beat render failed: {exc}",
        ) from exc

    if result.returncode != 0 or not output.is_file():
        detail = (result.stderr or result.stdout or "type-beat render failed").strip()[
            -4000:
        ]
        raise HttpException(
            task_id=request_id,
            status_code=422,
            message=f"{request_id}: {detail}",
        )

    manifest = output.with_suffix(".manifest.json")
    return utils.get_response(
        200,
        {
            "project_id": project_id,
            "output_path": str(output),
            "manifest_path": str(manifest),
            "render_engine": "moneyprinterturbo-type-beat",
            "render_mode": os.environ.get("TYPEBEAT_RENDER_MODE", "fast"),
        },
    )


@router.post(
    "/type-beat/projects/{project_id}/render",
    response_model=TaskResponse,
    summary="Render a canonical type-beat project",
)
def render_type_beat_project(
    background_tasks: BackgroundTasks,
    request: Request,
    project_id: str = Path(..., description="Canonical media-video project ID"),
):
    request_id = base.get_task_id(request)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", project_id):
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: invalid project id",
        )
    task_id = utils.get_uuid()
    sm.state.update_task(
        task_id,
        state=const.TASK_STATE_PROCESSING,
        progress=0,
        task_type="type_beat_project_render",
        project_id=project_id,
    )
    background_tasks.add_task(_run_type_beat_project_render, task_id, project_id)
    return utils.get_response(200, {"task_id": task_id})


@router.get("/tasks", response_model=TaskListResponse, summary="Get all tasks")
def get_all_tasks(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=1000),
):
    tasks, total = sm.state.get_all_tasks(page, page_size)
    request_id = base.get_task_id(request)
    endpoint = config.app.get("endpoint", "").rstrip("/")
    task_dir = utils.task_dir()

    response = {
        "tasks": [
            _task_response_data(task, endpoint, task_dir, request_id) for task in tasks
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
    return utils.get_response(200, response)


@router.get(
    "/tasks/{task_id}", response_model=TaskQueryResponse, summary="Query task status"
)
def get_task(
    request: Request,
    task_id: str = Path(..., description="Task ID"),
    query: TaskQueryRequest = Depends(),
):
    request_id = base.get_task_id(request)
    endpoint = config.app.get("endpoint", "").rstrip("/")
    task = sm.state.get_task(task_id)
    if task:
        task_dir = utils.task_dir()
        response_task = _task_response_data(task, endpoint, task_dir, request_id)
        return utils.get_response(200, response_task)

    raise HttpException(
        task_id=task_id, status_code=404, message=f"{request_id}: task not found"
    )


@router.delete(
    "/tasks/{task_id}",
    response_model=TaskDeletionResponse,
    summary="Delete a generated short video task",
)
def delete_video(request: Request, task_id: str = Path(..., description="Task ID")):
    request_id = base.get_task_id(request)
    task = sm.state.get_task(task_id)
    if task:
        if tm.is_task_busy(task):
            logger.warning(
                f"refuse to delete busy task, request_id: {request_id}, "
                f"task_id: {task_id}, state: {task.get('state')}, "
                f"cross_post_state: {task.get('cross_post_state')}"
            )
            raise HttpException(
                task_id=task_id,
                status_code=409,
                message=f"{request_id}: task is still running",
            )

        tasks_dir = utils.task_dir()
        current_task_dir = os.path.join(tasks_dir, task_id)
        if os.path.exists(current_task_dir):
            try:
                shutil.rmtree(current_task_dir)
            except FileNotFoundError:
                # Another completed-task deletion may remove this directory
                # after our existence check. Only accept an absent root;
                # partial deletion and other filesystem errors must keep state.
                if os.path.lexists(current_task_dir):
                    raise

        sm.state.delete_task(task_id)
        logger.success(f"video deleted: {utils.to_json(task)}")
        return utils.get_response(200)

    raise HttpException(
        task_id=task_id, status_code=404, message=f"{request_id}: task not found"
    )


@router.get(
    "/musics", response_model=BgmRetrieveResponse, summary="Retrieve local BGM files"
)
def get_bgm_list(request: Request):
    bgm_list = []
    for file in bgm_service.list_bgm_files():
        filename = os.path.basename(file)
        try:
            size = os.path.getsize(file)
        except OSError as exc:
            logger.warning(
                f"skip unavailable background music: name={filename}, error={exc}"
            )
            continue
        bgm_list.append(
            {
                "name": filename,
                "size": size,
                # 只返回文件名，避免把服务器绝对路径暴露给调用方。服务端会
                # 在 storage/bgm 和 resource/songs 两个白名单目录中重新解析。
                "file": filename,
            }
        )
    response = {"files": bgm_list}
    return utils.get_response(200, response)


@router.post(
    "/musics",
    response_model=BgmUploadResponse,
    summary="Upload a background music file",
    description=(
        "Validate an MP3, M4A, AAC, WAV, FLAC, OGG, OPUS, or WMA file up to "
        "30 MB and store it under an immutable UUID filename in storage/bgm."
    ),
    responses={
        400: {"description": "The filename, format, size, or audio stream is invalid"},
        500: {"description": "FFmpeg validation or persistent storage is unavailable"},
    },
)
def upload_bgm_file(request: Request, file: UploadFile = File(...)):
    request_id = base.get_task_id(request)
    try:
        safe_filename = bgm_service.save_bgm_upload(file.filename, file.file)
    except bgm_service.BgmUploadError as exc:
        # 上传失败通常可以由用户更换文件后恢复，因此记录 request_id 和明确原因，
        # 但不输出文件内容或绝对路径，避免日志泄露用户数据。
        logger.warning(
            f"background music upload rejected: request_id={request_id}, error={str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: {str(exc)}",
        )
    except bgm_service.BgmServiceError as exc:
        # 工具链或存储故障属于服务端问题，不能伪装成用户文件错误。日志保留
        # request_id 和内部原因，HTTP 响应只返回稳定文案，避免暴露服务器路径。
        logger.error(
            f"background music upload failed: request_id={request_id}, error={str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=500,
            message=f"{request_id}: background music validation is unavailable",
        )

    response = {"file": safe_filename}
    return utils.get_response(200, response)


@router.get(
    "/video_materials",
    response_model=VideoMaterialRetrieveResponse,
    summary="Retrieve local video materials",
)
def get_video_materials_list(request: Request):
    allowed_suffixes = material_upload_service.SUPPORTED_MATERIAL_EXTENSIONS
    local_videos_dir = utils.storage_dir("local_videos", create=True)
    video_materials_list = []
    with os.scandir(local_videos_dir) as entries:
        for entry in entries:
            if (
                entry.name.startswith(".")
                or pathlib.Path(entry.name).suffix.lower() not in allowed_suffixes
            ):
                continue
            try:
                # Do not follow links outside local_videos or list an upload
                # that disappeared while the directory was being scanned.
                if not entry.is_file(follow_symlinks=False):
                    continue
                size = entry.stat(follow_symlinks=False).st_size
            except OSError as exc:
                logger.warning(
                    f"skip unavailable local material: name={entry.name}, error={exc}"
                )
                continue
            video_materials_list.append(
                {"name": entry.name, "size": size, "file": entry.name}
            )
    # Keep ordered material selection stable across file systems and runs.
    video_materials_list.sort(key=lambda item: (item["name"].casefold(), item["name"]))
    response = {"files": video_materials_list}
    return utils.get_response(200, response)


@router.post(
    "/video_materials",
    response_model=VideoMaterialUploadResponse,
    summary="Upload the video material file to the local videos directory",
)
def upload_video_material_file(request: Request, file: UploadFile = File(...)):
    request_id = base.get_task_id(request)
    try:
        # Keep accepting browser-supplied client paths, but persist an immutable
        # UUID storage key so repeated names cannot overwrite queued task inputs.
        safe_filename = _sanitize_upload_filename(file.filename, request_id)
        stored_filename = material_upload_service.save_material_upload(
            safe_filename, file.file
        )
    except material_upload_service.MaterialUploadError as exc:
        logger.warning(
            f"local material upload rejected: request_id={request_id}, error={str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=400,
            message=f"{request_id}: {str(exc)}",
        )
    except material_upload_service.MaterialServiceError as exc:
        logger.error(
            f"local material upload failed: request_id={request_id}, error={str(exc)}"
        )
        raise HttpException(
            task_id=request_id,
            status_code=500,
            message=f"{request_id}: local material validation is unavailable",
        )

    response = {"file": stored_filename}
    return utils.get_response(200, response)


@router.get("/stream/{file_path:path}")
@router.head("/stream/{file_path:path}", summary="Inspect video stream metadata")
async def stream_video(request: Request, file_path: str):
    request_id = base.get_task_id(request)
    tasks_dir = utils.task_dir()
    video_path = _resolve_path_within_directory(tasks_dir, file_path, request_id)
    range_header = request.headers.get("Range")
    if range_header and request.headers.get("If-Range") is not None:
        # This stream does not publish strong ETag/Last-Modified validators.
        # An unverifiable If-Range must fall back to the full representation,
        # so a client cannot combine old cached bytes with a new video tail.
        range_header = None
    # The body is produced after this handler returns. Open now so a task
    # deletion or replacement between headers and iteration cannot make the
    # stream fail or mismatch the size used for Content-Range.
    try:
        video_file = open(video_path, "rb")
    except FileNotFoundError as exc:
        raise HttpException(
            task_id=request_id,
            status_code=404,
            message=f"{request_id}: file no longer exists",
        ) from exc
    try:
        video_size = os.fstat(video_file.fileno()).st_size
        if request.method == "HEAD":
            # Range applies to GET only. Close before returning metadata; no
            # generator or deferred background cleanup is needed for HEAD.
            video_file.close()
            return Response(
                media_type="video/mp4",
                headers={"Accept-Ranges": "bytes", "Content-Length": str(video_size)},
            )
        start, end = _parse_byte_range(range_header, video_size, request_id)
    except Exception:
        video_file.close()
        raise
    length = end - start + 1

    def file_iterator():
        try:
            video_file.seek(start, os.SEEK_SET)
            remaining = length
            while remaining > 0:
                data = video_file.read(min(4096, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            video_file.close()

    response = StreamingResponse(
        file_iterator(),
        media_type="video/mp4",
        background=BackgroundTask(video_file.close),
    )
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Length"] = str(length)
    if range_header:
        response.headers["Content-Range"] = f"bytes {start}-{end}/{video_size}"
        response.status_code = 206  # Partial Content

    return response


@router.get("/download/{file_path:path}")
@router.head("/download/{file_path:path}", summary="Inspect artifact download metadata")
async def download_video(request: Request, file_path: str):
    """
    download video
    :param request: Request request
    :param file_path: video file path, eg: /cd1727ed-3473-42a2-a7da-4faafafec72b/final-1.mp4
    :return: video file
    """
    request_id = base.get_task_id(request)
    tasks_dir = utils.task_dir()
    video_path = _resolve_path_within_directory(tasks_dir, file_path, request_id)
    file_path = pathlib.Path(video_path)
    filename = file_path.name
    media_type, _ = mimetypes.guess_type(filename)
    stat_result = None
    if request.method == "HEAD":
        try:
            stat_result = os.stat(video_path)
        except FileNotFoundError as exc:
            raise HttpException(
                task_id=request_id,
                status_code=404,
                message=f"{request_id}: file no longer exists",
            ) from exc
    response = FileResponse(
        path=video_path,
        filename=filename,
        media_type=media_type or "application/octet-stream",
        stat_result=stat_result,
    )
    if request.method == "HEAD":
        # Reuse FileResponse's metadata without reading its body or applying
        # GET-only Range processing to this HEAD request.
        return Response(headers=response.headers)
    return response

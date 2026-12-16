from pathlib import Path
import shutil
import time

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

from api.dependencies import workflow_engine
from api.routers.files import merge_uploaded_file_into_idea
from api.schemas.project import InterventionRequest, ProjectStartRequest
from api.services.project_helpers import (
    make_cancellation,
    make_progress_channel,
    stream_workflow_task,
)
from core.workflow.assistance import validate as validate_assistance
from config import settings

router = APIRouter(tags=["Workflow"])

REQUIRED_MODEL_FIELDS = (
    "llm_model",
    "vlm_model",
    "image_t2i_model",
    "image_it2i_model",
)

VIDEO_MODE_TO_MODEL_FIELD = {
    "first_frame": "video_first_frame_model",
    "start_end_frame": "video_start_end_model",
    "reference": "video_reference_model",
    "segment": "video_model",
}


def _active_video_model(values: dict) -> str:
    mode = values.get("video_generation_mode") or "first_frame"
    model_field = VIDEO_MODE_TO_MODEL_FIELD.get(mode, "video_first_frame_model")
    default_attr = {
        "video_first_frame_model": "VIDEO_FIRST_FRAME_MODEL",
        "video_start_end_model": "VIDEO_START_END_MODEL",
        "video_reference_model": "VIDEO_REFERENCE_MODEL",
    }.get(model_field, "VIDEO_MODEL")
    # Legacy session compatibility: fall back to the old single video_model field when mode-specific fields are absent.
    return values.get(model_field) or values.get("video_model") or getattr(settings, default_attr, "") or ""


def _require_model_fields(values: dict) -> None:
    missing = [field for field in REQUIRED_MODEL_FIELDS if not values.get(field)]
    if not _active_video_model(values):
        missing.append("video_model")
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Missing required model configuration: {', '.join(missing)}",
        )


@router.post("/api/project/start")
async def start_project(req: ProjectStartRequest):
    story = req.input_kind == "story"
    if story:
        if req.video_generation_mode != "segment":
            raise HTTPException(400, "长故事分集适用于 Segment 模式")
        if set(req.material_uses) - (set(req.reference_files) | set(req.video_references)):
            raise HTTPException(400, "素材用途须对应已上传的图片或视频")
        if req.episodes is not None and req.episodes <= 0:
            raise HTTPException(400, "集数必须为正整数")
        source = req.source_text or ""
        first_line = next((line.strip().lstrip("#").strip() for line in source.splitlines() if line.strip()), "")
        source_name = first_line[:72] + ("…" if len(first_line) > 72 else "")
        if req.file_path:
            if source.strip():
                raise HTTPException(400, "请选择上传文件或粘贴原文之一")
            from models.file_reader import FileReader
            root = Path(settings.TEMP_DIR).resolve()
            file = (root / req.file_path).resolve()
            if Path(req.file_path).name != req.file_path or file.parent != root or not file.is_file():
                raise HTTPException(400, "上传文件不存在")
            source = FileReader.extract_text(str(file))
            source_name = file.stem.partition("_")[2] or file.stem
        media_story = not source.strip() and not req.file_path and any(u.role in ("story","both") for u in req.material_uses.values())
        if media_story:
            source_name = next(name for name,u in req.material_uses.items() if u.role in ("story","both"))
        if (not source.strip() and not media_story) or source == "[错误: 后端未安装 PDF 解析插件]":
            raise HTTPException(400, "未能读取故事正文")
        final_idea = req.idea
    else:
        final_idea = merge_uploaded_file_into_idea(req.idea, req.file_path)
    llm_model = req.llm_model or settings.LLM_MODEL
    _require_model_fields(dict(req.model_dump(), llm_model=llm_model))

    session_id = str(time.time_ns()) if story else str(int(time.time() * 1000))
    meta = {
        "idea": final_idea,
        "user_textbox_input": req.idea,
        "style": req.style or getattr(settings, "STYLE", None) or "realistic",
        "video_ratio": req.video_ratio or "9:16",
        "video_resolution": req.video_resolution or "720P",
        "expand_idea": req.expand_idea if req.expand_idea is not None else True,
        "llm_model": llm_model,
        "vlm_model": req.vlm_model,
        "image_t2i_model": req.image_t2i_model,
        "image_it2i_model": req.image_it2i_model,
        # Legacy request/session compatibility: clients created before the split only send video_model.
        "video_first_frame_model": req.video_first_frame_model or req.video_model or getattr(settings, "VIDEO_FIRST_FRAME_MODEL", ""),
        "video_start_end_model": req.video_start_end_model or getattr(settings, "VIDEO_START_END_MODEL", ""),
        "video_reference_model": req.video_reference_model or getattr(settings, "VIDEO_REFERENCE_MODEL", ""),
        "video_generation_mode": req.video_generation_mode or getattr(settings, "VIDEO_GENERATION_MODE", "first_frame"),
        "video_model": req.video_model,
        "enable_concurrency": req.enable_concurrency if req.enable_concurrency is not None else True,
        "web_search": req.web_search if req.web_search is not None else False,
        "episodes": req.episodes if story or req.episodes is not None else 4,
    }
    if req.assistance:
        try:
            validate_assistance(req.assistance, meta["video_generation_mode"], meta["video_model"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        meta["assistance"] = req.assistance
    if meta["video_generation_mode"] == "segment":
        if req.episode_target_duration_s is not None:
            meta["episode_target_duration_s"] = req.episode_target_duration_s
        meta["style"] = (req.style or "").strip()
        if req.video_references:
            import json
            import math
            import subprocess
            visual_clips = [name for name in req.video_references if not (story and name in req.material_uses
                            and req.material_uses[name].role == "story")]
            if visual_clips and not _active_video_model(req.model_dump()).startswith("wan3.0"):
                raise HTTPException(400, "视频生成参考需要 Wan 3.0")
            if len(req.video_references) > 5:
                raise HTTPException(400, "每个项目最多使用五段全片参考视频")
            uploads = Path(settings.TEMP_DIR).resolve()
            folder = Path("code/result/video") / session_id / "sources"
            clips = []
            for filename, purpose in req.video_references.items():
                upload_path = (uploads / filename).resolve()
                if (upload_path.parent != uploads or Path(filename).name != filename
                        or upload_path.suffix.lower() != ".mp4" or not upload_path.is_file() or upload_path.stat().st_size > 100_000_000):
                    raise HTTPException(400, "请上传有效的 MP4 参考视频")
                try:
                    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(upload_path)],
                                check=True, capture_output=True, timeout=15)
                    info = json.loads(probe.stdout)
                    seconds = float(info["format"]["duration"])
                    if not info["streams"] or not math.isfinite(seconds) or seconds <= 0:
                        raise ValueError("invalid video")
                except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
                    raise HTTPException(400, "无法读取 MP4 参考视频") from exc
                use = req.material_uses.get(filename) if story else None
                if use and use.role != "visual":
                    reference_use = use.purpose or purpose.strip() or "Observe the visible events and subjects."
                else:
                    reference_use = purpose.strip() or "Match the visual style, materials and movement. Use the project's own characters, events and dialogue."
                clips.append(dict(path=str(folder / filename), purpose=reference_use, duration=seconds))
            if sum(clip["duration"] for clip in clips) > 15:
                raise HTTPException(400, "参考视频总长度不能超过 15 秒，请先选取片段")
            folder.mkdir(parents=True, exist_ok=True)
            for clip in clips:
                target = Path(clip["path"])
                shutil.copyfile(uploads / target.name, target)
            meta["video_references"] = clips
        if req.voice_references:
            import wave
            if not _active_video_model(req.model_dump()).startswith("wan3.0"):
                raise HTTPException(400, "角色音色参考需要 Wan 3.0")
            uploads = Path(settings.TEMP_DIR).resolve()
            folder = Path("code/result/audio") / session_id / "sources"
            voices = {}
            for speaker, filename in req.voice_references.items():
                name = speaker.strip()
                upload_path = (uploads / filename).resolve()
                if (not name or name.casefold() in {s.casefold() for s in voices}
                        or upload_path.parent != uploads or Path(filename).name != filename
                        or upload_path.suffix.lower() != ".wav" or not upload_path.is_file()):
                    raise HTTPException(400, "请为每份 WAV 参考音频指定唯一的角色和有效文件")
                try:
                    with wave.open(str(upload_path), "rb") as audio:
                        duration = audio.getnframes() / audio.getframerate()
                    if not 0 < duration <= 15 or upload_path.stat().st_size > 15_000_000:
                        raise ValueError("size or duration")
                except (wave.Error, EOFError, OSError, ValueError, ZeroDivisionError) as exc:
                    raise HTTPException(400, "请使用不超过 15 秒、15 MB 的 PCM WAV 音频") from exc
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(upload_path, folder / filename)
                voices[name] = str(folder / filename)
            meta["voice_references"] = voices
        if req.reference_files:
            from PIL import Image
            uploads = Path(settings.TEMP_DIR).resolve()
            folder = Path("code/result/image") / session_id / "sources"
            sources = []
            for name in dict.fromkeys(req.reference_files):
                path = (uploads / name).resolve()
                if Path(name).name != name or path.parent != uploads or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                    raise HTTPException(400, "无效的参考图文件名")
                try:
                    with Image.open(path) as image:
                        image.verify()
                except (OSError, ValueError) as exc:
                    raise HTTPException(400, "参考图不存在或无法读取") from exc
                sources.append(path)
            folder.mkdir(parents=True, exist_ok=True)
            for path in sources:
                shutil.copyfile(path, folder / path.name)
            meta["reference_files"] = [str(folder / path.name) for path in sources]
    meta["video_model"] = _active_video_model(meta)
    if story:
        from core.story_episodes import source_path
        dest = source_path(session_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(source, encoding="utf-8")
        meta["media_story"] = media_story
        meta["story_source_name"] = source_name
        meta["material_uses"] = {name:use.model_dump() for name,use in req.material_uses.items()}
        story_only = {name for name,use in req.material_uses.items() if use.role == "story"}
        for key, story_key in (("reference_files","story_only_images"),("video_references","story_only_videos")):
            visual, narrative = [], []
            for item in meta.get(key, []):
                path = item["path"] if isinstance(item,dict) else item
                (narrative if Path(path).name in story_only else visual).append(item)
            meta[key] = visual
            meta[story_key] = narrative
    session = workflow_engine.create_session(session_id, meta)

    return {
        "session_id": session_id,
        "status": session["status"],
        "params": {
            "idea": final_idea,
            "file_path": req.file_path,
            "style": req.style,
            "llm_model": meta["llm_model"],
            "vlm_model": meta["vlm_model"],
            "image_t2i_model": meta["image_t2i_model"],
            "image_it2i_model": meta["image_it2i_model"],
            "video_first_frame_model": meta["video_first_frame_model"],
            "video_start_end_model": meta["video_start_end_model"],
            "video_reference_model": meta["video_reference_model"],
            "assistance": meta.get("assistance"),
            "video_generation_mode": meta["video_generation_mode"],
            "video_model": meta["video_model"],
            "episodes": meta["episodes"],
            "video_ratio": meta["video_ratio"],
            "video_resolution": meta["video_resolution"],
        }
    }


@router.post("/api/project/{session_id}/execute/{stage}")
async def execute_stage(session_id: str, stage: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}

    state, input_data = workflow_engine.prepare_stage_execution(session_id, stage, body)
    _require_model_fields(input_data)

    cancellation_check, on_disconnect = make_cancellation(workflow_engine, session_id)
    progress_events, event_trigger, progress_callback = make_progress_channel()

    return StreamingResponse(
        stream_workflow_task(
            request=request,
            workflow_engine=workflow_engine,
            state=state,
            stage=stage,
            input_data=input_data,
            cancellation_check=cancellation_check,
            progress_callback=progress_callback,
            progress_events=progress_events,
            event_trigger=event_trigger,
            include_payload_summary=True,
            on_disconnect=on_disconnect,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/project/{session_id}/status")
async def get_project_status(session_id: str):
    snapshot = workflow_engine.get_status_snapshot(session_id)
    if not snapshot:
        raise HTTPException(404, "Session not found")
    return snapshot


@router.get("/api/project/{session_id}/status/from_disk")
async def get_project_status_from_disk(session_id: str):
    # 兼容旧前端路由名；实际读取统一走 WorkflowEngine 的内存状态入口。
    snapshot = workflow_engine.get_status_snapshot(session_id)
    if not snapshot:
        raise HTTPException(404, "Session not found")
    return snapshot


@router.get("/api/project/{session_id}/artifact/{stage}")
async def get_artifact(session_id: str, stage: str):
    try:
        artifact = workflow_engine.get_artifact_snapshot(session_id, stage)
    except KeyError:
        raise HTTPException(404, "Session not found")

    if artifact is not None:
        return {"stage": stage, "artifact": artifact}

    raise HTTPException(404, f"Artifact for stage '{stage}' not found")


@router.patch("/api/project/{session_id}/models")
async def update_models(session_id: str, request: Request):
    body = await request.json()
    allowed_keys = (
        "llm_model",
        "vlm_model",
        "image_t2i_model",
        "image_it2i_model",
        "video_model",
        "video_first_frame_model",
        "video_start_end_model",
        "video_reference_model",
        "video_generation_mode",
        "video_ratio",
        "video_resolution",
        "style",
        "enable_concurrency",
    )
    try:
        return workflow_engine.update_session_meta(session_id, body if isinstance(body, dict) else {}, allowed_keys)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError:
        raise HTTPException(404, "Session not found")


@router.post("/api/project/{session_id}/artifact/{stage}/upload_image")
async def upload_artifact_image(
    session_id: str,
    stage: str,
    item_type: str = Form(...),
    item_id: str = Form(...),
    file: UploadFile = File(...),
):
    """Upload a user-provided image into a stage artifact and persist the session."""
    try:
        return workflow_engine.upload_artifact_image(
            session_id=session_id,
            stage=stage,
            item_type=item_type,
            item_id=item_id,
            file_obj=file.file,
            filename=file.filename or "",
        )
    except KeyError:
        raise HTTPException(404, "Session not found")
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, detail=str(exc)) from exc


@router.patch("/api/project/{session_id}/artifact/{stage}")
async def update_artifact(session_id: str, stage: str, request: Request):
    """保存用户在某阶段的选择/修改，同时更新内存状态和磁盘快照。"""
    body = await request.json()
    try:
        return workflow_engine.update_artifact(session_id, stage, body if isinstance(body, dict) else {})
    except KeyError:
        raise HTTPException(404, "Session not found")
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


@router.post("/api/project/{session_id}/intervene")
async def intervene(session_id: str, req: InterventionRequest, request: Request):
    try:
        state, input_data = workflow_engine.prepare_intervention_execution(
            session_id=session_id,
            stage=req.stage,
            modifications=req.modifications,
        )
    except KeyError:
        raise HTTPException(404, "Session not found")

    cancellation_check, on_disconnect = make_cancellation(workflow_engine, session_id)
    progress_events, event_trigger, progress_callback = make_progress_channel()

    return StreamingResponse(
        stream_workflow_task(
            request=request,
            workflow_engine=workflow_engine,
            state=state,
            stage=req.stage,
            input_data=input_data,
            cancellation_check=cancellation_check,
            progress_callback=progress_callback,
            progress_events=progress_events,
            event_trigger=event_trigger,
            intervention=req.modifications,
            on_disconnect=on_disconnect,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/api/project/{session_id}/continue")
async def continue_workflow(session_id: str):
    if not workflow_engine.get_status_snapshot(session_id):
        raise HTTPException(404, "Session not found")
    return await workflow_engine.continue_workflow(session_id)


@router.post("/api/project/{session_id}/stop")
async def stop_project(session_id: str):
    workflow_engine.stop_session(session_id)
    return {"status": "stopped", "session_id": session_id}


@router.get("/api/project/{session_id}/scene/{scene_number}/assets")
async def check_scene_assets(session_id: str, scene_number: int):
    try:
        return workflow_engine.get_scene_asset_counts(session_id, scene_number)
    except KeyError:
        raise HTTPException(404, "Session not found")

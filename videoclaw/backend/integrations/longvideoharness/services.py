"""Execute diagnostic requests using the current project's configured providers."""
from longvideoharness.diagnostics.detection.protocol import MODEL
from longvideoharness.diagnostics.diagnosis.provider import attachment


def judge(prompt, paths, *, json_object=False):
    from openai import OpenAI, APIStatusError
    from config import Config, project_dashscope_key
    from core.production import read_json
    base = Config.DASHSCOPE_BASE_URL.rstrip("/").removesuffix("/api/v1").removesuffix("/compatible-mode/v1")
    options = {"response_format":{"type":"json_object"}} if json_object else {}
    if json_object and "json" not in prompt.lower():
        prompt += "\nReturn a JSON object."
    content = [attachment(p) for p in paths] + [{"type": "text", "text": prompt}]
    try:
        with OpenAI(api_key=project_dashscope_key(), base_url=base+"/compatible-mode/v1",
                    timeout=120, max_retries=2) as client:
            stream = client.chat.completions.create(model=MODEL, messages=[{"role":"user","content":content}],
                stream=True, modalities=["text"], max_tokens=6000, extra_body={"enable_thinking":False}, **options)
            answer = "".join(c.choices[0].delta.content or "" for c in stream if c.choices)
    except APIStatusError as exc:
        raise RuntimeError(f"DashScope HTTP {exc.status_code}: {exc.code or 'request_failed'}") from None
    return read_json(answer)


def anticipate(memory, segments, artifacts, data):
    from core.harness_hooks import anticipate as forecast
    return forecast(memory, segments, artifacts, data)


def allowed_reference(path, data):
    from core import production_media
    return production_media.allowed_reference(path, data)


def media_snapshot(params):
    from core import harness_hooks
    return harness_hooks.media_snapshot(params)


def generate_image(**kwargs):
    from config import project_dashscope_key
    from models.image_client import ImageClient
    return ImageClient(dashscope_api_key=project_dashscope_key()).generate_image(**kwargs)


def _video_client():
    from config import project_dashscope_key
    from models.video_client import VideoClient
    return VideoClient(dashscope_api_key=project_dashscope_key())


def submit_video(memory, segment_id, command, prompt, path, params):
    from core.harness_hooks import TracedClient, capture_repair_receipt
    client = TracedClient(_video_client(), memory, segment_id, [command])
    with capture_repair_receipt(lambda _: None):
        return client.generate_video(prompt=prompt, save_path=path, **params)


def resume_video(task_id, path):
    return _video_client().Dashscope_client.resume_video(task_id, path)


def usable_video(path):
    from core import production_media
    return production_media.usable_video(path)


def audit(store):
    from core import harness_outer
    return harness_outer.audit(store)


def reference_service(memory):
    from .executor import ProductionServices
    return ProductionServices(memory)

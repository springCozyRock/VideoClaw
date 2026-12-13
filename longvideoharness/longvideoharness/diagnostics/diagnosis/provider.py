"""Send the evidence selected for each diagnostic dimension to DashScope Omni."""
import base64
import mimetypes
from pathlib import Path

from longvideoharness.diagnostics.detection.protocol import MODEL


def attachment(path):
    path = Path(path)
    media = mimetypes.guess_type(path.name)[0] or ""
    if not media.startswith(("image/", "video/", "audio/")):
        raise ValueError("Unsupported diagnostic media type")
    data = path.read_bytes()
    if (len(data) + 2) // 3 * 4 > 10_000_000:
        raise ValueError("Diagnostic media exceeds inline API limit")
    uri = f"data:{media};base64," + base64.b64encode(data).decode("ascii")
    if media.startswith("audio/"):
        return {"type": "input_audio", "input_audio": {"data": uri, "format": path.suffix[1:]}}
    kind = "video_url" if media.startswith("video/") else "image_url"
    return {"type": kind, kind: {"url": uri}}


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


def judge_object(prompt, paths):
    return judge(prompt, paths, json_object=True)


from longvideoharness.adaptive import fingerprint


class ContextOverflow(Exception):
    pass


def measured_judge(store, review, stage, delegate):
    def call(prompt,paths):
        fits=len(prompt)<=32000 and len(paths)<=16
        summary=dict(stage=stage,text_chars=len(prompt),attachments=len(paths),within_limit=fits,
                     prompt_digest=fingerprint(prompt))
        if fits:
            summary.update(prompt=prompt,media=list(map(str,paths)))
        store.record("repair_model_input",fingerprint([review,stage,summary]),summary,inputs=[review])
        if not fits:
            raise ContextOverflow("单次归因上下文超出上限，需缩小取证范围")
        return delegate(prompt,paths)
    return call

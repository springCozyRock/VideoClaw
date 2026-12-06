"""VideoClaw's configured Qwen gateway, with an inline fallback for SDK upload collisions."""
import base64
import mimetypes
from pathlib import Path

from .protocol import MODEL


def judge(prompt,paths):
    from core.production_media import review_json
    try:
        return review_json(prompt,paths,dict(vlm_model=MODEL,session_id="lvh_diagnostic"))
    except RuntimeError as exc:
        if "FileAlreadyExists" not in str(exc):
            raise
    # The SDK's local-file upload can race when two checks share an immutable image.
    # Retry via the same configured provider and same image bytes, without an OSS object name.
    from models.vlm_dashscope import QwenVLClient
    from core.production import read_json
    urls = []
    for path in paths:
        mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
        urls.append("data:"+mime+";base64,"+base64.b64encode(Path(path).read_bytes()).decode("ascii"))
    return read_json(QwenVLClient().chat(prompt,urls,MODEL,parameters={"max_tokens":5000}))

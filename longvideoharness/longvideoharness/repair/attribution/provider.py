"""Send the evidence selected for each diagnostic dimension to DashScope Omni."""
import base64
import mimetypes
from pathlib import Path

from longvideoharness.adapters.production import production_host
from longvideoharness.repair.detection.protocol import MODEL as MODEL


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
    return production_host().judge(prompt, paths, json_object=json_object)


def judge_object(prompt, paths):
    return judge(prompt, paths, json_object=True)


from longvideoharness.memory.l1_context.reference_selection import fingerprint


class ContextOverflow(Exception):
    pass


def measured_judge(store, review, stage, delegate):
    def call(prompt,paths):
        fits=len(prompt)<=32000 and len(paths)<=16
        summary=dict(stage=stage,text_chars=len(prompt),attachments=len(paths),within_limit=fits,
                     prompt_digest=fingerprint(prompt))
        if fits:
            summary.update(prompt=prompt,media=list(map(str,paths)))
        request = store.record("repair_model_input",fingerprint([review,stage,summary]),summary,inputs=[review])
        if not fits:
            raise ContextOverflow("单次归因上下文超出上限，需缩小取证范围")
        from time import monotonic_ns
        started = monotonic_ns()
        status = "error"
        try:
            result = delegate(prompt,paths)
            status = "returned"
            return result
        finally:
            store.record("repair_model_call", f"{request}/{started}",
                         dict(stage=stage, status=status, elapsed_ns=monotonic_ns()-started), inputs=[request])
    return call

"""Resolve the web project's fixed segment preset without changing process defaults."""
import os
from importlib.util import find_spec
from typing import Literal

Assistance = Literal["basic", "memory", "repair"]


def available():
    return bool(os.getenv("LONGVIDEOHARNESS_ROOT")) and find_spec("longvideoharness") is not None


def validate(preset, mode, model):
    if not preset:
        return
    if mode != "segment":
        raise ValueError("已选的长视频策略仅适用于逐片段规划，请新建项目切换生成方式")
    if preset == "repair" and not (model or "").startswith("wan"):
        raise ValueError("自动修复仅支持 Wan 视频模型")
    if preset != "basic" and not available():
        raise ValueError("服务器未启用长视频记忆，请检查 LongVideoHarness 安装及存储配置")


def apply(meta, data):
    # Stage payloads and old artifacts must not change an explicit project choice.
    preset = meta.get("assistance")
    if not preset:
        return
    validate(preset, meta["video_generation_mode"], meta["video_model"])
    repair = preset == "repair"
    data.update(video_generation_mode=meta["video_generation_mode"],
                video_model=meta["video_model"],
                memory_policy="off" if preset == "basic" else "on",
                harness_policy="adaptive" if repair else "standard",
                repair_policy="on" if repair else "off")

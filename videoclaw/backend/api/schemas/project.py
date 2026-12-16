from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, PositiveInt

from core.workflow.assistance import Assistance


class MaterialUse(BaseModel):
    role: Literal["story", "visual", "both"] = "visual"
    purpose: str = ""


class ProjectStartRequest(BaseModel):
    idea: str = ""
    input_kind: Literal["idea", "story"] = "idea"
    source_text: Optional[str] = None
    file_path: Optional[str] = None
    reference_files: list[str] = []
    material_uses: dict[str, MaterialUse] = {}
    video_references: dict[str, str] = {}
    voice_references: dict[str, str] = {}
    style: Optional[str] = None
    video_ratio: Optional[str] = "9:16"
    video_resolution: Optional[str] = "720P"
    expand_idea: Optional[bool] = True
    llm_model: Optional[str] = None
    vlm_model: Optional[str] = None
    image_t2i_model: Optional[str] = None
    image_it2i_model: Optional[str] = None
    video_model: Optional[str] = None
    video_first_frame_model: Optional[str] = None
    video_start_end_model: Optional[str] = None
    video_reference_model: Optional[str] = None
    assistance: Optional[Assistance] = None
    video_generation_mode: Optional[str] = "first_frame"
    enable_concurrency: Optional[bool] = True
    web_search: Optional[bool] = False
    episodes: Optional[int] = None
    episode_target_duration_s: Optional[PositiveInt] = None


class InterventionRequest(BaseModel):
    stage: str
    modifications: Dict[str, Any]

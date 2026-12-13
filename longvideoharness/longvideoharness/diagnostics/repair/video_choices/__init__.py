"""Background alternatives for a confirmed clip defect. Assembly takes a single snapshot."""
import secrets

from longvideoharness.diagnostics.detection.native import frames
from longvideoharness.diagnostics.diagnosis.provider import judge
from .repair_strategy_prepare import (
    editable, live_strategy, original_request, prepare_media, prepare_text, revised_reference,
)
from .round_reservation import accepted_round, assembly_choice, reserve_round
from .video_choice_schedule import rank_videos, schedule_video_choices

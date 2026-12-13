"""Production triggers for bound appearance text and persistent setting materials."""
from longvideoharness.diagnostics.diagnosis.provider import judge
from longvideoharness.diagnostics.verification.render_review import OUTCOME, review_render
from .reference_image_ticket import (
    IMAGE, PAIR, baseline_rows, forecast, reference_tickets, resolve_references,
    scoped_notes, select_available, submission_guard, warm_references,
)
from .segment_submission_checks import SegmentChecks
from .storyboard_text_ticket import TEXT, VERIFY, _items, apply_text, text_ticket

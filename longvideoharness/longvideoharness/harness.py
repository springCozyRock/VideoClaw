"""Public entry point for production hosts and replay clients."""
from . import dreaming
from .hooks import Hooks, StageBlocked
from .memory.l1_context import evidence
from .memory.l4_transcripts.lineage import ancestors, downstream
from .memory.l4_transcripts.store import Transcripts
from .memory.l4_transcripts.subscriptions import Subscription


class Harness(Transcripts):
    def __init__(self, directory, *, hooks=None):
        super().__init__(directory)
        self.hooks = hooks or Hooks()

    def lineage(self, seq):
        return ancestors(self, seq)

    def affected(self, seq, *, within=None):
        return downstream(self, seq, within=within)

    def register_view(self, **view):
        from .memory.l3_representations.visual_memory.views import register
        return register(self, **view)

    def record_event(self, **event):
        from .memory.l3_representations.world_state.events import record
        return record(self, **event)

    def state_at(self, **query):
        return self.retrieve(task="world_state", **query)

    def events(self, **query):
        return self.retrieve(task="world_events", **query)["items"]

    def before_step(self, **query):
        """Compile a budgeted context and pin its evidence."""
        if query.get("task") == "shot_video":
            from .memory.l1_context.shot_video import compile_segment
            return compile_segment(self, **query)
        from .memory.l1_context.compiler import compile_context
        return compile_context(self, **query)

    def after_artifact(self, seq, *, checks=(), require_pass=False):
        """Check the committed version before the host starts downstream work."""
        from .repair.detection.stage_gate import assess
        decision = assess(self, seq, (*self.hooks.checks, *checks))
        if require_pass and decision["status"] == "blocked":
            raise StageBlocked(decision)
        return decision

    def repair_finding(self, episode, finding, judge, *, max_segments=1, image_model=None,
                       render_candidate=None):
        """Run a grounded repair. A live host can incur rendering and evaluation costs."""
        from .repair.episode_loop import close_loop
        return close_loop(self, episode, finding, judge, max_segments=max_segments,
                          image_model=image_model, render_candidate=render_candidate)

    def retrieve(self, **query):
        if query.get("task") == "visual_memory":
            from .memory.l3_representations.visual_memory.views import retrieve
            query.pop("task")
            return retrieve(self, **query)
        if query.get("task") in ("world_state", "world_events"):
            from .memory.l3_representations.world_state.state import retrieve
            return retrieve(self, **query)
        if query.get("task") == "segment_opening":
            from .memory.l3_representations.spatial import retrieve
            return retrieve(self, **query)
        if query.get("task") in ("entity_timeline", "story_events"):
            from .memory.l3_representations.story_events import retrieve
            return retrieve(self, **query)
        return evidence.retrieve(self, **query)

    def dream(self, batch_size=64):
        return dreaming.dream(self, batch_size)

    def schedule_dream(self):
        from .dreaming.worker import schedule
        return schedule(self)

    def subscribe(self, name, handler, *, kinds=(), start="latest"):
        return Subscription(self, name, handler, kinds, start)

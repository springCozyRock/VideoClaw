from longvideoharness.event_log import dream_cursor as dreaming
from longvideoharness.event_log import evidence_retrieve as memory
from longvideoharness.event_log.transcript_store import Transcripts


class Harness(Transcripts):
    def retrieve(self, **query):
        if query.get("task") == "segment_opening":
            from longvideoharness.spatial_memory.segment_spatial_facts import retrieve
            return retrieve(self, **query)
        return memory.retrieve(self, **query)

    def dream(self, batch_size=64):
        return dreaming.dream(self, batch_size)

    def subscribe(self, name, handler, *, kinds=(), start="latest"):
        from longvideoharness.event_log.event_subscription import Subscription
        return Subscription(self, name, handler, kinds, start)

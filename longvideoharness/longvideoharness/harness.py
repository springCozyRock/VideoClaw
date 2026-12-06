from . import dreaming, memory
from .transcripts import Transcripts


class Harness(Transcripts):
    def retrieve(self, **query):
        if query.get("task") == "segment_opening":
            from .spatial import retrieve
            return retrieve(self, **query)
        return memory.retrieve(self, **query)

    def dream(self, batch_size=64):
        return dreaming.dream(self, batch_size)

    def subscribe(self, name, handler, *, kinds=(), start="latest"):
        from .subscriptions import Subscription
        return Subscription(self, name, handler, kinds, start)

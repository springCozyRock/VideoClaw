from . import dreaming, memory
from .transcripts import Transcripts


class Harness(Transcripts):
    def retrieve(self, **query):
        return memory.retrieve(self, **query)

    def dream(self, batch_size=64):
        return dreaming.dream(self, batch_size)

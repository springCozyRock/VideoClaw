"""Publish selected-clip spatial observations and output reviews before the stage ends."""
from longvideoharness.background_jobs import cue, ready_value, ready_version
from longvideoharness.repair.verification.render_review import OUTCOME, review_render

class SegmentChecks:
    """Schedule selected-clip work and publish its outcome before completing the stage."""

    def __init__(self, memory, catalog, spatial):
        self.store = memory.store
        self.catalog = catalog
        self.spatial = spatial
        self.structured = False
        self.observations = {}
        self.reviews = []
        self.requires_review = False
        self.wait_seconds = 0.0

    def selected(self, seg, clip, selection):
        if self.spatial:
            from longvideoharness.adapters.spatial_videoclaw import observation_ticket, participants
            ticket = observation_ticket(self.store,seg,selection,catalog=self.catalog,structured=self.structured)
            clip["spatial_observation"] = dict(status="pending", task=ticket[0])
            self.observations[(seg["episode_number"],seg["segment_number"])] = (
                ticket,clip,set(participants(seg,self.catalog,structured=self.structured)[0]))

    def review(self, clip, ticket):
        clip["output_review"] = dict(status="not_applicable")
        if ticket:
            clip["output_review"] = dict(status="pending", task=ticket[0])
            self.reviews.append((ticket,clip))

    def resolve(self, ticket, clip, field):
        from time import monotonic
        if clip[field]["status"] != "pending":
            return
        start = monotonic()
        try:
            if not ready_version(self.store,ticket) and not ticket[1].done():
                return
            if ticket[1].done():
                ticket[1].result()  # propagate a completed worker failure into the stage diagnostics
            value = ready_value(self.store,ticket,clip["id"])
            detail = dict(status="complete", task=ticket[0], **value)
            if field == "output_review":
                detail["results"] = self.store.get(value["review"])["data"]["results"]
                if any(r["status"] == "conflict" for r in detail["results"]):
                    detail["status"] = "conflict"
        except Exception as exc:
            detail = dict(status="failed",task=ticket[0],error=type(exc).__name__,reason=str(exc)[:300])
        clip[field] = detail
        self.wait_seconds += monotonic() - start
        if detail["status"] in ("failed", "conflict"):
            self.requires_review = True

    def await_previous(self, seg, timeout=2.0):
        """Bound the critical path to an adjacent, same-scene shared participant."""
        from concurrent.futures import wait
        from time import monotonic
        from longvideoharness.adapters.spatial_videoclaw import participants
        prior = self.observations.get((seg["episode_number"], seg["segment_number"] - 1))
        if not prior or seg.get("time_jump") or seg.get("continuity_break"):
            return None
        ticket, clip, people = prior
        if clip["scene_id"] != seg["scene_id"]:
            return None
        first = seg["shots"][0]
        if "visible_cast" in first:
            needed = {p["entity_id"] for p in first["visible_cast"]}
        else:
            _, types = participants(seg, self.catalog, structured=self.structured)
            needed = {key for key, group in types.items() if group != "settings"}
        if not people.intersection(needed):
            return None
        start = monotonic()
        if not ready_version(self.store, ticket) and not ticket[1].done():
            wait([ticket[1]], timeout=max(timeout, 0))
        self.wait_seconds += monotonic() - start
        self.resolve(ticket, clip, "spatial_observation")
        status = clip["spatial_observation"]["status"]
        return None if status == "complete" else "observation_" + status

    def opening(self, seg, prompt):
        from longvideoharness.adapters.spatial_videoclaw import opening, participants
        prior = self.observations.get((seg["episode_number"],seg["segment_number"]-1))
        if prior and prior[1]["scene_id"] == seg["scene_id"] and prior[2].intersection(participants(seg,self.catalog)[0]):
            self.resolve(prior[0], prior[1], "spatial_observation")
            if prior[1]["spatial_observation"]["status"] == "failed":
                return [], []
        return opening(self.store,seg,prompt,catalog=self.catalog,ready_only=True)

    def finish(self):
        from time import monotonic
        from longvideoharness.memory.l3_representations.spatial import export_memory
        for ticket, clip, _ in self.observations.values():
            self.resolve(ticket,clip,"spatial_observation")
        for ticket, clip in self.reviews:
            self.resolve(ticket,clip,"output_review")
        start = monotonic()
        export_task = None
        if self.observations:
            jobs=[entry[0] for entry in self.observations.values()]
            def publish(_):
                for job in jobs:
                    try:
                        job[1].result()
                    except Exception:
                        continue  # still export completed observations
                export_memory(self.store)
                return dict(exported=True)
            export_task=cue(self.store,"spatial-export",[j[0] for j in jobs],publish)[0]
        pending = sum(c[f]["status"]=="pending" for f,clips in (("output_review",[c for _,c in self.reviews]),
                      ("spatial_observation",[c for _,c,_ in self.observations.values()])) for c in clips)
        return dict(status="needs_review" if self.requires_review else "pending" if pending else "complete",pending=pending,
                    export_task=export_task,observations=len(self.observations),reviews=len(self.reviews),
                    wait_seconds=round(self.wait_seconds,3),export_seconds=round(monotonic()-start,3))

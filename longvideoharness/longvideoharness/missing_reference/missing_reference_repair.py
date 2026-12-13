"""A missing-reference job has one edit and one segment render, driven by committed events."""
from longvideoharness.event_log.transcript_store import encode
from longvideoharness.scene_reference.adaptive_reference_policy import fingerprint


class MissingReferenceRepair:
    kinds = ("repair_requested", "repair_candidate", "repair_ready")

    def __init__(self, store, services):
        self.store = store
        self.services = services

    def enqueue(self, decision, snapshot):
        event = self.store.get(decision)
        if event["kind"] != "injected_context" or event["data"]["ready"]:
            raise ValueError("Expected a blocked context decision")
        views = [self.store.get(seq) for seq in event["inputs"]]
        bindings = [v["data"] for v in views if v["kind"]=="representation"]
        key = fingerprint([snapshot,bindings,event["data"]["missing"]])
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT seq FROM events WHERE kind='repair_requested' AND key=?",(key,)).fetchone()
            if prior:
                return prior[0]
            payload = tuple(map(encode,(snapshot,[decision],[],[])))
            return self.store._insert(db,"repair_requested",key,payload,[decision])

    def subscription(self, request):
        job = self.store.get(request)
        if job["kind"] != "repair_requested":
            raise ValueError("Expected a repair request")
        key = job["key"]

        def handle(event):
            if event["key"] != key or self.store.latest("repair_outcome",key):
                return
            kind = event["kind"]
            if kind == "repair_requested" and self.store.latest("repair_candidate",key):
                return
            if kind == "repair_candidate" and self.store.latest("repair_ready",key):
                return
            if kind == "repair_requested":
                decision = self.store.get(job["inputs"][0])
                missing = decision["data"]["missing"]
                if len(missing) != 1:
                    self.finish(job,event,"waiting","requires multiple reference repairs")
                    return
                item = missing[0]
                views = [self.store.get(seq) for seq in decision["inputs"]]
                view = next((v["data"] for v in views if v["kind"]=="representation"
                             and v["data"]["look"]==item["look"]),None)
                if not item["requirement"] or not view or not view["candidates"]:
                    self.finish(job,event,"waiting","no grounded edit or eligible source image")
                    return
                base = view["candidates"][0]
                edit = dict(look=item["look"],source=base,requirement=item["requirement"],
                    prompt="Edit only the object identified by this source requirement: "+item["requirement"]+
                    ". Make its physical material clearly visible. Preserve all other objects, their positions, "
                    "room layout, viewpoint, lighting and visual style. Add no characters or text.")
                previous = self.store.latest("reference_edit",key)
                command = self.store.record("reference_edit",key,edit,inputs=[request,base])
                candidate = self.services.generate_reference(job,edit,resume=bool(previous))
                if candidate is None:
                    self.finish(job,event,"waiting","image submission unresolved; automatic resubmission stopped")
                else:
                    self.store.record("repair_candidate",key,dict(path=candidate,look=item["look"]),inputs=[command])
            elif kind == "repair_candidate":
                decision = self.services.reselect(job,event)
                if not decision["ready"]:
                    self.finish(job,event,"waiting","edited image did not pass selection",decision["seq"])
                    return
                self.store.record("repair_ready",key,dict(decision=decision["seq"]),inputs=[event["seq"],decision["seq"]])
            else:
                previous = self.store.latest("segment_render",key)
                self.store.record("segment_render",key,dict(segment=job["data"]["segment"]["segment_id"]),inputs=[event["seq"]])
                result = self.services.render_segment(job,event,resume=bool(previous))
                if result is None:
                    self.finish(job,event,"waiting","video submission unresolved; automatic resubmission stopped")
                else:
                    self.finish(job,event,"done","candidate rendered",result)

        return self.store.subscribe("missing-reference/"+key,handle,kinds=self.kinds,start="beginning")

    def finish(self,job,event,status,reason,result=None):
        inputs = [event["seq"]] + ([result] if result else [])
        self.store.record("repair_outcome",job["key"],dict(status=status,reason=reason,result=result),inputs=inputs)

    def run(self, request):
        key = self.store.get(request)["key"]
        sub = self.subscription(request)
        while not self.store.latest("repair_outcome",key):
            if sub.drain()==0 and not self.store.latest("repair_outcome",key):
                raise RuntimeError("Missing continuation for repair job "+key)
        return self.store.get(self.store.latest("repair_outcome",key))

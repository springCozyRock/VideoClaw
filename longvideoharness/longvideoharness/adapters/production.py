"""Resolve host operations only when a diagnostic needs production capabilities."""
from typing import Optional, Protocol


class ProductionHost(Protocol):
    def judge(self, prompt, paths, *, json_object=False): ...
    def anticipate(self, memory, segments, artifacts, data): ...
    def allowed_reference(self, path, data): ...
    def generate_image(self, **kwargs): ...
    def media_snapshot(self, params): ...
    def submit_video(self, memory, segment_id, command, prompt, path, params): ...
    def resume_video(self, task_id, path): ...
    def usable_video(self, path): ...
    def audit(self, store): ...
    def reference_service(self, memory): ...


_host: Optional[ProductionHost] = None


def configure_host(host: Optional[ProductionHost]) -> None:
    """Configure once at application startup, before starting diagnostic workers."""
    global _host
    _host = host


def production_host() -> ProductionHost:
    if _host is not None:
        return _host
    # Existing CLI and batch callers run inside VideoClaw's backend.
    try:
        from integrations.longvideoharness import services
    except ModuleNotFoundError as exc:
        if exc.name not in {"integrations", "integrations.longvideoharness"}:
            raise
        raise RuntimeError(
            "This operation needs a production host. Run from videoclaw/backend "
            "or call longvideoharness.adapters.production.configure_host() at startup."
        ) from exc
    return services

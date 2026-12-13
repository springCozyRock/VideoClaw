"""Compatibility entry point for longvideoharness.diagnostics.repair.video_choices."""
import importlib
import sys

implementation = importlib.import_module("longvideoharness.diagnostics.repair.video_choices")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

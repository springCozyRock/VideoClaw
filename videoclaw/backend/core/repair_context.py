"""Compatibility entry point for longvideoharness.diagnostics.diagnosis.repair_context."""
import importlib
import sys

implementation = importlib.import_module("longvideoharness.diagnostics.diagnosis.repair_context")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

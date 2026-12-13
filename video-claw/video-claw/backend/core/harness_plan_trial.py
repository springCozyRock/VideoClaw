"""Compatibility entry point for longvideoharness.diagnostics.repair.trial."""
import importlib
import sys

implementation = importlib.import_module("longvideoharness.diagnostics.repair.trial")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

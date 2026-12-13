"""Compatibility entry point for longvideoharness.diagnostics.learning.experience."""
import importlib
import sys

implementation = importlib.import_module("longvideoharness.diagnostics.learning.experience")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

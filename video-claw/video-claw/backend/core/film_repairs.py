"""Compatibility entry point for longvideoharness.diagnostics.repair.film."""
import importlib
import sys

implementation = importlib.import_module("longvideoharness.diagnostics.repair.film")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

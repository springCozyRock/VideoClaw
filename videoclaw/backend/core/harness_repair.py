"""Compatibility entry point for integrations.longvideoharness.executor."""
import importlib
import sys

implementation = importlib.import_module("integrations.longvideoharness.executor")
if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation

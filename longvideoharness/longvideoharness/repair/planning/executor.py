"""Compatibility entry point for historical VideoClaw repair commands."""
__all__ = ["ProductionServices", "enqueue", "main"]


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from integrations.longvideoharness import executor
    return getattr(executor, name)


if __name__ == "__main__":
    from integrations.longvideoharness.executor import main
    main()

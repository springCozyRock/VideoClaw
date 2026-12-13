"""Replay saved artifacts without running the production host."""


def replay(folder, output, media_root):
    from .videoclaw import replay as run
    return run(folder, output, media_root)


def main():
    from .videoclaw import main as run
    return run()

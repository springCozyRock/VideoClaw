"""Atomically publish a JSON report and merge problem instances in first-seen order."""
import json
import os


def atomic(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    os.replace(tmp,path)


def merge_problems(instances, positions, incoming):
    """Keep one entry per ID in first-seen order, using its latest projection."""
    for problem in incoming:
        key = problem["problem_id"]
        if key in positions:
            instances[positions[key]] = problem
        else:
            positions[key] = len(instances)
            instances.append(problem)


save = atomic

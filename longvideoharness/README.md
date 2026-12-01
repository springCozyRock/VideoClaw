# longvideoharness 0.1.0

面向视频生成 Agent 的制作记忆。Python 3.10+，只依赖标准库。公共包只接收事件和证据。VideoClaw 适配器负责解释原生产物。

## 在 VideoClaw 中启用

将本包安装进启动 VideoClaw backend 的解释器。在启动服务或批处理的同一环境设置环境变量，例如：

```sh
export LONGVIDEOHARNESS_ROOT=/mnt/data/bts/repos/VideoClaw/experiments/longvideoharness/runs
```

每个 session 在该目录下使用自己的 events.sqlite。取消设置可关闭接入。使用新的 session 进行开关对照，避免沿用旧阶段缓存。SQLite 保存实际文本或 JSON 快照以及有序上游序号，大媒体引用已有的版本文件。保留这些文件才能回读媒体。

## 离线回放

在服务器 VideoClaw 仓库根目录执行：

```sh
video-claw/video-claw/backend/.venv/bin/python -m longvideoharness.replay \
  experiments/speech_261123_213923/msvbench/msvbench_08 \
  --media-root video-claw/video-claw/backend \
  --output experiments/longvideoharness/replay-story08
```

每个回放输出目录对应一个案例。回放把已保存的分镜标为 saved，将模拟评审输入标为 replay_context。历史案例缺失的评审前稿无法通过回放恢复。回放只读取原始文件。

## 接入其他 Agent

```python
from longvideoharness import Harness

h = Harness("runs/example")
asset = h.record("asset", "look01", {"summary": "青绿色交领宫装", "media": "/assets/look01-v1.png"},
                 entities=["jiang"])
note = h.record("note", "next-review", {"summary": "在第二镜核对服装", "task": "continuity_review",
                                        "target": [1, 2, 1]}, inputs=[asset], entities=["jiang"])
context = h.retrieve(task="continuity_review", position=[1, 2, 1], evidence=[asset], entities=["jiang"])
h.record("review_input", "request-1", {"context": context}, inputs=[x["seq"] for x in context["items"]])
h.dream()  # 消费下一批记录，返回游标、处理数和整理数
```

kind 与 key 标记逻辑对象，seq 标记不可变版本。对一次独立的调用使用单独的 key。position 是按剧情排列的整数列表。as_of 是可选的制作日志截点。story_event 用 summary 记录事件或状态变化，通过 entities 关联共同参与者。retrieve 返回引用、文字与适用位置，用预算约束返回条目。观察和生成结果保留在原始事件里。上次采用的造型可从历史事件重现。

## 接入范围

VideoClaw Segment 生产路径记录资产选版、分镜与评审、按顺序排列的引用、视频请求尝试、服务端回执、结果、选片与成片。分镜评审读取简短的记忆上下文，多参考图视频读取与实际附件版本匹配的已选描述。Wan 3.0 开启时使用 SDK 的异步提交接口，在取得 task ID 后启动单 worker 增量整理。已有观察由 VideoClaw 提供。服装冲突检查是针对中英文颜色和衣着描述的初筛，结果交给原有评审判断。当前成本为本地存储、计算和额外的输入文字。没有测量付费生成效果。

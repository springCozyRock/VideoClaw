# longvideoharness 0.1.0

面向视频生成 Agent 的制作记忆。基础记忆库使用 Python 3.10+ 标准库。媒体检查按需使用 Pillow 和 FFmpeg。模型评审、制图和渲染由宿主提供，见 [联合开发说明](../docs/development/README.md)。

## 代码导航

| 要处理的问题 | 从哪里开始 |
| --- | --- |
| 制作事件、记忆与订阅 | `longvideoharness/event_log/`（`harness.py`、`transcript_store.py`、`evidence_retrieve.py`、`event_subscription.py`、`dream_cursor.py`） |
| 镜头上下文与空间关系 | `scene_reference/adaptive_reference_policy.py`、`scene_reference/async_cue_queue.py`、`spatial_memory/segment_spatial_facts.py` |
| 切点观察与缺参考图修复 | `cut_review/cut_observation.py`、`missing_reference/missing_reference_repair.py` |
| 对接 VideoClaw 的原生产物 | `longvideoharness/adapters/` |
| 诊断流程与各阶段提示词 | `longvideoharness/diagnostics/`，入口在 `diagnostics/pipeline.py`，各命令在 `diagnostics/commands/` |
| 离线回放 | `offline_replay/videoclaw_session_replay.py`、`offline_replay/spatial_opening_replay.py` |

表中路径相对于源码包 `longvideoharness/`。根目录同名模块（`harness.py`、`transcripts.py`、`memory.py`、`adaptive.py`、`learning.py`、`repair.py`、`replay.py` 等）只再导出这些实现，供现有导入路径使用。安装生成的 `build/` 和 `*.egg-info/` 属于构建产物。

测试按职责放在 `tests/core/`（契约、修复、订阅与适配）、`tests/context/`（上下文和参考范围）、`tests/diagnostics/`（诊断与验证）。在本 README 所在目录运行 `python -m unittest discover -s tests`。

## 在 VideoClaw 中启用

将本包安装进启动 VideoClaw backend 的解释器。在仓库根目录设置环境变量，再从同一终端进入后端启动服务或批处理。

```sh
export LONGVIDEOHARNESS_ROOT="$PWD/workspace/experiments/longvideoharness/runs"
```

每个 session 在该目录下使用自己的 events.sqlite。取消设置可关闭接入。使用新的 session 进行开关对照，避免沿用旧阶段缓存。SQLite 保存实际文本或 JSON 快照以及有序上游序号，大媒体引用已有的版本文件。保留这些文件才能回读媒体。

## 离线回放

在服务器 VideoClaw 仓库根目录执行：

```sh
videoclaw/backend/.venv/bin/python -m longvideoharness.replay \
  experiments/speech_261123_213923/msvbench/msvbench_08 \
  --media-root videoclaw/backend \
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

## Adaptive 场景参考实验

在 Adaptive 批处理进程里同时设置 `LONGVIDEOHARNESS_ROOT` 和 `LONGVIDEOHARNESS_POLICY=adaptive`。也可以在同一制作请求中设置 `harness_policy="adaptive"`。逐段路由选择 MultiRef2V 时，分镜保存后由当前 LLM 从同场景原文中标出一条有逐字出处的持久材质约束。生成前，适配器提交该 look 的全部合规候选版本；Harness 按素材版本和约束调用配置的 VLM，记录判定、证据及有序附件。缺少匹配版本的段返回 `missing_references`，补充版本后可重试。第一次检查会产生模型调用。每个 session 独立存储，图片摘要、Note 版本、评审模型共同限定检查缓存。

`VideoClaw.at_time(episode, seconds)` 按拼接清单和实际素材时长找回镜头、片内时间和提交请求。`longvideoharness.learning` 提供切点观察、上游归因和单变量配对验证接口。观察需要切点两侧的帧，归因检查提交附件与判读间的版本关联。验证要求两侧各有控制、处理两个实际片段，逐段核对 prompt、种子、时长及其余附件。调用 `Harness.dream()` 消费验证事件，将带适用范围和证据的经验写回 Notes。可复用的输入图事实与有待验证的成片效果分别记录。

可在 backend 目录按成片时间检查最近的切点。下例会保存切点两侧 6 帧、逐侧判读及实际请求序号。可选参数 `--decision` 接受检查过候选参考图的 injected_context 事件序号，用于追溯实际提交的冲突附件。

```sh
.venv/bin/python -m core.review_harness_cut /path/to/session --episode 1 --seconds 122 --scene sc_01_01 --look set_1_00
```

## 插件订阅会话事件

`subscribe` 注册同步回调。一个订阅对应一个会话内的持久名称，可在独立插件进程中运行。订阅直接消费已提交的 Transcripts 记录，包括 Dreaming 写回的 Note。

```python
from longvideoharness import Harness

def on_clip(event):
    print(event["seq"], event["key"], event["data"], event["inputs"])

h = Harness("runs/example")
clips = h.subscribe("clip-observer", on_clip, kinds=["video_result"])
clips.run()
```

首次注册默认从注册时的最新位置开始。传入 `start="beginning"` 可回放历史，重新打开同名订阅会沿用已保存的位置。省略 kinds 可消费所有类型，改变过滤条件时使用新名称。`drain(limit=64)` 处理一批后返回成功交付数量；`run(stop=threading_event)` 可持续监听并由调用方停止。

回调逐条按 seq 执行，正常返回后确认。异常会传回调用方，重启后从失败事件继续。如果外部动作已完成而进程在确认前退出，该事件可能再次交付。涉及外部副作用时用会话、订阅名和 seq 去重。同名消费者串行交付，不同订阅各自保存进度。

## Adaptive 缺图补充和单段续跑

启用 Adaptive Harness 后，Wan 3.0 多参考图模式在一个片段仅缺一项有原文约束的参考、且有可编辑底图时，会自动建立 `repair_requested`。Harness 通过 VideoClaw 的制图服务发起一次图片编辑，订阅收到 `repair_candidate` 后将新版交给原选材流程重新判读。通过后只渲染对应的 segment，保留之前已经选用的视频。原本没有成片的 segment 会选用新结果。复选未通过时返回 waiting、repair_request 和具体原因。

重新进入同一阶段会按原始输入复用任务。也可从 backend 目录用生产入口恢复单个已登记任务：

```sh
.venv/bin/python -m core.harness_repair /path/to/session 17
```

最后一个参数是 repair_requested 事件的 seq。续跑读取快照中的模型、分镜和候选版本。视频端先记提交意图，获得 Wan task ID 后单独落盘，重启时用这个 ID 等待和下载。图片端使用同步接口；若进程在提交后、图片落盘前退出，该任务保留为待核实，避免重复扣费。

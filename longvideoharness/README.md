# LongVideoHarness

LongVideoHarness 接入外部视频制作系统。它在生成前选择约束和素材，产物生成后按版本检查、归因和验证修复，后台将可靠的对照结果记为经验。VideoClaw 是一个具体宿主。

[架构和事件流](docs/architecture.md) · [接口与离线示例](docs/integration.md) · [记忆与检索](docs/memory.md) · [质检与修复](docs/repair.md) · [联合开发](../docs/development/README.md)

## 从哪开始读

以下路径相对于源码包 `longvideoharness/`。每个会话使用独立的 SQLite 事件库。核心库支持 Python 3.10+，媒体检查按需使用 FFmpeg 和 Pillow。实际模型调用、任务续跑与凭据由宿主负责。

| 要解决的问题 | 源码入口 |
| --- | --- |
| 宿主如何调用、订阅或添加检查 | [harness.py](longvideoharness/harness.py)、[hooks.py](longvideoharness/hooks.py)、[adapters/](longvideoharness/adapters/) |
| L1 本次请求注入什么 | [memory/l1_context/](longvideoharness/memory/l1_context/) 下的 shot_video、compiler、video_references 和 reference_checks |
| L2 哪些策略有过成功或失败的记录 | [memory/l2_notes/](longvideoharness/memory/l2_notes/) 下的 notes、experience |
| L3 谁在这一镜出场，角色状态如何变化 | [memory/l3_representations/](longvideoharness/memory/l3_representations/) 下的 world_state、visual_memory、story_events、spatial |
| L4 数据从哪里来，替换哪个版本会影响哪些产物 | [memory/l4_transcripts/](longvideoharness/memory/l4_transcripts/) 下的 store、lineage、subscriptions |
| 从单集缺陷走完一次修复 | [repair/episode_loop.py](longvideoharness/repair/episode_loop.py) 串联 detection、attribution、planning、verification |
| 复盘结果如何修订经验 | [dreaming/](longvideoharness/dreaming/) 下的 worker、consolidation |
| 如何回放旧素材、运行诊断命令 | [replay/](longvideoharness/replay/)、[diagnostics/commands/](longvideoharness/diagnostics/commands/) |

测试对应 `tests/memory/`、`tests/repair/`、`tests/dreaming/`、`tests/integration/`。单独运行可用 `python -m unittest discover -s tests`。从仓库根目录运行 `bash scripts/test.sh` 同时验证隔离的 VideoClaw 后端。

## 阅读一条真实调用链

1. 在 `adapters/videoclaw.py` 看分镜如何落盘，沿 `adapters/shot_video.py` → `memory/l1_context/shot_video.py` 查看状态查询、逐镜造型和段级素材绑定。
2. 在 `repair/detection/stage_gate.py` 看已选素材与实际提交之间的检查。已确认冲突会阻止本次提交。
3. 在 `repair/planning/video_candidates/` 看按需修复、预算预留与候选生成，在 `repair/verification/outcome.py` 看版本比较记录。
4. 在 `dreaming/consolidation.py` 看游标如何推进，再到 `memory/l2_notes/notes.py` 看支持案例、反例与失效处理。

兼容旧的 `longvideoharness.diagnostics.*` 和旧事件库。新代码使用上表中的归属路径。历史导入集中在 `_compat.py` 与诊断命令入口维护。

## 在 VideoClaw 中启用

将本包安装进启动 VideoClaw backend 的解释器。在仓库根目录设置环境变量，再从同一终端进入后端启动服务或批处理。

```sh
export LONGVIDEOHARNESS_ROOT="$PWD/workspace/experiments/longvideoharness/runs"
```

在已启用 Harness 的新会话中，`LONGVIDEOHARNESS_MEMORY=shadow` 仅记录 Shot Video 提案，`LONGVIDEOHARNESS_MEMORY=on` 让普通和 Adaptive 两条视频路径使用提案。未设置时沿用原视频路径。参见[查询、输入字段和限制](docs/memory.md)及[离线对照](../research/harness_replay/README.md)。

每个 session 在该目录下使用自己的 events.sqlite。取消设置可关闭接入。使用新的 session 进行开关对照，避免沿用旧阶段缓存。SQLite 保存实际文本或 JSON 快照以及有序上游序号，大媒体引用已有的版本文件。保留这些文件才能回读媒体。

## 离线回放

跨案例回归见 [P0 历史案例与受控测试](../research/harness_replay/README.md)。可分别检查上下文注入、版本归因、复验和经验撤回，无需生成新素材。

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

# LongVideoHarness 制作诊断

在 VideoClaw 仓库根目录运行。现有会话需要包含最终选片、实际请求和成片清单。首次从历史快照回放时用新的 session 目录。检查缓存和观察记录落在该目录的 events.sqlite，逐窗口结果输出为 diagnosis.json。

```sh
scripts/longvideoharness-diagnose "$session" --replay "$case_folder" --plan
scripts/longvideoharness-diagnose "$session"
scripts/longvideoharness-diagnose "$session" --trace "$finding_seq"
scripts/longvideoharness-diagnose "$session" --audit "$hypothesis_seq"
scripts/longvideoharness-diagnose "$session" --validation-spec "$paired_trial_json"
```

使用 `--watch` 订阅原生会话的成片事件。使用 `--groups MV1` 单独执行一个任务组。正式扫描调用 qwen3.8-flash。计划模式只回放、抽帧并计算适用的检查组。独立检查缺陷用 finding_ids，查询相应事件可以获得原始帧路径、时间、片段和上游序号。

其他 Agent 可提供 JSON 文件，通过 `--manifest` 指定。每个 episode 至少提供 episode 和 media。可选的 segments 按原成片时间顺序分割，必须覆盖完整时长。用实际提交的附件顺序填 attachments，完成态画面的抽帧由扫描器生成。例子如下。

```json
{"episodes":[{"episode":1,"media":"episode.mp4","segments":[{"id":"segment-a","start":0,"end":10,"source":"原文","storyboard":"设计描述","submitted_prompt":"实际提示词","entities":["actor-a"],"scene":"room-a","attachments":[{"role":"reference_image","media":"look.png","brief":"角色造型"}]}]}]}
```

关键帧附件角色为 first_frame、last_frame、keyframe 或 grid。文件名相对于 manifest。没有中间产物时可以只传成片，缺少的上游证据会限制归因。真实画面以 1 fps 采样，统一编号联系表用于跨镜对照。

对照复判需要已生成的两个版本，以 trial_clip 事件提供真实媒体、提示词和模型参数。配对必须有相同 seed，并由相同片段的证据追溯。一次只替换 prompt 或一个 reference_image_paths 槽位。validation spec 含 hypothesis、trial_session、pairs（每段的控制与处理事件号）、variable、criterion（各项可观察条件）。historical_alternative 可指明同一历史 trial_session 已登记的竞争假设，存储时明确区分自动归因和历史假设。当前入口复用已有对照，待执行的生成实验在归因中记录为建议，不会自动发起付费视频任务。

### 从候选观察追踪到实际干预

完成扫描后可以生成选定成片版本的问题台账。两个阶段在同一会话时只需给出该会话。历史回放可以指向独立的生产会话。

```sh
scripts/longvideoharness-diagnose "$diagnosis" --issues --production-session "$production" --output "$report"
scripts/longvideoharness-diagnose "$diagnosis" --issues --show-issue "$issue_id"
```

首次归并会调用 Qwen 阅读已有观察文本。相同证据及协议的结果可以复用。加上 `--verify-submissions` 可以对已有、已受理且完成的干预视频补做 1 fps 复核。原发现同时引用相邻两段时，另行比较修复段与原相邻段。该命令不提交视频生成任务。

每条问题保存独立 ID、成员观察、原始证据编号、代表帧及时间、上游假设、具体修改字段或附件槽位、实际请求和分阶段 timeline。复合观察可以作为相关记录保留。输出复核与单变量对照验证单独记录。不同数据库的事件由数据库路径和序号共同定位。新发现并入旧问题时可用已有 ID 查询当前归属。部分证据只能支持现象发现，台账保留 open 状态。

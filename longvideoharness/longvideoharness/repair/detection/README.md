# LongVideoHarness 制作诊断

## 先选产物，再选输入上下文

目录对应被检查的产物。同一目录内的每份提示词只负责一类输入上下文。[检测目录表](protocol/catalog.py) 是模板路径和组名的统一入口。[调度器](scheduler.py) 选择检查并组织证据，[扫描器](scanner.py) 负责评审、校验和记录。

| 产物目录 | 组名与输入 | 检测重点 |
| --- | --- | --- |
| [script](script/) | T1 剧本自身，T2 剧本与独立原文 | 剧情进展、状态和因果，改编遗漏与矛盾 |
| [storyboard](storyboard/) | S1 分镜与剧本，S2 分镜与同场镜头及素材设定 | 叙事还原、制作约束、意图内状态变化 |
| [intermediate_artefacts](intermediate_artefacts/) | A1 设计图与规格，A2 单个绑定槽位与来源，A3 整份请求与有序附件、分镜 | 选版正确性、素材用途、组合冲突 |
| [keyframe](keyframe/) | I1 单图，I2 加制图提示词，I3 加参考图 | 画面质量、要求遵循、身份和物体继承 |
| [multiple_keyframes](multiple_keyframes/) | MI1 多段关键帧与分镜 | 同一集内的跨段视觉连续性 |
| [shot_video](shot_video/) | V1 仅视频，V2 加实际请求和素材，V3 加原文、分镜与可用音频 | 运动与物理、动作执行、对白表演 |
| [episode_video](episode_video/) | MV1 多镜头画面，MV2 切点窗口、对白与分镜 | 复现实体和切点连续性 |

共 7 类产物和 16 组提示词。默认成片评测沿用原来的 10 组、51 个维度和 216 个标签。T1、T2、S2、A1、A2、A3 使用项目自己的 check_id 和 check_tags，不参与原评测维度计数。历史组名 SBound、REF_ASSET、REF_USE、REF 依次映射至 S2、A1、A2、A3。原事件库不迁移，新扫描事件保留旧 group 字段并增加 prompt_id、artefact 和 input_context。重复指定新旧名称只执行一次。

从仓库根目录查看目录表和执行计划。以下命令不调用评审模型。正式扫描去掉 `--plan`，需要配置模型服务并可能产生费用。

```sh
export PYTHONPATH="$PWD/longvideoharness"
python -m longvideoharness.diagnostics.pipeline --list-prompts
python -m longvideoharness.diagnostics.pipeline "$session" --manifest "$inputs" --artefacts script --plan
python -m longvideoharness.diagnostics.pipeline "$session" --manifest "$inputs" --artefacts intermediate_artefacts --groups A3 --plan
```

`--artefacts` 选择一种或多种产物，`--groups` 可在其中进一步限定检查项。选到不属于该产物的组会报错。单选剧本时使用原生会话中的 script 快照或下方的外部清单，无需视频。T1 只读取剧本。T2 只使用同集显式提供的 source_text 作为独立原文，缺失时记为 uncertain 并跳过评审。只选择上游产物的外部清单可以省略成片和段起止时间。图片路径相对清单解析。

```json
{"episodes":[{"episode":1,"source_text":"小兔只能睡在一张叶床上。","script":"小兔在叶床上睡着了。","segments":[{"id":"s1","source":"小兔在叶床上睡着了。","storyboard":"小兔躺在卧室唯一的床上。","submitted_prompt":"卧室里只有一张叶床。","attachments":[{"role":"reference_image","media":"room.png"},{"role":"reference_image","media":"bed.png"}]}]}]}
```

`--artefacts script --watch` 可按原生剧本事件版本检查。其他原生会话的诊断入口沿用成片事件。A3 可以在提交前对准备好的请求清单运行。此处没有给生产链路默认增加付费检查，也没有把离线结果直接作为重抽许可。

## 成片扫描

完整成片扫描需要最终选片、实际请求和成片清单。首次从历史快照回放时用新的 session 目录。检查缓存和观察记录落在该目录的 events.sqlite，逐窗口结果输出为 diagnosis.json。

```sh
scripts/longvideoharness-diagnose "$session" --replay "$case_folder" --plan
scripts/longvideoharness-diagnose "$session"
scripts/longvideoharness-diagnose "$session" --trace "$finding_seq"
scripts/longvideoharness-diagnose "$session" --audit "$hypothesis_seq"
scripts/longvideoharness-diagnose "$session" --validation-spec "$paired_trial_json"
```

使用 `--watch` 订阅原生会话的成片事件。使用 `--groups MV1` 单独执行一个任务组。正式扫描调用 `qwen3.8-omni-flash`。计划模式只回放、抽帧并计算适用的检查组。独立检查缺陷用 finding_ids，查询相应事件可以获得原始帧路径、时间、片段和上游序号。

扫描结果在 `diagnosis*.json` 或批量运行的 `discovery.json` 顶层输出 `problem_instances`。只有 detected 产生实例。每条含稳定的 problem_id、受检产物类型及版本、实体、预期、实况、描述、初评严重度、定位及逐条证据。原始 finding_ids 继续连接复核和修复。版本基于会话及产物事件，证据中的 event_seq 可在该会话回查。镜头单元用 shot_id，生成段用 segment_id；位置只填写有依据的字段。时间以秒、bbox 以归一化的左上右下坐标表示。分镜文本引用绑定文字或具体单元。项目自定义检查写入 check_id / check_tags。正式维度的 dimension_id / attribution_tags 使用项目从附录 A.2 选取的封闭词表。S2 和 A1–A3 使用 binding conflict，T1 和 T2 使用独立的剧本检查标签。证据充分且未命中已定义标签时返回 not_detected；证据不足时返回 uncertain。两种情况均不产生问题实例。旧协议记录按原样读取；新扫描生成结构化实例。缺音轨或整段数字静音且分镜明确要求台词时，程序保留原文并给出 moderate 初评，后续复核独立判断影响。

诊断最高到单集视频（MV），多个 episode 分别生成任务。分镜、单张关键帧、单集关键帧组、单镜头视频、单集视频共启用 51 项诊断。V3 同时检查台词和表演，MV2 同时检查切点两侧的动作、因果、对白和表演衔接。这两项使用封闭的标签子集。跨段切点指生成段边界，段内切镜由段内窗口覆盖。全静音或缺少音轨的窗口在本地记录原因。动态视觉维度读取连续的无声视频。跨段取最终成片切点各侧最多 4 秒，V1、V2、V3 各评一次完整生成段，原生会话读取选中的生成视频，外部清单读取成片中标定的完整段。MV1 的长段比较按最多 16 秒的窗口提供素材，引用可回到全片秒数。

Adaptive 模式在资产选版、镜头图生成和视频请求受理时异步登记参考图检查。A1 对照选中版本和制作说明，A2 复核特定版本实际使用的来源和用途。离线扫描可回放选版与实际提交的附件。记录缺失时保留证据不足。外部 manifest 可在每集的 `selected_assets` 中列出 `id`、`media`、`brief`，在实际附件的 `source_asset_ids` 中引用制作该版附件的源图。

其他 Agent 可提供 JSON 文件，通过 `--manifest` 指定。完整成片扫描时每集至少提供 episode 和 media。可选的 segments 按原成片时间顺序分割，必须覆盖完整时长。用实际提交的附件顺序填 attachments，完成态画面的抽帧由扫描器生成。例子如下。

```json
{"episodes":[{"episode":1,"media":"episode.mp4","segments":[{"id":"segment-a","start":0,"end":10,"source":"原文","storyboard":"设计描述","submitted_prompt":"实际提示词","entities":["actor-a"],"scene":"room-a","attachments":[{"role":"reference_image","media":"look.png","brief":"角色造型"}]}]}]}
```

关键帧附件角色为 first_frame、last_frame、keyframe 或 grid。文件名相对于 manifest。没有中间产物时可以只传成片，缺少的上游证据会限制归因。MV1 读取按时间排序的镜头视频和分镜描述。I2 读取所选图像版本的生成记录；外部 manifest 可在对应 attachment 中提供 image_prompt 和 source_asset_ids。默认成片扫描使用原有十组模板。素材检查可按组指定。

对照复判需要已生成的两个版本，以 trial_clip 事件提供真实媒体、提示词和模型参数。配对必须有相同 seed，并由相同片段的证据追溯。固定同一有效 seed 后，可验证单个改动或事先登记的联合改动。联合对照须声明实际变化的全部字段或附件槽位；结果只支持整组干预。validation spec 含 hypothesis、trial_session、pairs（每段的控制与处理事件号）、variable、criterion（各项可观察条件）。historical_alternative 可指明同一历史 trial_session 已登记的竞争假设，存储时明确区分自动归因和历史假设。当前入口复用已有对照，待执行的生成实验在归因中记录为建议，不会自动发起付费视频任务。

### 从候选观察追踪到实际干预

完成扫描后可以生成选定成片版本的问题台账。两个阶段在同一会话时只需给出该会话。历史回放可以指向独立的生产会话。

```sh
scripts/longvideoharness-diagnose "$diagnosis" --issues --production-session "$production" --output "$report"
scripts/longvideoharness-diagnose "$diagnosis" --issues --show-issue "$issue_id"
```

首次归并会调用 Qwen 阅读已有观察文本。相同证据及协议的结果可以复用。加上 `--verify-submissions` 可以对已有、已受理且完成的干预视频补做 1 fps 复核。原发现同时引用相邻两段时，另行比较修复段与原相邻段。该命令不提交视频生成任务。

每条问题保存独立 ID、成员观察、原始证据编号、代表帧及时间、上游假设、具体修改字段或附件槽位、实际请求和分阶段 timeline。复合观察可以作为相关记录保留。交付验收和受控的假设验证分别记录。不同数据库的事件由数据库路径和序号共同定位。新发现并入旧问题时可用已有 ID 查询当前归属。部分证据只能支持现象发现，台账保留 open 状态。

### 复核、归因和处理策略

`--investigate` 会在扫描后独立复核每条发现，再对已确认的现象追溯具体版本。`--trace <finding_seq>` 可按条执行相同流程。`--audit-clean N` 随机抽取最多 N 个已有清洁维度的窗口重新盲扫，优先覆盖一部分跨镜和语音检查；报告保留原结果与第二次候选发现。只在指定该选项时额外调用 Judge。

```sh
scripts/longvideoharness-diagnose "$session" --investigate --audit-clean 3
```

`review.verdict` 区分 confirmed、false_positive 和 insufficient，`impact` 记录观看影响。发现和反证保存在不同事件中。确认问题后，`strategy` 给出可修改的版本和字段、每项必要改动及其证据、依赖重建的产物、保持条件、验收表现与反证条件，或给出应补的证据。离线建议不会提交生成任务。线上 Adaptive 的成片候选在既有 Best-of-3 后台按已确认的问题执行。原条件重试最多占用一次 B，固定 seed、低影响、已封版或缺少复核依据时跳过。新版本只有获得同一标准的比较结果才参与装配；未知根因重复出现时仍需新的可执行修复策略才能动用 C。

独立全集原文由原生 script 快照读取，外部适配器可在每集提供字符串 `script`。S-A1 按原文跨度核对本集分镜，覆盖未匹配到分镜的事件。分镜时段是按设计时长估算；媒体画面突变是候选切点，交给 Judge 判别闪光、动作和真实转场。人物与环境参考图仍为中间产物。


### 分镜检查与局部修复回放

原生流程在分镜审核完成后排队运行 S2。它使用当前镜头、同场相邻分镜、原始叙事及绑定的造型说明和参考图。它在视频请求前取得输入，后台结果可能晚于提交。历史会话可用 `--groups SBound` 复现这次检查。A2 单独核对实际使用的附件版本及其用途。

可执行修复允许同一根因需要的多处主动编辑。计划记录目标版本、必要性、引用证据和受影响段。编译分镜得到的请求属于派生产物。如果视频依赖需要重新制作的原生关键帧，执行器会保留原版并报告依赖。受理的候选在独立目录保存。离线在后端目录设置项目 PYTHONPATH 后运行 `python -m core.harness_plan_trial SESSION TRACE --round B`，需要时同一基线可再尝试一次 C。试验会调用付费生成服务。只在图像修改通过视觉验收后提交对应视频。比较原版与候选时打乱呈现次序，涉及切点时同时带入原发现引用的相邻段。记录选片依据、媒体哈希与具体证据帧。随机种子未匹配的成片改善只计为交付证据。

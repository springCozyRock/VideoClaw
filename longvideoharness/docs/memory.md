# 记忆检索和离线复盘

[返回架构](architecture.md)

## L4 · 版本与原始记录

每个会话一个 `events.sqlite`。`kind + key` 表示逻辑对象，`seq` 表示会话内具体版本。写入时检查 `inputs` 是否存在，历史边仅指向更早版本。大媒体通过版本文件引用，路径被移动或字节被覆盖后可能无法还原。保存数据时一起保存原始媒体。

## L3 · 一份数据，两种查询

按角色查询 `entity_timeline`，只传一个实体。按同一事件中的共同参与者查询 `story_events`，传入的实体都需要在该事件中出现。两种查询都接受剧情位置 `position` 与日志截点 `as_of`。前者限制剧情走到哪一步，后者限制当时已有的制作版本。

同一段中，小兔子先举手，大兔子再回应。两张参考图都可用，第一镜却只写入小兔子出场。分镜中的 `visible_cast` 与动作中的 `actor_look_id` 各有依据。缺少镜头级出场记录时不根据整段素材猜出场角色。旧记录仍能通过 L4 查回。

计划、已观察和不确定事实分别为 `planned`、`observed`、`unknown`。空间观察保留帧证据与角色关系，重选视频后旧观察从当前视图失效。查询上一段出口时可使用 `segment_opening`，跨场和中间缺段不能直接确认开场状态。

### Shot Video 的状态与事件

`world_state/` 在同一批 L4 版本上提供两个查询。位置 `[集, 段, 镜头]` 从 1 开始，指向该镜开场，只读更早的事实。`as_of` 限制可见日志序号。同一会话内按稳定实体 ID 关联。默认限于本集，跨集需让证据和查询声明同一 `continuity_id`。回忆或平行剧情使用独立标识。分镜保存的 `time_jump`、`continuity_break` 截断之前的状态继承。

以下示例使用临时库，模拟一段已选视频在 3.2 秒处可见的交接。实际使用时传入宿主写入的选片序号。

```python
from tempfile import TemporaryDirectory
from longvideoharness import Harness

with TemporaryDirectory() as root:
    h = Harness(root)
    selected = h.record("clip_selection", "s1", {"media": "selected.mp4"})
    evidence = h.record_event(
        source=selected, seconds=3.2, segment="s1", scene="hall", position=[1, 1, 2],
        event_id="gift", action="transfer", phase="completed",
        roles={"giver": "a", "receiver": "b", "object": "jade"})
    query = dict(position=[1, 2, 1], as_of=evidence)
    events = h.events(**query, action="transfer", roles={"receiver": "b"})
    holder = h.state_at(**query, entity="jade", fields=["holder"])
    assert events[0]["roles"]["object"] == "jade"
    assert holder["fields"]["holder"]["value"] == "b"
```

`transfer` 按收、付、物三个角色记录，只有已观察到的 `completed` 才确认归属。递出或遮挡导致的未知会停止旧持有状态传播。编译器可以从开场人物回查一次接收事件，再核实物品最新持有人。同框无法证明交接。普通变化使用 `changes=[{"entity":"a","field":"look_id","value":"formal"}]`。角色必须出现在事件的 `roles` 中。`shots[].world_events` 使用相同的动作、阶段、角色与变化字段，表示计划，不能自行升级为观察。已选视频换版后旧证据只在历史截点可见。

`state_at` 按属性返回 `fields`、`plans` 与 `gaps`。站位和交互只从同场相邻片段继承。开场冲突、未完成的变化和画面左右坐标不会作为确定约束注入。启用 Adaptive 且设置 `LONGVIDEOHARNESS_SPATIAL=1` 时复用已有观察任务，仅在相邻同场有共同参与者时最多等待两秒。超时记录 `observation_pending`。普通模式可消费已存观察，不会为此自动启动视觉模型。

### 场景视图与景别

`visual_memory/` 接受两种来源。已选场景图可附加 `scene_view` 元数据。历史帧需用 `h.register_view` 绑定已选片序号、剧情位置、帧时间与文件。结构化空间观察也可报告清晰空场镜头。换片、换设计、文件摘要改变或视角不符时排除。

```json
{"scene_id":"hall","viewpoint":"toward_window","shot_scale":"wide",
 "landmarks":["lamp"],"verified":true,"crop":[0.25,0,0.75,1]}
```

目标镜头用 `viewpoint`、`shot_scale` 和可选的 `landmarks`，标签需与来源一致。优先选匹配景别，有人物的历史帧须声明对应 `looks`。近景只裁剪已标注的归一化矩形，最短边至少 256 像素，需要 Pillow。反打缺图记作 `missing_view`。没有明确机位和景别时不追加图片，也不自动花费预算补图。

## L1 · 本次请求

`before_step` 先固定日志截点，再根据任务、剧情位置、引用版本、字符预算和媒体槽位生成 `context_compiled`。阅读返回的 `items` 和 `gaps`。实际提交仍以 `video_attempt` 或回放的 `submitted_request` 为准。VideoClaw 分镜评审使用这套查询。视频生成还要求附件顺序与具体文件对应。Adaptive 的多参考选材保留专门的版本校验。

### 视频提交与回放

在已设置 `LONGVIDEOHARNESS_ROOT` 的新会话中使用 `LONGVIDEOHARNESS_MEMORY`。默认保留原路径。`shadow` 基于会话已有证据写入 `shot_context`，不替换实际请求。缺少原始设计记录的旧会话应优先做离线回放。`on` 对普通和 Adaptive 视频请求生效。开关本身不启用空间观察或任何新模型。宿主原有的内容审核、Adaptive 评审和生成仍按宿主配置执行。

1. `adapters/shot_video.prepare` 调用 `before_step(task="shot_video", ...)`。按开场状态和镜头中的明确造型、动作主体、计划变化确定适用范围。旧文本只辅助匹配唯一造型名称、明确变身与复原提示，可能误判。优先填写 `visible_cast[].entity_id` 和 `look_id`。造型时间范围无法证明每一镜人物都在画面里。
2. `memory/l1_context/shot_video.py` 保留原附件顺序。多图模式先补角色再补视图，其他模式保留原帧输入。新增约束默认上限 1500 字符，原始提示词和已有 Adaptive 文本独立保留。被拒的补充图、槽位不足和缺图进入 `gaps`，能描述造型时写入 `text_only`。本功能不替换原来已选的素材。
3. `shot_memory_pin` 锁定请求的编译结果。迟到的观察不能改变同一次重试。明确重抽、上游重选或分镜变更后重新解析。实际入模文本与文件应从 `video_context` 和 `video_attempt` 核对。主动切换实验开关请使用新会话，实际请求变化会改变缓存签名。
4. [离线回放](../../research/harness_replay/README.md) 并列输出旧编译器和新提案。已有素材编号、文字覆盖与实际画质要分别评估。

## L2 · 可撤回的经验

本剧约束通过带有范围和上游版本的 `note` 参与上下文。跨会话的 `repair_note` 仅用于选修复方法，按阶段、模式、模型和缺陷维度匹配。原始案例与当前证据独立。没有可靠范围的单集记录只供本次复盘。

后台从 `best3_video_rank`、`repair_loop_report` 和已有 `validation` 增量整理。候选重评可修订或撤回旧建议。成功比较属于单次支持证据，多变量修改只支持整个组合。会话根目录是共享经验的边界，不同团队或需要隔离的项目应分开配置。历史原始比较记录仍可查询。

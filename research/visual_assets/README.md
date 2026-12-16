# 全局视觉资产的独立评估

从 VideoClaw 的 character_design 产物读取角色、场景、道具和场次绑定。资产可以是中间产物，也可以成为单独的研究对象。[DramaChain Bench 第 3 节](https://arxiv.org/html/2609.00646v2#S3)将角色和环境等参考设定作为制作过程的一部分。这里的指标属于项目自定义诊断，不计入其官方分数。

在仓库根目录执行。默认仅用 Python 标准库读冻结快照、核对文件并统计覆盖。第二条命令会对每个有图的案例发起一次付费视觉评估，使用后端已配置的 VLM 客户端。不要复用其他协议的输出目录。

```bash
videoclaw/backend/.venv/bin/python -B -m research.visual_assets --art /path/to/design.json --out /tmp/bank-inventory
videoclaw/backend/.venv/bin/python -B -m research.visual_assets --manifest /path/to/baseline.json --out /tmp/bank-assessment --judge-model qwen3.8-flash
```

- manifest 使用冻结清单格式。root 指向快照目录。inputs 数组中每项含唯一 key 和 art，art 含相对路径 path 与 sha256。可重复使用 --case 指定清单子集。单文件名限 ASCII 字母、数字、下划线、连字符。
- --media-root 默认为 videoclaw/backend。单文件接受原始阶段输出或 payload 包装。入选图须有 records[selected].sha256，参考源须有 path 和 sha256。清单、图片或已绑定参考图摘要不符会停止。无完整 asset_plan 时只统计现有行，场次分母为零，不推断漏项。
- 每案写入一个 JSON。相同请求跳过已有文件，源数据、模型或评审文本变化后需要新路径。评估不调用生成、修复、选图或记忆接口。评审仅看编号后的入选图、独立编号的原始参考图、设计描述、画风、共同出场和明确的依赖。隐藏了旧裁决、失败提示、文件名、候选和历史得分。
- 原始描述仍保存在 bank。独立评估按规划阶段的 drawing_briefs 及道具归属检查入选图。缺图的 reserve 关系保留名称，图片编号为空。未读取制作审核或修复建议。比较两次评估时请使用同一版评审规则。
- counts 的 selected / requested 统计已选外观版本。covered / scenes 按清单中每场需要的版本是否全齐计算。sole_missing_by_look 统计某项作为唯一缺图的场次数，便于按覆盖损失定位问题。该指标不了解未写入清单的角色或场地。bank.dependency_flags 记录父项、链接和来源摘要问题，不能判断画面真的一致。
- assessment.result 逐项区分 finish、layout、fit，并给出 style 和 relations 两项跨图判断。按 number 回连 bank.assets。unclear 为证据不足。缺少有效比较的维度会标入 invalid_axes 并降为 unclear。错号、重号或漏图等返回 invalid，保留原响应，计入协议异常。图像缩小、同族模型偏差和源描述本身有误都可能造成误判。不要把强单图、不可判断和整案通过合成一个分数。

制作时另走 core.production_media 和 integrations.longvideoharness.images。在预算内局部修复，asset_checks 区分完整和部分集合。评测器不读取这些结论，也不会把评分写回去。

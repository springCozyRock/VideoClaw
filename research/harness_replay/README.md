# LongVideoHarness 离线回归

这组开发案例回答三个问题。当前编译器给每个镜头带了什么，错误能否在提交前被拦截，修复结果能否改变下一次的建议。见 [首轮回放结果](RESULTS.md)。

## 运行

从 VideoClaw 仓库根目录执行，Python 3.10 及以上即可。使用服务器现有的 `experiments/` 挂载。运行不需要模型、密钥、媒体解码、外部网络或生产会话。

```sh
PYTHONPATH=longvideoharness python3 -BS -m research.harness_replay > /tmp/harness-p0.json
PYTHONPATH=longvideoharness python3 -BS -m research.harness_replay --strict-targets > /tmp/harness-targets.json
```

可用 `--experiments` 指向冻结的实验目录，`--media-root` 指定用于解析历史路径的后端根目录。报告通过标准输出返回，摘要发到标准错误。把报告放在历史数据目录之外。每次回放新建临时数据库，结束后自动释放。

| 退出码 | 含义 |
|---|---|
| 0 | 回归断言通过。仍需检查 `summary.unmet_targets` |
| 1 | 断言失败，或严格模式下仍有未达成的目标 |
| 2 | 案例不完整、内容变更、引用错误或读取失败。其他案例仍可独立运行 |

普通 CI 运行 `bash scripts/test.sh`，只用合成的小样本检验工具。没有服务器实验数据时，也可以单独执行以下命令。

```sh
PYTHONPATH=longvideoharness python3 -BS -m unittest discover -s research/harness_replay/tests
```

## 判读

- `saved` 基于保存的产物重新计算。原始提交的图片顺序可以核对，原始 L1 草稿不完整时只评估当前编译器。分镜中断的样本只核验历史错误，未重跑导演规划。
- `controlled` 在副本里构造对照。演员绑定、服装变化、漏图、换序、漏文本、被拒帧、复验退化和经验撤回分别有独立断言。它们衡量当前代码的处理行为。
- `targets` 记录需要继续改进的镜头造型与角色说明覆盖。目标按原文和已选素材独立标注，不送入 Harness。每个案例保留期望值、实测值和是否命中。
- `harness-replay-v2` 先用存档分镜及原始素材调用 `adapters.shot_video.prepare`，再读取逐镜标签。原始请求的顺序检查独立保留。新提案不写入生产库。模型未知时按 10 张图计算槽位。
- `coverage.legacy_shot_looks` 与 `legacy_missing_role_text` 保留 P0 对照。`proposed_look_scopes` 记录新提案中的适用镜头和槽位。它表示造型适用范围，不能证明角色出场。`shot_look_channel` 分为图文绑定 `image`、纯文本 `text` 和缺失 `missing`。严格模式要求造型通过约束文字传达，允许文字兜底，另查 `memory_gaps` 核实未补上的图片。现有原图的编号命中不代表图片质量合格。
- `observations` 是历史模型发现和复核意见，按事件号一一对应。标为 `confirmed` 的结论仍可能与请求记录矛盾。不得直接当作人工真值或写入生产经验。
- `unknown_cast`、`not_checked` 和零分母需单列。旧分镜只绑定整段素材时，不能推断每个角色在每一镜都出场。

## 维护样本

[清单](cases.json) 按相对目录固定输入。生产记录的 SHA-256 覆盖 [history.py](history.py) 中 `STAGES` 顺序拼接的五份原始 JSON，分镜中断固定状态文件。历史复核只读已关闭的 SQLite 快照，按事件号排序，哈希覆盖所选事件的序号、类型、键、内容和上游。变更数据前人工复查标签、引用版本与摘要，保留旧案例。任何时候都不把原始运行数据或凭据提交到 Git。

[production.py](production.py) 调用现有 VideoClaw 回放、L1/L3 检索和阶段检查。[repair_loop.py](repair_loop.py) 用历史服装发现和受控复验结果检查局部退化、跨会话建议及撤回。两者都不发起生成或上传。

[DirectorBench](https://github.com/jiaminchen-1031/DirectorBench) 的时间连贯、文本与画面对齐，以及 [MSVBench](https://arxiv.org/abs/2602.23969) 的视觉属性一致性、状态变化与保持等维度用于选择观察点。这里不调用官方评分器。调试过的故事归入开发集，未来对比使用独立故事，冻结生成预算、模型、输入和评分协议，关闭开发集经验回流。

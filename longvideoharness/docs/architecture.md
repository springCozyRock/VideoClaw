# LongVideoHarness 的两条处理流程

[项目首页](../README.md) · [接入](integration.md) · [记忆](memory.md) · [修复](repair.md)

```mermaid
flowchart TB
    Host["外部制作系统 · VideoClaw"]
    Interface["Harness · 同步方法与持久订阅"]
    Host -->|提交产物、实际请求、选用版本| Interface
    Interface -->|上下文、检查结果、局部操作| Host
    subgraph Memory["生成前 · memory"]
        L1["L1 上下文编排"]
        L2["L2 条件化经验"]
        L3["L3 实体时间线与剧情事件"]
        L3 --> L1
        L2 --> L1
    end
    subgraph Repair["产物落盘后 · repair"]
        D["检测"] --> A["归因"] --> P["规划与预算"] --> V["候选验证"]
    end
    L4["L4 原始制作事件与版本血缘"]
    Interface --> L4
    L4 --> L3
    L1 --> Interface
    Interface --> D
    L4 --> A
    L2 --> P
    P -->|通过宿主执行| Host
    V --> L4
    L4 -.-> W["Dreaming · 后台复盘"]
    W -.-> L2
```

## 设计边界

宿主保存文件，执行外部模型请求，持有凭据和任务回执。Harness 以宿主提交的事实为依据，提供决策。模型和媒体操作由 `adapters/production.py` 中的 `ProductionHost` 定义，VideoClaw 实现在 `videoclaw/backend/integrations/longvideoharness/`。

同步检查针对一个已落盘版本。后台工作通过可恢复的游标读取已提交事件。只有同步返回的结果能阻止下一次付费提交。后台的视觉观察、跨镜扫描或经验整理没有完成时，系统不能假设它们已经验证成功。

## 版本如何串起来

剧本 → 剧本单元和素材版本 → 分镜 → 关键帧或参考图 → 实际请求 → 视频候选 → 入选镜头 → 单集视频 → 短剧清单。

一个节点可有多个输入。例如关键帧依赖分镜和参考素材。换图、人工修改视觉提示词、调整入选版本时保留旧记录。短剧清单记录宿主实际交付的各集版本，不会额外拼接或生成新视频。

## 兼容入口

旧事件名、序号和媒体路径继续生效，无需迁移 SQLite。历史数据缺少的引用保持缺失。新插件优先依赖公开的 `Harness`、`Hooks` 和 `ProductionHost`。命令行入口继续支持 `python -m longvideoharness.diagnostics` 和 `python -m longvideoharness.replay`。

# 开发导航

VideoClaw 和 LongVideoHarness 是仓库的两个主项目。命令从仓库根目录开始。

- 制作流程和模型客户端位于 `videoclaw/backend/`。网页位于 `videoclaw/frontend/`。
- 事件、记忆和诊断策略位于 `longvideoharness/longvideoharness/`。依赖模型、配置或实际渲染的操作由 `videoclaw/backend/integrations/longvideoharness/` 提供。
- 独立评测代码见 `research/`。历史项目见 `legacy/`。旧入口和运行目录见 [开发说明](docs/development/README.md)。

## 验证

运行 `scripts/test.sh` 检查 Harness 和隔离的后端。网页修改在 `videoclaw/frontend/` 下执行 `npm run build` 和 `npm run lint`。更改 Python 包数据后，构建 wheel 并在干净环境检查提示词和种子文件。

## 运行数据

本机的 `workspace/`、`experiments/`、`videoclaw/backend/code/` 可能指向共享存储。验证会话恢复、修复和删除时使用临时数据。历史事件通过路径和摘要引用媒体，移动产物前先核对回放和续跑引用。

# VideoClaw 与 LongVideoHarness 联合开发

以下命令从仓库根目录开始。联合环境使用 Python 3.11、uv、FFmpeg 和 Node.js 20.9+。独立使用记忆库需要 Python 3.10+。完整的生产流程和诊断修复使用 Linux 环境。

## 首次安装

```bash
(
  cd videoclaw/backend
  uv sync --frozen --extra dev --python 3.11
  uv pip install --python .venv/bin/python --no-deps -e ../../longvideoharness
  test -e config.yaml || cp config.yaml.example config.yaml
)
npm ci --prefix videoclaw/frontend
```

后端运行配置由 `videoclaw/backend/config.yaml` 提供。需要模型服务时，在设置页面填写对应平台的密钥。批量制作还会通过 `project_paths.py` 定位根目录的 `.env`。环境重新同步后，检查可编辑安装的 Harness 能否导入。

## 开发与测试

分别在两个终端启动后端和前端。

```bash
(cd videoclaw/backend && .venv/bin/python api_server.py)
```

```bash
npm run dev --prefix videoclaw/frontend
```

| 检查 | 在根目录运行 |
| --- | --- |
| Python 回归 | `scripts/test.sh` |
| 独立记忆库 | `(cd longvideoharness && python -m unittest discover -s tests)` |
| Python 包 | `(cd longvideoharness && uv build --wheel)` |
| 网页编译 | `npm run build --prefix videoclaw/frontend` |
| 前端规则 | `npm run lint --prefix videoclaw/frontend` |
| 诊断参数 | `scripts/longvideoharness-diagnose --help` |
| 批处理参数 | `(cd videoclaw/backend && .venv/bin/python production_batch.py --help)` |

`scripts/test.sh` 默认使用后端虚拟环境。可用 `VIDEOCLAW_PYTHON` 指定其他解释器的绝对路径。脚本先移除生产实验开关，在禁用 site-packages 的环境运行 Harness 测试，再在临时目录复制后端源码和测试，隔离真实配置及会话数据。

## 集成边界

- `core/harness_hooks.py` 解释生产事件。设置 `LONGVIDEOHARNESS_ROOT` 后，每个 session 写入独立的 `events.sqlite`。额外设置 `LONGVIDEOHARNESS_POLICY=adaptive` 启用 Segment 参考策略。对照实验使用不同的新会话。
- `production_batch.py --production-check` 走独立的质量检查路径，要求取消设置 `LONGVIDEOHARNESS_ROOT`。正式生成、扫描和修复可以触发计费请求。`--plan` 仍会写回放事件及抽帧结果。
- `longvideoharness.adapters.production.ProductionHost` 定义诊断需要的操作。默认由 `videoclaw/backend/integrations/longvideoharness/services.py` 实现。其他宿主可在启动工作线程前调用 `configure_host(host)`。新建宿主测试时可注入模拟服务。
- 旧会话中的 `video_style` 和 `expand_idea` 继续读写。当前剧本生成代码中没有独立的 `expand_idea` 分支。旧 Pipeline 名称 `quick_create` 由 `pipelines/runner.py` 映射到 `standard`。

## 本地存储与兼容路径

服务器保留已存在的外部挂载。新克隆需要按实验实际位置建立对应的本地目录或软链接。可用 `readlink -f 路径` 核对目标。

| 资源 | 位置 |
| --- | --- |
| 应用 | `videoclaw/`，旧路径 `video-claw/video-claw/` 通过链接访问 |
| OpenClaw | `videoclaw/openclaw/`，旧入口 `video-claw/SKILL.md` |
| 后端会话、媒体与临时文件 | `videoclaw/backend/code/`、`videoclaw/backend/temp/` |
| 评测资源 | 顶层 `benchmarks/`、`configs/`、`datasets/`、`evaluation/`、`environments/`、`third_party/`、`.venvs/` |
| 实验与输出 | `workspace/experiments/`、`workspace/outputs/`、`workspace/logs/`。已有实验继续使用顶层旧路径 |
| 实验工具 | `research/`，旧入口为顶层 `scripts/` 下的同名链接 |
| 历史研究 | `legacy/FilmAgent/`。使用其自身的依赖环境 |
| 文档配图 | `docs/assets/videoclaw/` 和 `docs/assets/filmagent/` |

完整复制实验时一起保留 SQLite、原始媒体、请求记录和版本文件。仅迁移数据库会导致历史证据中的媒体路径失效。

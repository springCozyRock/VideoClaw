# VideoClaw

视频制作应用包含六阶段工作流、独立 Pipeline 和 OpenClaw 集成。模型与服务配置见 [仓库说明](../README.md)，联合开发环境见 [开发说明](../docs/development/README.md)。

| 任务 | 代码入口 |
| --- | --- |
| 网页 | `frontend/app/page.tsx`、`frontend/components/WorkflowPanel.tsx` |
| 服务 | `backend/api_server.py`、`backend/api/app.py` |
| 编排、会话 | `backend/core/orchestrator.py`、`backend/core/workflow/` |
| 生产与素材 | `backend/core/agents/`、`backend/core/production.py`、`backend/core/production_media.py`、`backend/core/media/` |
| 逐段导演 | [分镜恢复、生成模式和用量统计](backend/docs/director.md) |
| 批处理 | `backend/benchmark_case.py`、`backend/production_batch.py` |
| 制作记忆与修复 | `backend/core/harness_hooks.py`、`backend/integrations/longvideoharness/` |
| OpenClaw | [SKILL.md](openclaw/SKILL.md) 和 [调用说明](openclaw/references/) |

从本目录运行 `bash install.sh` 或 Windows 下的 `install.bat`。开发环境中分别从 `backend/` 运行 `.venv/bin/python api_server.py`，从 `frontend/` 运行 `npm run dev`。默认端口为 8000 和 3000。

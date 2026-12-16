# 实验和评测

| 项目 | 入口 |
| --- | --- |
| [视觉资产独立评估](visual_assets/README.md) | `videoclaw/backend/.venv/bin/python -m research.visual_assets --help` |
| [LongVideoHarness 离线回放](harness_replay/README.md) | `PYTHONPATH=longvideoharness python3 -BS -m research.harness_replay` |
| MSVBench | `scripts/msvbench/msvbench.sh` 和 `scripts/msvbench/msvbench-aligned.sh` |
| DirectorBench | `scripts/directorbench/directorbench_public.sh` |
| MobileViCLIP | `scripts/mobileviclip/mobileviclip.sh` |
| MovieAgent 基线 | `baselines/movieagent/movieagent_msvbench.py` 和 `movieagent_batch.py` |

各入口按照脚本的真实位置定位仓库。仓库顶层 `scripts/` 下的同名链接供历史命令使用。评测依赖各自的模型、数据和虚拟环境，位置见 [开发说明](../docs/development/README.md)。MovieAgent 脚本还读取历史对比实验和仓库旁的 LongVideoMemory 数据。

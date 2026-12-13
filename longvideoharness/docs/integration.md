# 接入与事件

[返回架构](architecture.md)

## 只用标准库跑通一次调用

在项目目录 `longvideoharness/` 中运行以下 Python 示例。它在临时目录运行，不连接模型。

```python
from tempfile import TemporaryDirectory
from longvideoharness import Harness, Hooks


def check(event):
    if event["kind"] == "asset" and not event["data"].get("media"):
        yield dict(status="review", reason="缺少可见媒体")


with TemporaryDirectory() as session:
    h = Harness(session, hooks=Hooks(checks=(check,)))
    asset = h.record("asset", "coat", dict(summary="绿色外套"), entities=["a"])
    gate = h.after_artifact(asset, require_pass=True)
    assert gate["status"] == "review"
    beat = h.record("story_event", "handoff", dict(summary="甲把信交给乙"),
                    entities=["a", "b"], position=[1, 1, 1], inputs=[asset])
    packet = h.before_step(key="shot2", task="continuity_review", position=[1, 1, 2],
                           entities=["a"], references=[asset], media_slots=1)
    assert beat in h.get(packet["seq"])["inputs"]
    assert len(h.retrieve(task="story_events", entities=["a", "b"])["items"]) == 1
    assert packet["seq"] in h.affected(beat)
    assert asset in {e["seq"] for e in h.lineage(packet["seq"])}
```

## 三种接口

| 调用 | 时机和语义 |
| --- | --- |
| `record`、`get`、`lineage`、`affected` | 写入和查询不可变版本。使用 `affected(seq, within=成片序号)` 排除未选候选 |
| `before_step`、`after_artifact` | 同步编排与判断。注入建议和实际请求要分别记录 |
| `subscribe`、`schedule_dream` | 异步订阅或唤起后台整理。外部副作用用会话、订阅名和序号去重 |

`Hooks(checks=(... ,))` 接收同步检查器。返回的每项包含 `status`、`reason`，可提供 `source` 指向当前版本的上游。检查器只给出发现，模型提交交给宿主。使用 `adapters.production.configure_host` 在进程启动时注册新的生产服务。

插件关闭时 VideoClaw 可独立运行。开启方式、离线回放命令和历史会话恢复见 [项目首页](../README.md)。安装后以新进程使用新代码。无需为已有会话重建数据库。

# -*- coding: utf-8 -*-
"""智能体的六个部件，和我们代码的对应关系——**可检查的数据，不是一张讲稿**。

为什么要这个模块：答辩时最容易出的问题是"你说有记忆，代码在哪？"
所以这里把每个部件的**文件、入口、状态**写成常量，再用测试盯住：

- 文件必须真的存在；
- 入口名字必须真的出现在那个文件里；
- 状态只能取四个值，`missing` 就是 missing，不许美化。

用法：
    from ragbot.architecture import COMPONENTS, by_key
    for c in COMPONENTS:
        print(c.name_cn, c.module, c.status)
"""
from __future__ import annotations

from dataclasses import dataclass

# wired=已在主链路生效 / partial=有实现但覆盖不全 / off=实现了但默认关闭
# unused=实现存在、但主链路没调用 / missing=完全没有
STATUSES: tuple[str, ...] = ("wired", "partial", "off", "unused", "missing")


@dataclass(frozen=True)
class Component:
    key: str
    name_cn: str
    module: str          # 相对项目根的路径
    entry: str           # 该模块里的入口名（函数/类），测试会去文件里找它
    status: str
    note: str


COMPONENTS: tuple[Component, ...] = (
    Component("perception", "感知（读懂输入）", "ragbot/intent.py", "parse_rules", "wired",
              "规则解析出意图/地区/年度/字段/置信度；LLM 兜底在 IntentParser 里，主链路未启用"),
    Component("brain", "决策（选下一步）", "ragbot/orchestrator.py", "class Orchestrator", "wired",
              "规则状态机：按意图与置信度选 L0–L3，不调模型"),
    Component("tools", "工具与角色", "ragbot/agents.py", "class RetrieverAgent", "wired",
              "检索/抽取/写作/审校四个角色，契约在 contracts.py，失败归因在 Diagnoser"),
    Component("loop", "执行与回退（闭环）", "ragbot/flow.py", "def answer(", "wired",
              "M1 回退环：按 Verdict.layer 退回检索/抽取/写作，预算 L1=1、L2/L3=2"),
    Component("memory", "记忆（跨轮实体）", "ragbot/session.py", "class SessionState", "wired",
              "M4 已接主链路：接住地区/年度/事项；无事项可继承时追问"),
    Component("memory_pref", "记忆（用户偏好）", "ragbot/memory.py", "class Memory", "unused",
              "模块在、有测试，主链路没有调用——标 unused，不算进已实现"),
    Component("experience", "经验（日志与反馈）", "ragbot/trace_log.py", "def daily_log", "wired",
              "每轮落盘 trace-*.jsonl；👎/👍 在 feedback.py；回放在 history.py"),
    Component("cache", "经验（缓存复用）", "ragbot/cache.py", "class Cache", "partial",
              "精确匹配（C0/C1）在用；语义缓存 C2 实测后决定不开，见 汇报材料/1120/04_实验与结论/语义缓存能不能开.md"),
    Component("planning", "规划（拆多跳）", "", "", "missing",
              "没有。多跳问题靠 L2 并行检索，不做子问题分解（M3 未做）"),
)


def by_key(key: str) -> Component:
    for component in COMPONENTS:
        if component.key == key:
            return component
    raise KeyError(f"没有这个部件：{key!r}")


def summary() -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for component in COMPONENTS:
        counts[component.status] += 1
    return counts


__all__ = ["COMPONENTS", "Component", "STATUSES", "by_key", "summary"]

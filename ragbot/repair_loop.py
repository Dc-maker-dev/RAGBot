# -*- coding: utf-8 -*-
"""M1 回退环：审校不过时，决定「退回哪个官再来一次」。

现状是直线：`flow.answer` 里审校不过就退回写作官改一次，其他情况一律结束。
本模块把这一步抽成**纯函数**，好处是策略可测、可换，不用改主链路就能试新规则。

设计要点（规格见 `汇报材料/1120/02_方案与设计/M1_回退环.md`）：

1. **按层分流，不是一律重写**。引文错 → 写作官；事实单元错 → 抽取官；
   一个证据都没有 → 检索官。
2. **预算是按档位给的，不是按次数的**。L0 不回退，L1 最多 1 轮，L2/L3 最多 2 轮——
   首字延迟是红线，简单题不能因为"多智能体"变慢。
3. **本模块不调模型、不读文件、不碰全局状态**，只吃 `Verdict` 吐动作，
   与 `agents.py` / `orchestrator.py` 同一套约束。
4. **拿不准就停**：未知 layer、证据为空时的拒答，都不硬试。多跑一轮的代价是
   延迟和额度，不是"更聪明"。
"""
from __future__ import annotations

from dataclasses import dataclass

from .contracts import Verdict

ACTIONS: tuple[str, ...] = ("retrieve", "extract", "generate", "stop")

# 每个档位允许的回退轮数：L0 命中缓存不做事，L1 只给一次机会保首字延迟。
BUDGET: dict[str, int] = {"L0": 0, "L1": 1, "L2": 2, "L3": 2}

@dataclass(frozen=True)
class Repair:
    """一次回退决策：动作 + 为什么（原因要能进 trace，不然没法审计）。"""

    action: str
    reason: str

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"未知动作 {self.action!r}，只允许 {ACTIONS}")


def stop(reason: str) -> Repair:
    return Repair("stop", reason)


def decide(verdict: Verdict, *, round_index: int = 0, tier: str = "L1",
           evidence_n: int = 0, budget: int | None = None) -> Repair:
    """审校结果 + 当前轮次 + 档位 → 下一步动作。

    `round_index` 表示**已经回退过几次**：0 = 还没退过。
    `evidence_n` 是这一轮真实拿到的证据条数——它是"该退回检索"还是"该退回写作"
    的唯一判据，不能靠猜。
    """
    if not isinstance(verdict, Verdict):
        raise TypeError(f"verdict 必须是 Verdict，得到 {type(verdict).__name__}")
    if type(round_index) is not int or round_index < 0:
        raise ValueError("round_index 必须是非负整数")
    if type(evidence_n) is not int or evidence_n < 0:
        raise ValueError("evidence_n 必须是非负整数")
    allowed = BUDGET.get(tier, 0) if budget is None else int(budget)
    if allowed < 0:
        raise ValueError("budget 不能为负")

    if tier not in BUDGET and budget is None:
        return stop(f"未知档位 {tier!r}，不猜")
    if verdict.ok:
        return stop("审校通过")

    layer = getattr(verdict, "layer", "")
    if round_index >= allowed:
        return stop(f"{tier} 的回退预算 {allowed} 轮已用完（已退 {round_index} 轮）")
    if layer == "fact_unit":
        return Repair("extract", "事实单元没对上：回抽取官重新取值")
    if layer == "alignment":
        return Repair("generate", "有证据却没用上：回写作官重写")
    if layer == "citation":
        if evidence_n <= 0:
            return Repair("retrieve", "一条证据都没有，无从引用：回检索官换词重检")
        return Repair("generate", "证据在但引文不对：回写作官重写")
    if layer == "refusal":
        if evidence_n <= 0:
            # 没有证据时的拒答往往是对的，重试只会多烧一次调用。
            return stop("证据为空，拒答是合理行为，不重试")
        if round_index >= 1:
            # 同一批证据重写过一次还是拒答：提示词和证据都没变，再试也难有变化。
            return stop("同一批证据下连续拒答：接受拒答，不再重写")
        return Repair("generate", "有证据却拒答：回写作官把证据用起来")
    return stop(f"未归因的失败（layer={layer!r}），不硬试")


__all__ = ["ACTIONS", "ADAPTIVE_EXTRA", "BUDGET", "Repair", "decide", "stop"]

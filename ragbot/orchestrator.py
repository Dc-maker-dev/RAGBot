# -*- coding: utf-8 -*-
"""规则状态机编排器：多智能体的分层调度（T1）。

第一版编排**不是再来一个 LLM**，而是可测的规则判断（方案 §5.3 / §5.4）：

    if 缓存命中                                        -> L0 直答
    elif slots.needs_clarify                           -> L3 先追问
    elif intent in {compare, version_diff, timeline}   -> L2 并行检索 ×N
    elif intent == single_qa 且 confidence >= 0.85     -> L1 轻量链路
    else                                               -> L3 全官 + 追问

设计约束：

1. **模块顶层零重型 import**：只用标准库 + ``.contracts`` / ``.tools``（后者
   只依赖 ``.agents``）；store / retrievers / app / chroma / llm 一律不在
   导入期拉起。
2. **编排器不自己调模型**：检索、抽取、生成、审校全部由调用方以 callable 注入。
3. handler 协议：``handler(question, slots, context) -> Any``。``context`` 是
   此前步骤产出的快照（含 tier / reason / evidence / cells / answer 等），
   返回值由编排器按步骤收进结果字典。
4. ``run`` 的 L0 由 ``cache`` handler 探测触发：返回非 None 视为命中；
   返回 None 视为未命中，继续按规则选档。调用方若已知命中，也可直接用
   ``choose(..., cache_hit=True)`` 拿到 L0 路由。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .contracts import IntentSlots, Plan, Step
from .tools import REGISTRY

TIERS: tuple[str, ...] = ("L0", "L1", "L2", "L3")
HIGH_CONFIDENCE: float = 0.85
# A1 门禁的默认步数上限；传 Budget 时以 Budget.max_steps 为准。
DEFAULT_MAX_STEPS: int = 6
PARALLEL_INTENTS: frozenset[str] = frozenset(("compare", "version_diff", "timeline"))
DEFAULT_CLARIFY_QUESTION = "请补充你要查询的地区、年度和具体事项，可以吗？"

# 各档位实际执行的 handler 链（L2/L3 在调用方提供 extract 时插入抽取步骤）。
_BASE_CHAINS: dict[str, tuple[str, ...]] = {
    "L0": ("cache",),
    "L1": ("retrieve", "generate", "verify"),
    "L2": ("retrieve", "generate", "verify"),
    "L3": ("retrieve", "generate", "verify"),
}

# 各档位缺一不可的 handler（extract 是可选钩子）。
_REQUIRED_HANDLERS: dict[str, tuple[str, ...]] = {
    "L0": ("cache",),
    "L1": ("retrieve", "generate", "verify"),
    "L2": ("retrieve", "generate", "verify"),
    "L3": ("retrieve", "generate", "verify"),
}

_OUTPUT_KEYS: dict[str, str] = {
    "cache": "answer",
    "retrieve": "evidence",
    "extract": "cells",
    "generate": "answer",
    "verify": "verdict",
}

_OPTIONAL_EXTRACT_TIERS: frozenset[str] = frozenset(("L2", "L3"))


@dataclass
class Route:
    """一次调度决策：档位 + 可解释的原因。"""

    tier: str = "L0"
    reason: str = ""

    def __post_init__(self) -> None:
        if self.tier not in TIERS:
            raise ValueError(f"未知档位 {self.tier!r}，只允许 {TIERS}")


class Orchestrator:
    """规则状态机。无状态、无模型、无 IO；能力全部由 handlers 注入。"""

    def choose(self, slots: IntentSlots, *, cache_hit: bool = False) -> Route:
        """按方案 §5.4 的优先级选择档位。规则顺序即优先级。"""
        if cache_hit:
            return Route("L0", "缓存命中：直接返回缓存结果，0 次模型调用")
        if slots.needs_clarify:
            return Route("L3", "槽位不足（needs_clarify）：先追问再检索")
        if slots.intent in PARALLEL_INTENTS:
            return Route("L2", f"意图 {slots.intent}：并行检索 ×N 后抽取/写作/审校")
        if slots.intent == "single_qa" and slots.confidence >= HIGH_CONFIDENCE:
            return Route(
                "L1",
                f"single_qa 且规则高置信（{slots.confidence:.2f} >= "
                f"{HIGH_CONFIDENCE:.2f}）：轻量链路",
            )
        return Route(
            "L3",
            f"意图 {slots.intent!r} / 置信度 {slots.confidence:.2f}：全官链路，必要时追问",
        )

    def validate(self, plan: Plan, *, budget: Any = None) -> list[str]:
        """A1 门禁：规划器只提议，越界在这里被拦下。

        返回**中文**拒绝原因列表；空列表表示计划可以交给执行器（A2 才执行）。
        四道门：

        1. 每一步的 ``action`` 必须在 ``REGISTRY``（大小写与拼写完全一致）；
        2. 步数不超过 ``max_steps``（传 ``Budget`` 时用 ``budget.max_steps``）；
        3. ``success`` 不能为空——没有验收条件的计划直接拒；
        4. 预算够（A3 ``Budget``；不传 budget 时这一条视为通过）。

        传了 ``budget`` 且计划通过时，按计划步数与调用数**当场扣减**（A3：
        在 validate 时就扣，不等跑完才发现超）。
        """
        if not isinstance(plan, Plan):
            return [f"plan 必须是 Plan 契约，得到 {type(plan).__name__}"]

        problems: list[str] = []
        steps = plan.steps
        if not isinstance(steps, list):
            return [f"plan.steps 必须是列表，得到 {type(steps).__name__}"]

        max_steps = (getattr(budget, "max_steps", DEFAULT_MAX_STEPS)
                     if budget is not None else DEFAULT_MAX_STEPS)
        if not steps:
            problems.append("计划至少要有一步（当前 0 步）；空计划没有可执行内容")
        elif len(steps) > max_steps:
            problems.append(
                f"步数 {len(steps)} 超过上限 {max_steps}（max_steps）"
            )

        for index, step in enumerate(steps, start=1):
            if not isinstance(step, Step):
                problems.append(
                    f"第 {index} 步不是 Step 契约，得到 {type(step).__name__}"
                )
                continue
            action = step.action
            if not isinstance(action, str) or not action:
                problems.append(
                    f"第 {index} 步的 action 必须是非空字符串，得到 {action!r}"
                )
            elif action not in REGISTRY:
                problems.append(
                    f"第 {index} 步的工具 {action!r} 不在工具注册表"
                    f"（大小写与拼写必须完全一致；可用："
                    f"{', '.join(sorted(REGISTRY))}）"
                )
            if not isinstance(step.args, dict):
                problems.append(
                    f"第 {index} 步的 args 必须是字典，"
                    f"得到 {type(step.args).__name__}"
                )

        success = plan.success
        if not isinstance(success, str):
            problems.append(
                f"success 必须是字符串（写清什么算做完），"
                f"得到 {type(success).__name__}"
            )
        elif not success.strip():
            problems.append(
                "success 不能为空：计划必须写清什么算做完（可验证的验收条件）"
            )

        if budget is not None:
            problems.extend(budget.check_plan(plan))
            if not problems:
                budget.charge_plan(plan)
        return problems

    def run(
        self,
        question: str,
        slots: IntentSlots,
        *,
        handlers: Mapping[str, Callable[..., Any]],
    ) -> dict:
        """按档位调用注入的 handlers，返回可追溯的结果字典。

        不发起任何模型调用；缺 handler 时抛 ValueError 并点名。
        """
        if not isinstance(handlers, Mapping):
            raise TypeError("handlers 必须是 {名称: callable} 的 mapping")

        outputs: dict[str, Any] = {}
        steps: list[str] = []

        # L0 探测：调用方注入 cache 时先问缓存；None 表示未命中。
        cache = handlers.get("cache")
        if cache is not None:
            cached = self._invoke(cache, "cache", question, slots, "L0", "缓存探测", outputs)
            if cached is not None:
                steps.append("cache")
                return {
                    "tier": "L0",
                    "reason": "缓存命中：直接返回缓存结果，0 次模型调用",
                    "question": question,
                    "steps": steps,
                    "answer": cached,
                    "trace": [{"step": "cache", "agent": self._agent_name(cache),
                               "ms": 0.0, "ok": True}],
                }

        route = self.choose(slots)
        tier = route.tier

        # 槽位不足时先追问：不检索、不生成，也不要求任何 handler。
        if tier == "L3" and slots.needs_clarify:
            return {
                "tier": tier,
                "reason": route.reason,
                "question": question,
                "steps": steps,
                "clarify_question": slots.clarify_question or DEFAULT_CLARIFY_QUESTION,
                "trace": [],
            }

        missing = [name for name in _REQUIRED_HANDLERS[tier] if name not in handlers]
        if missing:
            raise ValueError(
                f"Orchestrator.run: 档位 {tier} 缺少 handler: {', '.join(missing)}"
                f"（已注入: {', '.join(sorted(handlers)) or '无'}）"
            )

        chain = list(_BASE_CHAINS[tier])
        # 抽取只为「对比/版本/时间线」这类需要逐格取值的题服务；L3 的普通叙述题
        # 也插一次抽取纯属白等 6 秒（12-07 实测），所以按意图收窄。
        if (tier in _OPTIONAL_EXTRACT_TIERS and "extract" in handlers
                and slots.intent in PARALLEL_INTENTS):
            chain.insert(chain.index("generate"), "extract")

        trace: list[dict[str, Any]] = []
        for name in chain:
            start = time.perf_counter()
            value = self._invoke(
                handlers[name], name, question, slots, tier, route.reason, outputs
            )
            elapsed = (time.perf_counter() - start) * 1000
            outputs[_OUTPUT_KEYS[name]] = value
            steps.append(name)
            trace.append({
                "step": name,
                "agent": self._agent_name(handlers[name]),
                "ms": round(elapsed, 1),
                "ok": bool(getattr(value, "ok", True)),
            })

        result: dict[str, Any] = {
            "tier": tier,
            "reason": route.reason,
            "question": question,
            "steps": steps,
            "trace": trace,
        }
        result.update(outputs)
        return result

    @staticmethod
    def _agent_name(handler: Callable[..., Any]) -> str:
        """绑定方法是角色实例时，取它的 name（检索官/写作官/…）；否则留空。"""
        return getattr(getattr(handler, "__self__", None), "name", "")

    @staticmethod
    def _invoke(
        handler: Callable[..., Any],
        name: str,
        question: str,
        slots: IntentSlots,
        tier: str,
        reason: str,
        outputs: Mapping[str, Any],
    ) -> Any:
        if not callable(handler):
            raise TypeError(f"handler {name!r} 不是 callable: {type(handler).__name__}")
        context: dict[str, Any] = {
            "tier": tier,
            "reason": reason,
            "question": question,
            "slots": slots,
        }
        context.update(outputs)  # 只读快照：后续步骤从这里拿 evidence / cells / answer
        return handler(question, slots, context)


__all__ = ["Route", "Orchestrator", "TIERS", "DEFAULT_MAX_STEPS"]

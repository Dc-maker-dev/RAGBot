# -*- coding: utf-8 -*-
"""A2 多步循环与中止：可显式调用，不接进 ``flow.answer`` 默认路径。

循环骨架（每一步都可审计）：

    propose   -> planner.propose(question, slots) -> Plan
    validate  -> Orchestrator.validate(plan, budget=预算探针)
    act       -> 注入的 executor[action](question, slots, context)
    observe   -> 收集证据 / 判词 / 答案，统计本步新增证据条数
    decide    -> 成功？无进展？超预算？下一步危险？

**中止四条，缺一不可**：

1. ``success`` 谓词为真（可注入 ``success(state) -> bool``；默认：最后一条
   Verdict 为 ok 且答案非空）；
2. 连续 ``max_no_progress`` 步没有新增证据（默认 2）；
3. 预算耗尽（A3 ``Budget``：每执行一步扣 1 步、扣 1 次调用，cache 不调模型
   不扣调用；超了直接点明是步数 / 调用数 / 秒 / 元）；
4. 下一步 ``danger >= 1`` → 不执行该步，返回 ``needs_human=True``。

另有两类安全停法（不属于"目标/进展/预算/危险"四条，但宁可停也不猜）：
规划器没有给出计划、计划被门禁拒绝、计划与上一轮完全相同、执行器缺 action、执行抛异常。

预算口径说明：``validate`` 用一份 ``Budget`` 副本做**计划级预检**（不消耗真实
预算），真正扣减按**执行到的步**进行。这样计划里靠后的步骤因危险或失败没执行时，
不会提前把预算扣掉；超支时也能说清是哪一项。
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from typing import Any, Callable, Mapping

from .budget import Budget, BudgetExceeded
from .contracts import Evidence, IntentSlots, Plan, Step, Verdict
from .orchestrator import Orchestrator
from .tools import REGISTRY

# 停法代码（进 trace，便于前端 / 评测器直接判）
STOP_SUCCESS = "success"
STOP_NO_PROGRESS = "no_progress"
STOP_BUDGET = "budget"
STOP_NEEDS_HUMAN = "needs_human"
STOP_PLAN_REJECTED = "plan_rejected"
STOP_ERROR = "error"
STOP_REPEAT_PLAN = "repeat_plan"

#: 需要人工确认的危险等级阈值
DANGER_HUMAN = 1


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _verdict_ok(verdict: Any) -> bool:
    if isinstance(verdict, Mapping):
        return bool(verdict.get("ok"))
    return bool(getattr(verdict, "ok", False))


def default_success(state: "LoopState") -> bool:
    """默认验收：最后一条审校判词 ok，且答案非空。"""
    return _verdict_ok(state.final_verdict) and bool((state.answer or "").strip())


@dataclass
class LoopState:
    """一次多步循环的全部可审计状态。"""

    question: str
    slots: IntentSlots
    steps_done: int = 0
    evidence: list[Any] = field(default_factory=list)
    verdicts: list[Any] = field(default_factory=list)
    last_progress: int = -1        # 最后一次新增证据发生在第几步（1 起）；-1 = 从未
    no_progress_steps: int = 0     # 连续多少步没有新增证据
    budget: Budget | None = None
    done: bool = False
    stop_reason: str = ""
    stop_detail: str = ""
    needs_human: bool = False
    answer: str = ""
    cells: list[Any] = field(default_factory=list)
    plans: list[Plan] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)

    @property
    def last_progress_at(self) -> int:
        """规格里的旧名字，等价于 ``last_progress``。"""
        return self.last_progress

    @property
    def final_verdict(self) -> Any:
        return self.verdicts[-1] if self.verdicts else None

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好快照（脚本输出 / trace 页可用）。"""
        return {
            "question": self.question,
            "steps_done": self.steps_done,
            "evidence": _jsonable(self.evidence),
            "verdicts": _jsonable(self.verdicts),
            "last_progress": self.last_progress,
            "last_progress_at": self.last_progress,
            "no_progress_steps": self.no_progress_steps,
            "answer": self.answer,
            "cells": _jsonable(self.cells),
            "done": self.done,
            "stop_reason": self.stop_reason,
            "stop_detail": self.stop_detail,
            "needs_human": self.needs_human,
            "budget": self.budget.as_dict() if self.budget is not None else None,
            "plans": [_jsonable(plan) for plan in self.plans],
            "trace": _jsonable(self.trace),
        }


def _evidence_key(item: Any) -> str:
    if isinstance(item, Mapping):
        return str(item.get("id") or item.get("text") or "")
    return str(getattr(item, "id", "") or getattr(item, "text", ""))


def _looks_like_evidence(item: Any) -> bool:
    return isinstance(item, Evidence) or (
        isinstance(item, Mapping) and ("text" in item or "id" in item)
    )


class AgentLoop:
    """propose → validate → act → observe → decide 的多步循环。

    ``planner`` 需提供 ``propose(question, slots) -> Plan | None``（A1 的
    ``RulePlanner`` / ``LLMPlanner`` 都满足）；``executor`` 是
    ``{action: callable}``，callable 签名与 handler 协议一致：
    ``(question, slots, context) -> Any``。
    """

    def __init__(
        self,
        planner: Any,
        executor: Mapping[str, Callable[..., Any]],
        *,
        orchestrator: Orchestrator | None = None,
        success: Callable[[LoopState], bool] | None = None,
        max_no_progress: int = 2,
        budget: Budget | None = None,
    ) -> None:
        if not callable(getattr(planner, "propose", None)):
            raise TypeError("planner 必须提供 propose(question, slots) 方法")
        if not isinstance(executor, Mapping):
            raise TypeError("executor 必须是 {action: callable} 的 mapping")
        for name, fn in executor.items():
            if not callable(fn):
                raise TypeError(
                    f"executor[{name!r}] 必须是 callable，得到 {type(fn).__name__}"
                )
        if type(max_no_progress) is not int or max_no_progress < 1:
            raise ValueError("max_no_progress 必须是正整数")
        if budget is not None and not isinstance(budget, Budget):
            raise TypeError(f"budget 必须是 Budget，得到 {type(budget).__name__}")
        if success is not None and not callable(success):
            raise TypeError("success 必须是 callable 或 None")

        self.planner = planner
        self.executor = dict(executor)
        self.orchestrator = orchestrator or Orchestrator()
        self.success = success or default_success
        self.max_no_progress = max_no_progress
        self.budget = budget if budget is not None else Budget()
        self._seen: set[str] = set()
        self._last_ms: float = 0.0

    # ------------------------------------------------------------ 主循环
    def run(self, question: str, slots: IntentSlots) -> LoopState:
        state = LoopState(question=question, slots=slots, budget=self.budget)
        self._seen = set()
        last_plan = None

        while not state.done:
            plan = self._propose(state)
            if plan is None:
                break
            # 计划没变就别重跑：同样的步骤、同样的输入，只会得到同样的结果，
            # 多跑一轮只是把延迟翻倍（2026-12-06 任务模式实测 8 步里有一半是重跑）。
            # 只对「多步整链」生效：单步计划重复是循环的正常形态（想一步、做一步、再看），
            # 由无进展和预算去管；整链重复才是重跑。
            signature = (tuple((step.action, repr(_jsonable(step.args))) for step in plan.steps)
                         if len(plan.steps) > 1 else None)
            if signature is not None and signature == last_plan:
                self._stop(state, STOP_REPEAT_PLAN,
                           "计划与上一轮完全相同，重跑只会得到同样的结果")
                break
            last_plan = signature

            # 计划级预检：用预算副本验证，避免"计划没执行完却先扣了钱"。
            probe = replace(self.budget)
            problems = self.orchestrator.validate(plan, budget=probe)
            if problems:
                if any("预算不足" in problem for problem in problems):
                    self._stop(state, STOP_BUDGET,
                               "预算不足：" + "；".join(problems),
                               problems=problems)
                else:
                    self._stop(state, STOP_PLAN_REJECTED,
                               "计划被门禁拒绝：" + "；".join(problems),
                               problems=problems)
                break

            for step in plan.steps:
                if state.done:
                    break
                if not self._before_step(state, step):
                    break
                value, failed = self._act(state, step)
                if failed:
                    break
                state.steps_done += 1
                added = self._observe(state, step, value)
                state.trace.append({
                    "step": step.action,
                    "agent": self._agent_name(step.action),
                    "ms": round(self._last_ms, 1),
                    "ok": self._ok_value(value),
                    "index": state.steps_done,
                    "added_evidence": added,
                })
                if self._decide(state, step, added):
                    break

        return state

    # ------------------------------------------------------------ 各阶段
    def _propose(self, state: LoopState) -> Plan | None:
        try:
            plan = self.planner.propose(state.question, state.slots)
        except Exception as exc:                                 # noqa: BLE001
            self._stop(state, STOP_ERROR,
                       f"规划器调用失败：{type(exc).__name__}: {exc}")
            return None
        if plan is None:
            problems = list(getattr(self.planner, "last_problems", []) or [])
            detail = "规划器没有给出计划"
            if problems:
                detail += "：" + "；".join(str(item) for item in problems)
            self._stop(state, STOP_PLAN_REJECTED, detail, problems=problems)
            return None
        if not isinstance(plan, Plan):
            self._stop(state, STOP_PLAN_REJECTED,
                       f"规划器返回的不是 Plan，得到 {type(plan).__name__}")
            return None
        state.plans.append(plan)
        return plan

    def _before_step(self, state: LoopState, step: Step) -> bool:
        """危险门 + 预算扣减；返回 False 表示已停。"""
        spec = REGISTRY.get(step.action)
        danger = getattr(spec, "danger", 0)
        if danger >= DANGER_HUMAN:
            self._stop(
                state, STOP_NEEDS_HUMAN,
                f"下一步 {step.action!r} 的 danger={danger}（≥{DANGER_HUMAN}），"
                f"已停下等待人工确认",
                extra={"index": state.steps_done + 1, "action": step.action,
                       "danger": danger},
            )
            state.needs_human = True
            return False
        try:
            self.budget.charge(
                steps=1, calls=0 if step.action == "cache" else 1,
            )
        except BudgetExceeded as exc:
            self._stop(state, STOP_BUDGET,
                       "预算耗尽：" + "；".join(exc.problems),
                       problems=exc.problems,
                       extra={"index": state.steps_done + 1})
            return False
        return True

    def _act(self, state: LoopState, step: Step) -> tuple[Any, bool]:
        fn = self.executor.get(step.action)
        if fn is None:
            self._stop(state, STOP_ERROR,
                       f"执行器没有为工具 {step.action!r} 提供 callable",
                       extra={"index": state.steps_done + 1})
            return None, True
        start = time.perf_counter()
        try:
            value = fn(state.question, state.slots, self._context(state))
        except Exception as exc:                                 # noqa: BLE001
            self._last_ms = (time.perf_counter() - start) * 1000
            state.trace.append({
                "step": step.action,
                "agent": self._agent_name(step.action),
                "ms": round(self._last_ms, 1),
                "ok": False,
                "index": state.steps_done + 1,
                "added_evidence": 0,
            })
            self._stop(state, STOP_ERROR,
                       f"执行 {step.action!r} 失败：{type(exc).__name__}: {exc}",
                       extra={"index": state.steps_done + 1})
            return None, True
        self._last_ms = (time.perf_counter() - start) * 1000
        return value, False

    def _observe(self, state: LoopState, step: Step, value: Any) -> int:
        """收集本步产出；返回新增证据条数（无进展检测的唯一依据）。"""
        action = step.action
        added = 0
        if action == "retrieve":
            added = self._merge_evidence(state, value)
        elif action == "extract":
            state.cells = list(value) if isinstance(value, (list, tuple)) else []
        elif action == "generate":
            state.answer = value if isinstance(value, str) else str(value or "")
        elif action == "verify":
            state.verdicts.append(value)
        elif action == "cache":
            if value is not None:
                state.answer = value if isinstance(value, str) else str(value)
        else:
            # 未知 / 扩展工具：按返回类型收，不丢结果。
            if isinstance(value, (list, tuple)) and all(
                _looks_like_evidence(item) for item in value
            ):
                added = self._merge_evidence(state, value)
            elif isinstance(value, Verdict):
                state.verdicts.append(value)
            elif isinstance(value, str):
                state.answer = value
        return added

    def _merge_evidence(self, state: LoopState, value: Any) -> int:
        if value is None:
            return 0
        items = list(value) if isinstance(value, (list, tuple)) else [value]
        added = 0
        for item in items:
            key = _evidence_key(item)
            if key:
                if key in self._seen:
                    continue
                self._seen.add(key)
            state.evidence.append(item)
            added += 1
        return added

    def _decide(self, state: LoopState, step: Step, added: int) -> bool:
        """返回 True 表示已停。成功优先于无进展（目标达成就是停）。

        无进展只看**会产出证据的步骤**（注册表里 ``returns == "Evidence"``，
        目前只有 retrieve）。抽取 / 生成 / 审校本来就不产生证据，把它们算成
        「无进展」会让一条 retrieve→extract→generate→verify 的计划在审校之前
        就被掐断——2026-11-29 真跑任务时踩到过。
        """
        try:
            if self.success(state):
                self._stop(state, STOP_SUCCESS,
                           "目标达成：success 谓词为真")
                return True
        except Exception as exc:                                 # noqa: BLE001
            self._stop(state, STOP_ERROR,
                       f"success 谓词执行失败：{type(exc).__name__}: {exc}")
            return True

        if added:
            state.no_progress_steps = 0
            state.last_progress = state.steps_done
            return False

        if not self._probes_evidence(step.action):
            return False

        state.no_progress_steps += 1
        if state.no_progress_steps >= self.max_no_progress:
            where = (f"最后新增在第 {state.last_progress} 步"
                     if state.last_progress > 0 else "从未新增")
            self._stop(
                state, STOP_NO_PROGRESS,
                f"连续 {state.no_progress_steps} 步没有新增证据（{where}）",
            )
            return True
        return False

    @staticmethod
    def _probes_evidence(action: str) -> bool:
        """这一步是不是「本该带来新证据」的步骤。"""
        spec = REGISTRY.get(action)
        return bool(spec is not None and getattr(spec, "returns", "") == "Evidence")

    # ------------------------------------------------------------ 工具
    def _context(self, state: LoopState) -> dict[str, Any]:
        """与 handler 协议一致的只读快照。"""
        return {
            "question": state.question,
            "slots": state.slots,
            "tier": "loop",
            "reason": "A2 多步循环",
            "steps_done": state.steps_done,
            "evidence": list(state.evidence),
            "cells": list(state.cells),
            "answer": state.answer,
            "verdict": state.final_verdict,
        }

    @staticmethod
    def _agent_name(action: str) -> str:
        spec = REGISTRY.get(action)
        roles = getattr(spec, "roles", ()) if spec is not None else ()
        return roles[0] if roles else ""

    @staticmethod
    def _ok_value(value: Any) -> bool:
        if isinstance(value, Mapping):
            return bool(value.get("ok", True))
        return bool(getattr(value, "ok", True))

    def _stop(self, state: LoopState, reason: str, detail: str, *,
              problems: list[str] | None = None,
              extra: dict[str, Any] | None = None) -> None:
        state.done = True
        state.stop_reason = reason
        state.stop_detail = detail
        entry: dict[str, Any] = {
            "step": "stop",
            "agent": "编排",
            "ms": 0.0,
            "ok": True,
            "phase": "stop",
            "reason": reason,
            "detail": detail,
            "index": state.steps_done,
        }
        if problems:
            entry["problems"] = list(problems)
        if extra:
            entry.update(extra)
        state.trace.append(entry)


def run_loop(
    question: str,
    slots: IntentSlots,
    *,
    planner: Any,
    executor: Mapping[str, Callable[..., Any]],
    orchestrator: Orchestrator | None = None,
    success: Callable[[LoopState], bool] | None = None,
    max_no_progress: int = 2,
    budget: Budget | None = None,
) -> LoopState:
    """函数式便捷入口，等价于构造 ``AgentLoop(...).run(...)``。"""
    return AgentLoop(
        planner,
        executor,
        orchestrator=orchestrator,
        success=success,
        max_no_progress=max_no_progress,
        budget=budget,
    ).run(question, slots)


__all__ = [
    "AgentLoop",
    "LoopState",
    "run_loop",
    "default_success",
    "STOP_SUCCESS",
    "STOP_NO_PROGRESS",
    "STOP_BUDGET",
    "STOP_NEEDS_HUMAN",
    "STOP_PLAN_REJECTED",
    "STOP_ERROR",
    "DANGER_HUMAN",
]

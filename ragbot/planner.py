# -*- coding: utf-8 -*-
"""A1 planner：只提议，不执行任何工具，也不自己调检索。

两种实现：

* ``RulePlanner``：把 ``Orchestrator.choose()`` 的 if 表包成 ``Plan``，
  用于对照与兜底——它与现有链路同源，不会提出新动作；
* ``LLMPlanner``：让模型输出 JSON 计划。解析**复用** ``tool_request`` 的严格
  解码与白名单校验（唯一 json 围栏、拒绝重复键、拒绝协议外字段、拒绝非白名单
  工具），不另写一套宽松解析。

安全约束：planner 只产出 ``Plan`` 对象；能不能执行由
``Orchestrator.validate`` 的四道门决定。A1 阶段即使计划合法也**不执行**。
"""
from __future__ import annotations

from typing import Any, Callable

from .contracts import IntentSlots, Plan, Step
from .orchestrator import DEFAULT_MAX_STEPS, Orchestrator
from .tool_request import ALLOWED, ToolRequest, decode_object, validate as validate_tool
from .tools import describe

_PLAN_ROOT_KEYS = frozenset({"steps", "reason", "success"})
_PLAN_REQUIRED_KEYS = frozenset({"steps", "success"})
_STEP_KEYS = frozenset({"action", "args"})

# 规则计划沿用编排器的档位链；L2 按完整链路写出 extract，
# 至于最终是否执行抽取，仍由编排器按注入的 handler 决定。
_RULE_CHAINS: dict[str, tuple[str, ...]] = {
    "L0": ("cache",),
    "L1": ("retrieve", "generate", "verify"),
    "L2": ("retrieve", "extract", "generate", "verify"),
    "L3": ("retrieve", "generate", "verify"),
}

_SUCCESS: dict[str, str] = {
    "L0": "返回缓存答案，且不调用任何模型",
    "L1": "审校官判 ok=True，且答案含可核对的出处",
    "L2": "审校官判 ok=True，且每个对比主体都有结果",
    "L3": "审校官判 ok=True，答案未拒答且含出处",
}

_CLARIFY_SUCCESS = "用户补充地区/年度后重新解析槽位，并给出可审校的答案"


def _step_args(action: str, question: str, slots: IntentSlots) -> dict[str, Any]:
    if action == "cache":
        return {"question": question}
    if action == "retrieve":
        return {"query": question, "k": 8}
    if action == "extract":
        return {"question": question, "field": getattr(slots, "field", "")}
    return {"question": question}


class RulePlanner:
    """把现有 ``Orchestrator.choose()`` 的 if 表包成 Plan。

    ``needs_clarify`` 时返回**空步骤**计划：这一步本就不该调用任何工具，
    门禁会以「计划至少要有一步」拒绝它——这是有意的，提示执行器先追问。
    """

    name = "rule"

    def __init__(self, orchestrator: Orchestrator | None = None) -> None:
        self._orchestrator = orchestrator or Orchestrator()

    def propose(self, question: str, slots: IntentSlots, *,
                cache_hit: bool = False) -> Plan:
        if slots.needs_clarify:
            return Plan(
                steps=[],
                reason="槽位不足（needs_clarify）：先追问，不执行任何工具",
                success=_CLARIFY_SUCCESS,
            )
        route = self._orchestrator.choose(slots, cache_hit=cache_hit)
        steps = [
            Step(action=action, args=_step_args(action, question, slots))
            for action in _RULE_CHAINS[route.tier]
        ]
        return Plan(steps=steps, reason=route.reason, success=_SUCCESS[route.tier])


def _build_prompt(question: str, slots: IntentSlots | None,
                  *, max_steps: int) -> str:
    tools = [item for item in describe() if item["exposed"]]
    if tools:
        tool_lines = "\n".join(
            f"- {item['name']}：{item['description']} "
            f"args={item['args']}，cost={item['cost']}"
            for item in tools
        )
    else:
        tool_lines = "（当前没有可提议的工具）"
    slots_line = ""
    if slots is not None:
        slots_line = (
            f"\n意图：{getattr(slots, 'intent', '')}"
            f"；地区/主体：{[getattr(t, 'region', '') for t in getattr(slots, 'targets', [])]}"
            f"；字段：{getattr(slots, 'field', '') or '未指定'}"
        )
    example = (
        '{"steps":[{"action":"retrieve","args":{"query":"具体检索说法","k":8}}],'
        '"reason":"为什么这样查","success":"什么算做完（可验证）"}'
    )
    return (
        "你是任务规划器。只输出**唯一一个** json 代码块，不要解释。\n"
        f"最多 {max_steps} 步，只能使用下列工具：\n{tool_lines}\n"
        f"问题：{question}{slots_line}\n"
        f"输出格式示例：\n{example}\n"
        "success 必须写清可验证的验收条件，不能为空。"
    )


class LLMPlanner:
    """让模型提议计划；解析失败返回 None，原因留在 ``last_problems``。"""

    name = "llm"

    def __init__(self, ask: Callable[[list[dict[str, str]]], str] | None = None,
                 *, max_steps: int = DEFAULT_MAX_STEPS) -> None:
        if type(max_steps) is not int or max_steps < 1:
            raise ValueError("max_steps 必须是正整数")
        self._ask = ask
        self.max_steps = max_steps
        self.last_problems: list[str] = []

    def propose(self, question: str, slots: IntentSlots | None = None, *,
                context: dict | None = None) -> Plan | None:
        prompt = _build_prompt(question, slots, max_steps=self.max_steps)
        messages = [{"role": "user", "content": prompt}]
        ask = self._ask
        if ask is None:
            from .llm import chat_once as ask  # 懒加载：import 本模块不拉起重依赖
        reply = ask(messages)
        plan, problems = parse_plan(reply, max_steps=self.max_steps)
        self.last_problems = problems
        return plan


def parse_plan(text: str, *, max_steps: int = DEFAULT_MAX_STEPS
               ) -> tuple[Plan | None, list[str]]:
    """严格解析模型输出的计划；返回 ``(plan, problems)``。

    结构层复用 ``tool_request.decode_object``（唯一围栏、拒绝重复键与
    NaN/Infinity），参数层复用 ``tool_request.validate``（白名单 + query/k 约束）。
    任何一步不合法都返回 ``(None, 中文原因)``，绝不返回"尽量拼出来"的计划。
    """
    value = decode_object(text)
    if value is None:
        return None, [
            "不是一个唯一的 json 代码块（或存在重复键、NaN/Infinity 等非法 JSON）"
        ]

    problems: list[str] = []
    extra = set(value) - _PLAN_ROOT_KEYS
    if extra:
        problems.append(f"协议外字段：{', '.join(sorted(extra))}")
    missing = _PLAN_REQUIRED_KEYS - set(value)
    if missing:
        problems.append(f"缺少必填字段：{', '.join(sorted(missing))}")

    steps: list[Step] = []
    if "steps" in value:
        raw_steps = value["steps"]
        if not isinstance(raw_steps, list):
            problems.append(
                f"steps 必须是列表，得到 {type(raw_steps).__name__}"
            )
        else:
            if not raw_steps:
                problems.append("计划至少要有一步（当前 0 步）")
            elif len(raw_steps) > max_steps:
                problems.append(
                    f"步数 {len(raw_steps)} 超过上限 {max_steps}（max_steps）"
                )
            for index, item in enumerate(raw_steps, start=1):
                step, step_problems = _parse_step(item, index)
                problems.extend(step_problems)
                if step is not None:
                    steps.append(step)

    if "success" in value:
        success = value["success"]
        if not isinstance(success, str):
            problems.append(
                f"success 必须是字符串（写清什么算做完），"
                f"得到 {type(success).__name__}"
            )
        elif not success.strip():
            problems.append(
                "success 不能为空：计划必须写清什么算做完（可验证的验收条件）"
            )

    reason = value.get("reason", "")
    if not isinstance(reason, str):
        problems.append(
            f"reason 必须是字符串，得到 {type(reason).__name__}"
        )

    if problems:
        return None, problems
    return Plan(steps=steps, reason=reason, success=value["success"]), []


def _parse_step(item: Any, index: int) -> tuple[Step | None, list[str]]:
    if not isinstance(item, dict):
        return None, [
            f"第 {index} 步必须是对象，得到 {type(item).__name__}"
        ]
    problems: list[str] = []
    extra = set(item) - _STEP_KEYS
    if extra:
        problems.append(
            f"第 {index} 步存在协议外字段：{', '.join(sorted(extra))}"
        )

    action = item.get("action")
    if not isinstance(action, str) or not action:
        problems.append(
            f"第 {index} 步的 action 必须是非空字符串，得到 {action!r}"
        )
        return None, problems
    if action not in ALLOWED:
        problems.append(
            f"第 {index} 步的工具 {action!r} 不在白名单："
            f"只允许 {', '.join(sorted(ALLOWED))}"
        )
        return None, problems

    args = item.get("args", {})
    if not isinstance(args, dict):
        problems.append(
            f"第 {index} 步的 args 必须是字典，得到 {type(args).__name__}"
        )
        return None, problems

    args = dict(args)
    args.setdefault("k", 8)
    tool_problems = validate_tool(ToolRequest(action, args))
    if tool_problems:
        problems.extend(f"第 {index} 步：{p}" for p in tool_problems)
        return None, problems
    return Step(action=action, args=args), []


__all__ = ["RulePlanner", "LLMPlanner", "parse_plan"]

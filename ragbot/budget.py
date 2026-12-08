# -*- coding: utf-8 -*-
"""任务级预算（A3）：在 validate 时就扣，不等跑完才发现超。

与 ``repair_loop.BUDGET`` 的区别：

* ``repair_loop.BUDGET`` 是**单问答内部**的回退轮数（L0=0 / L1=1 / L2=2 / L3=2），
  保留不动；
* 本模块的 ``Budget`` 是**任务级**上限：步数 / 调用数 / 秒 / 元。

记账口径（如实标注，不假装）：

* **计入**：步数（``steps``）与调用数（``calls``）——A0/A1 阶段每个工具条目
  都至少对应一次调用，cache 命中除外（不调模型，不计调用数）；
* **预留**：秒（``seconds``）与元（``yuan``）——``llm.chat_once`` 只把
  prompt/completion tokens 写进 ``data/logs/llm_usage.jsonl``（``scripts/audit_cost.py``
  负责汇总），**没有单价，也不返回本次 usage**，所以这里不自动把 token 换算成
  金额。调用方若确有单价，可显式 ``charge(yuan=...)``；否则 ``max_yuan=None``
  表示不设这一项。

纯标准库、无 IO、无模型调用；可独立单测。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

METERING_NOTE = (
    "当前按步数和调用数计；秒与元为预留口径"
    "（llm.chat_once 只把 token 写进 llm_usage.jsonl，没有单价，不自动换算金额）"
)

_COUNTED: tuple[str, ...] = ("steps", "calls")
_RESERVED: tuple[str, ...] = ("seconds", "yuan")


class BudgetExceeded(RuntimeError):
    """扣减被拒绝；``problems`` 保留可读的中文原因（可能不止一条）。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("；".join(self.problems) or "预算不足")


def _non_negative(value: Any, name: str, *, integer: bool = False) -> Any:
    if integer:
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} 必须是非负整数（不能是 bool），得到 {value!r}")
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{name} 必须是非负数，得到 {value!r}")
    return value


@dataclass
class Budget:
    """一次任务的预算：上限 + 已用量。

    上限字段在前四个（与 A3 规格一致）；后四个是已用量，便于跨步累计。
    ``max_seconds`` / ``max_yuan`` 为 ``None`` 表示未设这一项（预留口径）。
    """

    max_steps: int = 6
    max_calls: int = 6
    max_seconds: float | None = None
    max_yuan: float | None = None
    steps_used: int = 0
    calls_used: int = 0
    seconds_used: float = 0.0
    yuan_used: float = 0.0

    def __post_init__(self) -> None:
        _non_negative(self.max_steps, "max_steps", integer=True)
        _non_negative(self.max_calls, "max_calls", integer=True)
        _non_negative(self.steps_used, "steps_used", integer=True)
        _non_negative(self.calls_used, "calls_used", integer=True)
        for name in ("max_seconds", "max_yuan"):
            value = getattr(self, name)
            if value is not None:
                _non_negative(value, name)
        _non_negative(self.seconds_used, "seconds_used")
        _non_negative(self.yuan_used, "yuan_used")

    # ------------------------------------------------------------ 剩余 / 耗尽
    def remaining(self) -> dict[str, int | float | None]:
        """各口径的剩余量；未设上限的项为 ``None``。"""
        return {
            "steps": max(0, self.max_steps - self.steps_used),
            "calls": max(0, self.max_calls - self.calls_used),
            "seconds": (None if self.max_seconds is None else
                        max(0.0, self.max_seconds - self.seconds_used)),
            "yuan": (None if self.max_yuan is None else
                     max(0.0, self.max_yuan - self.yuan_used)),
        }

    @property
    def exhausted(self) -> bool:
        """是否已经耗尽（任意一项到达上限即真）。"""
        if self.steps_used >= self.max_steps or self.calls_used >= self.max_calls:
            return True
        if self.max_seconds is not None and self.seconds_used >= self.max_seconds:
            return True
        if self.max_yuan is not None and self.yuan_used >= self.max_yuan:
            return True
        return False

    @property
    def metering(self) -> dict[str, Any]:
        """记账口径说明（哪些真计、哪些预留）。"""
        return {"counted": list(_COUNTED), "reserved": list(_RESERVED),
                "note": METERING_NOTE}

    # ------------------------------------------------------------ 检查 / 扣减
    def check(self, *, steps: int = 0, calls: int = 0,
              seconds: float = 0.0, yuan: float = 0.0) -> list[str]:
        """只检查不扣减；返回可读的中文拒绝原因（空 = 够用）。

        超了哪一项就点哪一项，便于 trace 里直接看到停在哪。
        """
        _non_negative(steps, "steps", integer=True)
        _non_negative(calls, "calls", integer=True)
        _non_negative(seconds, "seconds")
        _non_negative(yuan, "yuan")

        problems: list[str] = []
        if steps and self.steps_used + steps > self.max_steps:
            problems.append(
                f"步数预算不足：需 {steps} 步，剩余 "
                f"{max(0, self.max_steps - self.steps_used)} 步"
                f"（上限 {self.max_steps}）"
            )
        if calls and self.calls_used + calls > self.max_calls:
            problems.append(
                f"调用数预算不足：需 {calls} 次，剩余 "
                f"{max(0, self.max_calls - self.calls_used)} 次"
                f"（上限 {self.max_calls}）"
            )
        if (seconds and self.max_seconds is not None
                and self.seconds_used + seconds > self.max_seconds):
            problems.append(
                f"秒数预算不足：需 {seconds:g} 秒，剩余 "
                f"{max(0.0, self.max_seconds - self.seconds_used):g} 秒"
                f"（上限 {self.max_seconds:g}）"
            )
        if (yuan and self.max_yuan is not None
                and self.yuan_used + yuan > self.max_yuan):
            problems.append(
                f"金额预算不足：需 {yuan:g} 元，剩余 "
                f"{max(0.0, self.max_yuan - self.yuan_used):g} 元"
                f"（上限 {self.max_yuan:g}）"
            )
        return problems

    def charge(self, *, steps: int = 0, calls: int = 0,
               seconds: float = 0.0, yuan: float = 0.0) -> "Budget":
        """扣减；任一项超预算抛 ``BudgetExceeded``（不产生部分扣减）。"""
        problems = self.check(steps=steps, calls=calls,
                              seconds=seconds, yuan=yuan)
        if problems:
            raise BudgetExceeded(problems)
        self.steps_used += steps
        self.calls_used += calls
        self.seconds_used += seconds
        self.yuan_used += yuan
        return self

    # ------------------------------------------------------------ 计划级
    @staticmethod
    def demand(plan: Any) -> tuple[int, int]:
        """一个计划需要多少步、多少次调用。

        cache 步骤只查本地缓存、不调模型，因此不计入调用数。
        """
        steps = getattr(plan, "steps", None)
        if not isinstance(steps, list):
            raise TypeError("预算检查需要 plan.steps 是列表")
        calls = sum(
            1 for step in steps if getattr(step, "action", "") != "cache"
        )
        return len(steps), calls

    def check_plan(self, plan: Any) -> list[str]:
        """计划级检查：在 validate 时就指出超的是哪一项。"""
        try:
            steps, calls = self.demand(plan)
        except TypeError as exc:
            return [str(exc)]
        return self.check(steps=steps, calls=calls)

    def charge_plan(self, plan: Any) -> "Budget":
        """计划通过门禁后当场扣减。"""
        steps, calls = self.demand(plan)
        return self.charge(steps=steps, calls=calls)

    # ------------------------------------------------------------ 序列化
    def as_dict(self) -> dict[str, Any]:
        """JSON 友好快照，便于进 trace 或前端。"""
        return {
            "max_steps": self.max_steps,
            "max_calls": self.max_calls,
            "max_seconds": self.max_seconds,
            "max_yuan": self.max_yuan,
            "steps_used": self.steps_used,
            "calls_used": self.calls_used,
            "seconds_used": self.seconds_used,
            "yuan_used": self.yuan_used,
            "remaining": self.remaining(),
            "exhausted": self.exhausted,
            "metering": self.metering,
        }


__all__ = ["Budget", "BudgetExceeded", "METERING_NOTE"]

# -*- coding: utf-8 -*-
"""多智能体的「官」：角色契约 + 失败归因（方案 §5.2 / §5.6）。

角色表（只做编排层，不自己调模型）：

    意图官     自然语言 -> IntentSlots     （已有 intent.py / router.py）
    检索官     槽位 + kb -> Evidence[]      （本模块 RetrieverAgent）
    抽取官     证据 + 字段 -> Cell[]        （本模块 ExtractorAgent）
    写作官     结论 + 证据 -> 文本          （本模块 WriterAgent）
    审校官     答案 + 证据 -> Verdict       （本模块 VerifierAgent）

设计约束：

1. **模块顶层零重型 import**：只用标准库 + ``.contracts``；store / retrievers /
   app / llm / chroma 一律不在导入期拉起。单测可在子进程里验证这一点。
2. **角色不自己调模型、网络或 IO**：检索、抽取、生成、审校全部由调用方在构造
   角色时以 callable 注入。
3. **与编排器同一协议**：``run(question, slots, context)`` 与
   ``orchestrator.Orchestrator`` 的 handler 协议一致，因此角色实例可以原样放进
   ``handlers={"retrieve": RetrieverAgent(...), ...}``。
4. **契约不放松**：角色校验注入 callable 的返回值类型（Evidence / Cell / str /
   Verdict），错类型立刻抛 TypeError，而不是把脏数据传到下一跳。

失败归因（§5.6）：

    slot_error        -> 意图官
    evidence_missing  -> 检索官
    cell_wrong        -> 抽取官
    answer_wrong      -> 写作官
    citation_invalid  -> 写作官（引文错）/ 审校官（该拦没拦，verifier_missed）
    unsupported_claim -> 审校官（该拒未拒 / 编造）

多个信号同时为真时按上述顺序取第一个命中；都未命中返回 ``未归因``。
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from .contracts import Cell, Evidence, IntentSlots, Verdict

# 角色名（归因结果与角色 name 用同一套字面量，避免两边写法漂移）
ROLE_INTENT = "意图官"
ROLE_RETRIEVER = "检索官"
ROLE_EXTRACTOR = "抽取官"
ROLE_WRITER = "写作官"
ROLE_VERIFIER = "审校官"
UNATTRIBUTED = "未归因"

__all__ = [
    "Agent",
    "RetrieverAgent",
    "ExtractorAgent",
    "WriterAgent",
    "VerifierAgent",
    "Diagnoser",
    "ROLE_INTENT",
    "ROLE_RETRIEVER",
    "ROLE_EXTRACTOR",
    "ROLE_WRITER",
    "ROLE_VERIFIER",
    "UNATTRIBUTED",
]


# ============================================================
# 公共校验：把注入 callable 与返回值挡在契约边界上
# ============================================================
def _require_callable(fn: Any, role: str, param: str) -> None:
    if not callable(fn):
        raise TypeError(f"{role} 的 {param} 必须是 callable，得到 {type(fn).__name__}")


def _as_typed_list(value: Any, item_type: type, role: str) -> list:
    """把 callable 的返回值收成 ``list[item_type]``；类型不对就点名。"""
    if isinstance(value, (str, bytes, bytearray)):
        raise TypeError(
            f"{role}.run 必须返回 {item_type.__name__} 列表，得到字符串"
        )
    try:
        items = list(value)
    except TypeError as exc:
        raise TypeError(
            f"{role}.run 必须返回 {item_type.__name__} 列表，"
            f"得到 {type(value).__name__}"
        ) from exc
    for index, item in enumerate(items):
        if not isinstance(item, item_type):
            raise TypeError(
                f"{role}.run 第 {index} 项必须是 {item_type.__name__}，"
                f"得到 {type(item).__name__}（契约见 contracts.py）"
            )
    return items


class Agent:
    """所有角色的公共面：一个 ``name`` + 一个 ``run``。

    子类只负责把注入的 callable 调起来并校验契约；角色本身不做任何 IO。
    """

    name: str = ""

    def run(
        self,
        question: str,
        slots: IntentSlots,
        context: Mapping[str, Any] | None = None,
    ) -> Any:
        """执行角色职责。``context`` 是此前步骤产出的只读快照。"""
        raise NotImplementedError


# ============================================================
# 四个官
# ============================================================
class RetrieverAgent(Agent):
    """检索官：槽位 -> 证据列表。

    注入签名与编排器 handler 一致：``retrieve(question, slots, context)``，
    返回值必须是 ``list[Evidence]``。
    """

    name = ROLE_RETRIEVER

    def __init__(self, retrieve: Callable[..., Any]) -> None:
        _require_callable(retrieve, self.name, "retrieve")
        self._retrieve = retrieve

    def run(
        self,
        question: str,
        slots: IntentSlots,
        context: Mapping[str, Any] | None = None,
    ) -> list[Evidence]:
        raw = self._retrieve(question, slots, context if context is not None else {})
        return _as_typed_list(raw, Evidence, self.name)


class ExtractorAgent(Agent):
    """抽取官：证据 + 字段 -> 结构化单元格。

    注入签名 ``extract(question, slots, context)``；证据从 ``context`` 里取，
    返回值必须是 ``list[Cell]``。
    """

    name = ROLE_EXTRACTOR

    def __init__(self, extract: Callable[..., Any]) -> None:
        _require_callable(extract, self.name, "extract")
        self._extract = extract

    def run(
        self,
        question: str,
        slots: IntentSlots,
        context: Mapping[str, Any] | None = None,
    ) -> list[Cell]:
        raw = self._extract(question, slots, context if context is not None else {})
        return _as_typed_list(raw, Cell, self.name)


class WriterAgent(Agent):
    """写作官：结论 + 证据 -> 答案文本。

    注入签名 ``generate(question, slots, context)``；返回值必须是 ``str``。
    """

    name = ROLE_WRITER

    def __init__(self, generate: Callable[..., Any]) -> None:
        _require_callable(generate, self.name, "generate")
        self._generate = generate

    def run(
        self,
        question: str,
        slots: IntentSlots,
        context: Mapping[str, Any] | None = None,
    ) -> str:
        raw = self._generate(question, slots, context if context is not None else {})
        if not isinstance(raw, str):
            raise TypeError(
                f"{self.name}.run 必须返回 str，得到 {type(raw).__name__}"
            )
        return raw


class VerifierAgent(Agent):
    """审校官：答案 + 证据 -> 放行结论。

    注入签名 ``verify(question, slots, context)``；返回值必须是 ``Verdict``。
    """

    name = ROLE_VERIFIER

    def __init__(self, verify: Callable[..., Any]) -> None:
        _require_callable(verify, self.name, "verify")
        self._verify = verify

    def run(
        self,
        question: str,
        slots: IntentSlots,
        context: Mapping[str, Any] | None = None,
    ) -> Verdict:
        raw = self._verify(question, slots, context if context is not None else {})
        if not isinstance(raw, Verdict):
            raise TypeError(
                f"{self.name}.run 必须返回 Verdict，得到 {type(raw).__name__}"
            )
        return raw


# ============================================================
# 失败归因：从信号到具体角色
# ============================================================
class Diagnoser:
    """按方案 §5.6 把失败信号归到具体角色。

    信号是 ``dict``，键为 ``slot_error`` / ``evidence_missing`` / ``cell_wrong``
    / ``answer_wrong`` / ``citation_invalid`` / ``verifier_missed`` /
    ``unsupported_claim``，值为真即视为命中（按 Python 真值判断）。
    规则顺序即优先级，先命中先返回。
    """

    def attribute(self, signals: Mapping[str, Any]) -> str:
        if not isinstance(signals, Mapping):
            raise TypeError(f"signals 必须是 mapping，得到 {type(signals).__name__}")

        if signals.get("slot_error"):
            return ROLE_INTENT
        if signals.get("evidence_missing"):
            return ROLE_RETRIEVER
        if signals.get("cell_wrong"):
            return ROLE_EXTRACTOR
        if signals.get("answer_wrong"):
            return ROLE_WRITER
        if signals.get("citation_invalid"):
            # 引文本身错是写作官；审校官没拦住才是审校官。
            return ROLE_VERIFIER if signals.get("verifier_missed") else ROLE_WRITER
        if signals.get("unsupported_claim"):
            return ROLE_VERIFIER
        return UNATTRIBUTED

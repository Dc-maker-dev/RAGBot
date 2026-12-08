# -*- coding: utf-8 -*-
"""多智能体之间的数据契约（T1）。

这些 dataclass 是「官」与「官」之间传的东西，不是自由文本：

    IntentSlots   意图官 → 编排
    Evidence       检索官 → 抽取官 / 写作官
    Cell           抽取官 → 写作官 / 审校官
    Verdict        审校官 → 编排

设计约束：

1. **零运行时 import**：本模块不 import 其它 ragbot 模块，单测和外部 agent 可以
   独立 import，不会拉起一整条 import 链。
2. **与现有内部类型对齐**：Evidence 对齐 `retrievers.Hit`，Cell 对齐
   `compare.CompareCell`；`from_hit` / `from_compare_cell` 让集成是机械的，
   不用重写一遍字段映射。对齐的写法是鸭子类型，运行时不依赖那些模块。
3. **纯数据、JSON 友好**：全部字段可序列化，便于 trace 留存与缓存。

规格出处：`汇报材料/1120/02_方案与设计/汇报材料/1120/02_方案与设计/00_下一阶段方案_多智能体与多类型文档底座.md` §2 / §5.2。
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 仅用于类型提示，运行时不会真正 import
    from .compare import CompareCell
    from .retrievers import Hit

# 意图枚举（窄才可测）
INTENTS: tuple[str, ...] = (
    "single_qa",     # 单事实问答
    "compare",       # 跨地区 / 跨主体对比
    "timeline",      # 历年 / 趋势
    "version_diff",  # 双版并列（2025 vs 2026）
    "verbatim",      # 逐字引用
    "absent_check",  # 问「有没有 / 是否规定」
    "summarize",     # 概括
    "chat",          # 闲聊 / 超范围
)

# 审校官判定的四个层（对应项目里的「三层归因」落点）
VERDICT_LAYERS: tuple[str, ...] = (
    "citation",     # 引用是否真的在片段里
    "fact_unit",    # 事实单元是否命中金标
    "refusal",      # 该拒答的是否拒答 / 该答的是否假拒答
    "alignment",    # 答案与证据是否对齐（有证据却没用）
)

# 抽取官单元格的状态（对齐 compare.CompareCell.evidence_status 的口径）
CELL_STATUSES: tuple[str, ...] = ("supported", "derived", "absent", "ambiguous")


@dataclass
class Target:
    """一个检索主体（通常是地区；也可扩展为年份 / 字段维度）。"""
    region: str = ""
    year: int | None = None
    source: str = ""   # 这个槽位是谁判的：rule | llm | memory | user


@dataclass
class IntentSlots:
    """意图官输出：把自然语言变成结构化槽位。

    `source` 允许用「+」拼接，如 `rule+memory`，表示多个来源共同给出。
    """
    intent: str = "single_qa"
    targets: list[Target] = dc_field(default_factory=list)
    field: str = ""                 # 所问字段：学历要求 / 报名时间 / 申论时限 …
    attr: str = ""                  # 口径：一般报考者 / 应届 / 定向 …
    implicit_ref: str = ""          # 指代：如「上一轮的上海」
    confidence: float = 0.0
    source: str = ""                # rule | llm | memory | user（可 + 拼接）
    needs_clarify: bool = False     # 都不确定时置真，附一句澄清问法
    clarify_question: str = ""


@dataclass
class Evidence:
    """检索官产出的一条证据（对齐 `retrievers.Hit` 的字段名）。"""
    text: str = ""
    source: str = ""       # 文件名，如「大纲_广东2026.txt」
    section: str = ""      # 条款位置，如「三、报考条件」
    score: float = 0.0
    score_label: str = ""  # 分数含义必须标：距离越小越好 / BM25 分越大越好
    rank: int = 0          # 第几名，从 1 开始
    id: str = ""           # chunk_id，RRF 融合靠它去重
    region: str = ""
    year: int = 0
    doc_type: str = ""     # 公告 / 大纲
    authority: str = ""    # 发布机构
    source_url: str = ""   # 政府原始网页（点击溯源）
    parent_id: str = ""
    kb_id: str = ""        # 这条证据来自哪个库（多库检索时依据面板要显示库名）

    @classmethod
    def from_hit(cls, hit: Hit) -> "Evidence":
        """从检索层的 `Hit` 机械转换（鸭子类型，运行时不依赖 retrievers）。"""
        return cls(
            text=hit.text, source=hit.source, section=hit.section,
            score=hit.score, score_label=hit.score_label, rank=hit.rank,
            id=hit.id, region=hit.region, year=hit.year,
            doc_type=hit.doc_type, authority=hit.authority,
            source_url=hit.source_url, parent_id=hit.parent_id,
            kb_id=getattr(hit, "kb_id", "") or "",
        )


@dataclass
class Cell:
    """抽取官产出的一个单元格（对齐 `compare.CompareCell`）。

    `candidates` 是关键字段：同一份公告里有多处同字段值时，**不硬选**，
    把候选都摆出来（方案 §3.2「不唯一就摆出来」），而不是静默选错。
    """
    region: str = ""
    field: str = ""                # CompareCell.dimension 的别名，更直白
    value: str | None = None
    unit: str | None = None
    numeric_value: float | None = None
    candidates: list[str] = dc_field(default_factory=list)
    evidence_span: tuple[int, int] = (0, 0)  # 值在原文里的起止（未实现时留空）
    status: str = "supported"      # supported | derived | absent | ambiguous
    source_ids: tuple[str, ...] = ()

    @classmethod
    def from_compare_cell(cls, cell: CompareCell) -> "Cell":
        """从对比层的 `CompareCell` 机械转换（鸭子类型，运行时不依赖 compare）。"""
        return cls(
            region=cell.region, field=cell.dimension,
            value=cell.value, unit=cell.unit, numeric_value=cell.numeric_value,
            candidates=[], evidence_span=(0, 0),
            status=cell.evidence_status, source_ids=cell.source_ids,
        )


@dataclass
class Verdict:
    """审校官输出：答案能不能放行。

    `layer` 是失败定位的关键——延续项目「先定位是谁的错，再谈怎么修」。
    """
    ok: bool = False
    layer: str = ""                 # citation | fact_unit | refusal | alignment
    reasons: list[str] = dc_field(default_factory=list)


@dataclass
class Step:
    """计划里的一步：调用哪个工具、带什么参数。

    **纯数据**：这里不校验 action 是否存在、args 是否合法——校验是
    ``orchestrator.Orchestrator.validate`` 的职责。这样坏计划可以被构造出来，
    再被门禁逐条拒绝，而不是在构造时就抛异常。
    """
    action: str                    # 必须是 REGISTRY 里的名字（由门禁检查）
    args: dict = dc_field(default_factory=dict)


@dataclass
class Plan:
    """一次任务计划：步骤 + 为什么这么排 + 什么算做完。

    `success` 是**可验证的验收条件**，不能为空；没有验收条件的计划由门禁拒绝。
    """
    steps: list[Step] = dc_field(default_factory=list)
    reason: str = ""
    success: str = ""


__all__ = [
    "INTENTS", "VERDICT_LAYERS", "CELL_STATUSES",
    "Target", "IntentSlots", "Evidence", "Cell", "Verdict",
    "Step", "Plan",
]

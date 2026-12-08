# -*- coding: utf-8 -*-
"""工具注册表（A0）：一份清单，不是执行器。

A0 的目标是把「编排器里写死的 handler」变成「注册表里可查的条目」，
为 A1 的 Plan 提议、A2 的循环和将来的外部扩展留座位。**这一步不改变行为**：

* 注册表里只有 ``ToolSpec``（静态描述），没有可调用对象；
* 模型仍然不能调用工具；
* 真正的执行入口仍是 ``flow.build_default_handlers`` 与 ``flow.answer``。

``tool_request.ALLOWED`` 也由本模块生成——白名单与注册表不再两套，
避免出现「注册表里有、白名单里漏了」或反过来的漂移。

设计约束（与 ``contracts.py`` / ``agents.py`` 相同的口径）：

1. 模块顶层零重型 import：只依赖标准库与 ``.agents`` 的角色名常量；
2. 纯数据、JSON 友好：``describe()`` 可直接给前端和 planner 用；
3. 注册重名立刻报错，不静默覆盖。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .agents import ROLE_EXTRACTOR, ROLE_RETRIEVER, ROLE_VERIFIER, ROLE_WRITER

# 成本口径：free 不花钱 / llm 调一次模型 / io 读本地库或文件。
COSTS: tuple[str, ...] = ("free", "llm", "io")

# 风险口径：0 只读 / 1 写本地 / 2 写外部（A0 阶段全部是 0）。
DANGER_LEVELS: tuple[int, ...] = (0, 1, 2)

# 编排层角色（四官之外，cache 由编排直接探测）。
ROLE_ORCHESTRATOR = "编排"


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的静态描述。"""

    name: str
    args: dict[str, type]
    returns: str
    cost: str
    idempotent: bool
    danger: int
    description: str
    roles: tuple[str, ...] = ()
    exposed: bool = False   # 是否允许模型在工具请求里点名（A0 只有 retrieve）

    def __post_init__(self) -> None:
        if (not isinstance(self.name, str) or not self.name.isidentifier()
                or self.name != self.name.strip() or self.name.lower() != self.name):
            raise ValueError(
                f"工具名必须是全小写的合法标识符，得到 {self.name!r}"
            )
        if not isinstance(self.args, dict):
            raise TypeError(f"工具 {self.name!r} 的 args 必须是 dict")
        for arg_name, arg_type in self.args.items():
            if not isinstance(arg_name, str) or not arg_name.isidentifier():
                raise ValueError(f"工具 {self.name!r} 的参数名不合法：{arg_name!r}")
            if not isinstance(arg_type, type):
                raise TypeError(
                    f"工具 {self.name!r} 的参数 {arg_name!r} 必须是类型对象，"
                    f"得到 {type(arg_type).__name__}"
                )
        if not isinstance(self.returns, str) or not self.returns.strip():
            raise ValueError(f"工具 {self.name!r} 的 returns 不能为空")
        if self.cost not in COSTS:
            raise ValueError(f"工具 {self.name!r} 的 cost 必须是 {COSTS}，得到 {self.cost!r}")
        if not isinstance(self.idempotent, bool):
            raise TypeError(f"工具 {self.name!r} 的 idempotent 必须是 bool")
        if type(self.danger) is not int or self.danger not in DANGER_LEVELS:
            raise ValueError(
                f"工具 {self.name!r} 的 danger 必须是 {DANGER_LEVELS} 之一，"
                f"得到 {self.danger!r}"
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError(f"工具 {self.name!r} 的 description 不能为空")
        if not isinstance(self.roles, tuple) or any(
            not isinstance(role, str) or not role for role in self.roles
        ):
            raise TypeError(f"工具 {self.name!r} 的 roles 必须是字符串元组")
        if not isinstance(self.exposed, bool):
            raise TypeError(f"工具 {self.name!r} 的 exposed 必须是 bool")

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好的一份描述（类型名转成字符串）。"""
        return {
            "name": self.name,
            "args": {key: value.__name__ for key, value in self.args.items()},
            "returns": self.returns,
            "cost": self.cost,
            "idempotent": self.idempotent,
            "danger": self.danger,
            "roles": list(self.roles),
            "exposed": self.exposed,
            "description": self.description,
        }


REGISTRY: dict[str, ToolSpec] = {}


def _register(spec: ToolSpec) -> None:
    if not isinstance(spec, ToolSpec):
        raise TypeError(f"注册的必须是 ToolSpec，得到 {type(spec).__name__}")
    if spec.name in REGISTRY:
        old = REGISTRY[spec.name]
        raise ValueError(
            f"工具 {spec.name!r} 已经注册过，拒绝重名覆盖"
            f"（旧条目：{old.description!r}；新条目：{spec.description!r}）"
        )
    REGISTRY[spec.name] = spec


def tool(spec: ToolSpec):
    """注册一个工具；重名立刻抛 ``ValueError`` 并说明冲突双方。

    两种用法等价，注册都发生在 ``tool(spec)`` 被调用的那一刻：

        tool(ToolSpec(...))          # 直接注册

        @tool(ToolSpec(...))         # 装饰器形态；函数原样返回，不做包装
        def some_handler(...): ...
    """
    _register(spec)

    def _decorator(fn):
        return fn

    return _decorator


def describe() -> list[dict[str, Any]]:
    """完整工具清单（按名称排序），给前端与 planner 共用。"""
    return [REGISTRY[name].to_dict() for name in sorted(REGISTRY)]


# ---------------------------------------------------------------------------
# 内置工具：与 flow.py / agents.py 的现有 handler 一一对应（只是清单）
# ---------------------------------------------------------------------------
tool(ToolSpec(
    name="cache",
    args={"question": str},
    returns="Any | None",
    cost="free",
    idempotent=True,
    danger=0,
    description="按问题（及用户分区）查答案缓存；命中返回既有答案，未命中返回 None。",
    roles=(ROLE_ORCHESTRATOR,),
))

tool(ToolSpec(
    name="retrieve",
    args={"query": str, "k": int},
    returns="Evidence",
    cost="io",
    idempotent=True,
    danger=0,
    description="按检索词在知识库内做混合检索并重排，返回带出处的证据列表。",
    roles=(ROLE_RETRIEVER,),
    exposed=True,   # 唯一允许模型在工具请求里点名的工具（沿用旧白名单）
))

tool(ToolSpec(
    name="extract",
    args={"question": str, "field": str},
    returns="Cell",
    cost="llm",
    idempotent=True,
    danger=0,
    description="按地区和所问字段从证据里抽取结构化单元格；多值时摆出候选，不硬选。",
    roles=(ROLE_EXTRACTOR,),
))

tool(ToolSpec(
    name="generate",
    args={"question": str},
    returns="str",
    cost="llm",
    idempotent=False,
    danger=0,
    description="根据问题与证据写出答案文本；同一输入不保证逐字一致。",
    roles=(ROLE_WRITER,),
))

tool(ToolSpec(
    name="verify",
    args={"question": str},
    returns="Verdict",
    cost="free",
    idempotent=True,
    danger=0,
    description="确定性审校：判断答案能否放行，并把失败定位到 citation/fact_unit/refusal/alignment。",
    roles=(ROLE_VERIFIER,),
))

tool(ToolSpec(
    name="table_query",
    args={"question": str, "kb_id": str},
    returns="str",
    cost="io",
    idempotent=True,
    danger=0,
    description="表格库的受限 pandas 聚合查询；只读源 CSV，不写回。",
    roles=(ROLE_RETRIEVER,),
))


# ---------------------------------------------------------------------------
# 旧白名单由注册表生成：仍只有 retrieve，参数仍是 {query: str, k: int}
# ---------------------------------------------------------------------------
def allowed_from_registry() -> dict[str, dict[str, type]]:
    """模型可点名的工具 → 参数类型。只有 ``exposed=True`` 的条目会进来。"""
    return {
        name: dict(spec.args)
        for name, spec in REGISTRY.items()
        if spec.exposed
    }


ALLOWED: dict[str, dict[str, type]] = allowed_from_registry()

__all__ = [
    "COSTS",
    "DANGER_LEVELS",
    "REGISTRY",
    "ROLE_ORCHESTRATOR",
    "ToolSpec",
    "ALLOWED",
    "allowed_from_registry",
    "describe",
    "tool",
]

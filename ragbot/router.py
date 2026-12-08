"""规则优先的问题路由与检索范围门禁。

这里只解析用户明确写出的地区、年份和考试层级，不回答问题，也不让 LLM
猜测关键范围。解析结果会与侧边栏显式选择合并；两者冲突时必须提示用户，
不能悄悄选择其中一个。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


# 从长名称到界面/元数据使用的短名称。按长度匹配并去重，避免“内蒙古自治区”
# 又被“内蒙古”重复命中。
REGION_ALIASES = {
    "内蒙古自治区": "内蒙古",
    "广西壮族自治区": "广西",
    "西藏自治区": "西藏",
    "宁夏回族自治区": "宁夏",
    "新疆维吾尔自治区": "新疆",
    "黑龙江省": "黑龙江",
    "北京市": "北京",
    "天津市": "天津",
    "上海市": "上海",
    "重庆市": "重庆",
    "河北省": "河北",
    "山西省": "山西",
    "辽宁省": "辽宁",
    "吉林省": "吉林",
    "江苏省": "江苏",
    "浙江省": "浙江",
    "安徽省": "安徽",
    "福建省": "福建",
    "江西省": "江西",
    "山东省": "山东",
    "河南省": "河南",
    "湖北省": "湖北",
    "湖南省": "湖南",
    "广东省": "广东",
    "海南省": "海南",
    "四川省": "四川",
    "贵州省": "贵州",
    "云南省": "云南",
    "陕西省": "陕西",
    "甘肃省": "甘肃",
    "青海省": "青海",
    "台湾省": "台湾",
    "香港特别行政区": "香港",
    "澳门特别行政区": "澳门",
}

# 同时接受日常短写法。dict 保持插入顺序，输出顺序仍以问题中的位置为准。
for _canonical in list(REGION_ALIASES.values()):
    REGION_ALIASES.setdefault(_canonical, _canonical)

NATIONAL_MARKERS = (
    "中央机关及其直属机构",
    "国家公务员考试",
    "国家公务员",
    "中央机关",
    "国考",
)
COMPARE_MARKERS = ("对比", "比较", "差异", "区别", "分别", "各自")
TIMELINE_MARKERS = ("历年", "逐年", "近几年", "这几年", "变化", "趋势")


@dataclass(frozen=True)
class RouteResult:
    """从问题文本中确定性解析出的路由信息。"""

    intent: str
    regions: tuple[str, ...]
    years: tuple[int, ...]
    exam_level: str
    unsupported_subjects: tuple[str, ...] = ()

    @property
    def need_compare(self) -> bool:
        return self.intent in {"compare", "timeline"}


@dataclass(frozen=True)
class ScopeResolution:
    """问题约束和侧边栏设置合并后的实际检索范围。"""

    region: str | None
    year: int | None
    year_min: int | None
    blocked_reason: str | None = None
    notices: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        return self.blocked_reason is not None


def _ordered_mentions(text: str, aliases: dict[str, str]) -> tuple[str, ...]:
    matches: list[tuple[int, int, str]] = []
    for alias, canonical in aliases.items():
        pos = text.find(alias)
        if pos >= 0:
            matches.append((pos, -len(alias), canonical))

    out: list[str] = []
    for _, _, canonical in sorted(matches):
        if canonical not in out:
            out.append(canonical)
    return tuple(out)


def route_question(question: str, available_regions: Iterable[str]) -> RouteResult:
    """解析问题里的显式范围，并标出知识库不支持的主体。"""
    text = question.strip()
    known = set(available_regions)
    regions = list(_ordered_mentions(text, REGION_ALIASES))

    is_national = any(marker in text for marker in NATIONAL_MARKERS)
    if is_national:
        # “国考和广东省考的区别”需要保留两个主体，顺序按问题中的首次位置。
        national_pos = min(text.find(m) for m in NATIONAL_MARKERS if m in text)
        regional_positions = [
            (text.find(r), r) for r in regions if text.find(r) >= 0
        ]
        merged = regional_positions + [(national_pos, "国考")]
        regions = []
        for _, region in sorted(merged):
            if region not in regions:
                regions.append(region)

    years = tuple(dict.fromkeys(int(y) for y in re.findall(r"20\d{2}", text)))

    if "例题" in text and any(word in text for word in ("考纲", "条款", "模块")):
        intent = "exam_probe"
    elif len(years) >= 2 or any(word in text for word in TIMELINE_MARKERS):
        intent = "timeline"
    elif len(regions) >= 2 or any(word in text for word in COMPARE_MARKERS):
        intent = "compare"
    else:
        intent = "single_qa"

    exam_level = "国考" if is_national else (
        "省考" if regions or "省考" in text else "未知"
    )
    unsupported = tuple(r for r in regions if r not in known)

    return RouteResult(
        intent=intent,
        regions=tuple(regions),
        years=years,
        exam_level=exam_level,
        unsupported_subjects=unsupported,
    )


def resolve_scope(
    route: RouteResult,
    *,
    selected_region: str | None,
    selected_year: int | None,
    selected_year_min: int | None,
    available_regions: Iterable[str],
) -> ScopeResolution:
    """合并问题和侧边栏范围；任何关键冲突都返回明确阻断原因。"""
    available = tuple(available_regions)
    if route.unsupported_subjects:
        missing = "、".join(route.unsupported_subjects)
        known = "、".join(available) or "无"
        return ScopeResolution(
            region=None,
            year=None,
            year_min=None,
            blocked_reason=f"当前知识库未收录“{missing}”资料，无法可靠回答。已收录地区：{known}。",
        )

    query_regions = tuple(r for r in route.regions if r != "国考")
    if len(query_regions) > 1 and selected_region:
        return ScopeResolution(
            region=None,
            year=None,
            year_min=None,
            blocked_reason=(
                f"问题包含多个地区（{'、'.join(query_regions)}），但侧边栏限定为“{selected_region}”。"
                "请将地区改为“全部”后再比较。"
            ),
        )

    if len(query_regions) == 1 and selected_region and query_regions[0] != selected_region:
        return ScopeResolution(
            region=None,
            year=None,
            year_min=None,
            blocked_reason=(
                f"问题中的地区“{query_regions[0]}”与侧边栏“{selected_region}”冲突，"
                "请统一检索范围后重试。"
            ),
        )

    if len(route.years) > 1 and selected_year:
        return ScopeResolution(
            region=None,
            year=None,
            year_min=None,
            blocked_reason=(
                f"问题包含多个年度（{'、'.join(map(str, route.years))}），"
                f"但侧边栏精确限定为“{selected_year}”。请取消精确年度后重试。"
            ),
        )

    if len(route.years) == 1 and selected_year and route.years[0] != selected_year:
        return ScopeResolution(
            region=None,
            year=None,
            year_min=None,
            blocked_reason=(
                f"问题中的年度“{route.years[0]}”与侧边栏“{selected_year}”冲突，"
                "请统一检索范围后重试。"
            ),
        )

    notices: list[str] = []
    region = selected_region
    if len(query_regions) == 1 and not selected_region:
        region = query_regions[0]
        notices.append(f"已按问题自动限定地区为 {region}")

    year = selected_year
    year_min = selected_year_min
    if len(route.years) == 1 and not selected_year:
        year = route.years[0]
        year_min = None
        notices.append(f"已按问题自动精确限定为 {year} 年")

    return ScopeResolution(
        region=region,
        year=year,
        year_min=year_min,
        notices=tuple(notices),
    )

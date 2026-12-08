# -*- coding: utf-8 -*-
"""表格库的「结构化查询」入口：把 page 上的表格题接到 table_agent。

背景（2026-11-24 查证）：
    `ragbot/table_agent.py` 早就写好了 8 种受限聚合，但**只被实验脚本调用**，
    产品主链路（flow / app）根本没有 import 它——也就是说，
    现在产品里的表格题其实是走普通 RAG 在 row 切片上答的。
    这就是为什么"表格不是 RAG"这句话在评测里成立、在产品里不成立。

要真接上，需要三样：
    1. 原始 CSV 放回库目录（`_source/*.csv` 或 kb_meta.table_csv）；
    2. 从 CSV 表头生成 schema（列名 → 别名）；
    3. 路由按 profile=tabular 走这里，失败再回退 RAG。

现在实现第 1、2 步和「没有 CSV 就明确返回 None」；路由接入默认关（RAGBOT_TABLE_AGENT=1）。
"""
from __future__ import annotations

import re
from pathlib import Path


def csv_for(kb_id: str) -> Path | None:
    """找到这个表格库对应的原始 CSV；没有就返回 None（不猜）。"""
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if not meta:
        return None
    kb_dir = Path(meta.path)
    named = getattr(meta, "table_csv", "") or ""
    if named:
        path = kb_dir / named
        return path if path.exists() else None
    src = kb_dir / "_source"
    if src.is_dir():
        for path in sorted(src.glob("*.csv")):
            return path
    for path in sorted(kb_dir.glob("*.csv")):
        return path
    return None


# 常见列名 → 中文别名（table_agent.parse 靠别名认列）
_ALIASES = {
    "location_name": ["地区", "国家", "地域", "城市", "地区名称"],
    "year_id": ["年", "年度", "年份"],
    "mean_value": ["值", "均值", "平均", "平均值", "sdi"],
    "lower_value": ["下限", "下界"],
    "upper_value": ["上限", "上界"],
}


def build_schema(csv_path: Path) -> dict:
    """表头 → schema（已知列名给一组别名，其它留空）。"""
    import pandas as pd

    frame = pd.read_csv(csv_path, nrows=0)
    return {str(col): list(_ALIASES.get(str(col).lower(), [])) for col in frame.columns}


_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


_PAIR_COLUMNS = {"SDI下限": "下限", "SDI上限": "上限",
                 "sdi下限": "下限", "sdi上限": "上限"}


def normalize_question(question: str) -> str:
    """把「均值」「前三」「SDI下限」和中文地名换成解析器认得的写法（不改原问题）。"""
    text = question or ""
    text = text.replace("均值", "平均")
    for cn, num in _CN_NUM.items():
        text = text.replace(f"前{cn}", f"前{num}")
    for pair, short in _PAIR_COLUMNS.items():
        text = text.replace(pair, short)
    # 中文地名 → CSV 里的准确英文名：直接查「美国」会查不到 United States of America。
    # 两侧补空格：否则「中国SDI」会粘成 "ChinaSDI"，英文词边界就没了。
    for cn, en in sorted(load_aliases().items(), key=lambda kv: -len(kv[0])):
        text = text.replace(cn, f" {en} ")
    return re.sub(r"[ 	]+", " ", text).strip()


import json as _json

ALIAS_FILE = Path(__file__).resolve().parent.parent / "data" / "tables" / "location_aliases.json"


def load_aliases() -> dict:
    try:
        return _json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def diff_answer(csv_path: Path, question: str, aliases: dict | None = None) -> dict | None:
    """「中国和印度的SDI相差多少」这类：两个实体的同指标做差（C9 的 diff）。

    中文地名 → CSV 里的英文名靠 `data/tables/location_aliases.json` 映射；
    对不上就返回 None，交给普通解析（不硬猜）。
    """
    import re as _re

    import pandas as pd

    aliases = aliases if aliases is not None else load_aliases()
    found = [(cn, en) for cn, en in aliases.items() if cn in (question or "")]
    if len(found) < 2:
        return None
    years = _re.findall(r"20\d{2}", question or "")
    frame = pd.read_csv(csv_path, usecols=["location_name", "year_id", "mean_value"])
    if years:
        frame = frame[frame["year_id"] == int(years[0])]
    values = []
    for cn, en in found[:2]:
        subset = frame[frame["location_name"] == en]
        if subset.empty:
            return None
        values.append((cn, float(subset["mean_value"].mean())))
    (a_cn, a_v), (b_cn, b_v) = values
    diff = abs(a_v - b_v)
    return {"answer": (f"{a_cn}：{a_v:.4f}；{b_cn}：{b_v:.4f}；两者相差 {diff:.4f}。"),
            "agg": "diff", "value": round(diff, 6),
            "csv": str(csv_path), "unverified": False}


# IHME 的 location_id：≤440 是国家与区域汇总，≥482 是州/省/区县。
# 「SDI 最高的国家」不按这个卡，会答成伦敦的肯辛顿-切尔西区。
MAX_COUNTRY_ID = 440

_RANK_RE = re.compile(
    r"(最高|最低)的?\s*([0-9]+|[一二三四五六七八九十])?\s*(?:个|名)?\s*(国家|地区|城市)")
_DEF_RE = re.compile(r"是什么意思|什么意思|指什么|是什么")
_YEAR_RE = re.compile(r"(?<!\d)20\d{2}(?!\d)")


def _cn_number(text: str) -> int | None:
    if not text:
        return None
    if text.isdigit():
        return int(text)
    return _CN_NUM.get(text)


def rank_answer(csv_path: Path, question: str) -> dict | None:
    """「2021年SDI最高的5个国家」这类排序题：直接排序取前 N。

    走这里而不是通用解析，是因为通用解析只认「前5」，且不区分国家与州/区县；
    「最高的国家」若按全表取最大值，会答成伦敦的一个区。
    """
    import pandas as pd

    match = _RANK_RE.search(question or "")
    if not match:
        return None
    years = _YEAR_RE.findall(question or "")
    if len(years) != 1:
        return None                       # 没写年度或写了多个：不猜
    top_n = _cn_number(match.group(2)) or 1
    descending = match.group(1) == "最高"
    frame = pd.read_csv(csv_path, usecols=["location_id", "location_name",
                                           "year_id", "mean_value"])
    frame = frame[frame["year_id"] == int(years[0])]
    if match.group(3) == "国家":
        frame = frame[frame["location_id"] <= MAX_COUNTRY_ID]
    if frame.empty:
        return None
    frame = frame.sort_values("mean_value", ascending=not descending).head(top_n)
    rows = frame.to_dict(orient="records")
    label = "最高" if descending else "最低"
    unit = match.group(3) or "地区"
    if top_n == 1:
        row = rows[0]
        answer = (f"{years[0]}年SDI{label}的{unit}是 {row['location_name']}"
                  f"（{float(row['mean_value']):.4f}）。")
    else:
        parts = [f"{index}. {row['location_name']} {float(row['mean_value']):.4f}"
                 for index, row in enumerate(rows, 1)]
        answer = f"{years[0]}年SDI{label}的{top_n}个{unit}：" + "；".join(parts) + "。"
    return {"answer": answer,
            "agg": "topk" if top_n > 1 else ("max" if descending else "min"),
            "value": rows[0]["mean_value"] if top_n == 1
            else [row["mean_value"] for row in rows],
            "rows_used": rows, "csv": str(csv_path), "unverified": False}


def answer_table(kb_id: str, question: str) -> dict | None:
    """能答就返回 {"answer", "rows", "csv"}；没有 CSV 或解析失败返回 None。"""
    csv_path = csv_for(kb_id)
    if csv_path is None:
        return None
    from . import table_agent

    text = question or ""
    if "差" in text:
        got = diff_answer(csv_path, text)
        if got:
            return got

    ranked = rank_answer(csv_path, normalize_question(text))
    if ranked:
        return ranked

    # 「SDI 是什么意思」是定义题，不是查值题：没有年度也没有具体地区就交给 RAG。
    if (_DEF_RE.search(text) and not _YEAR_RE.search(text)
            and not any(cn in text for cn in load_aliases())):
        return None

    try:
        schema = build_schema(csv_path)
        query = table_agent.parse(normalize_question(text), schema)
        result = table_agent.execute(csv_path, query)
    except Exception:                                            # noqa: BLE001
        return None
    value = getattr(result, "value", None)
    if value is None:
        return None
    agg = getattr(result, "agg", "")
    rows = getattr(result, "rows_used", None) or []
    if agg == "diff" and getattr(query, "compare", None):
        column, pair = next(iter(query.compare.items()))
        first, second = pair
        head = f"{column}："
        if column == "year_id" or "年" in column:
            first, second, head = f"{first}年", f"{second}年", ""
        delta = float(value)
        if getattr(query, "absolute", False):
            answer = f"{head}{first} 与 {second} 相差 {abs(delta):.4f}。"
        else:
            direction = "提高" if delta >= 0 else "降低"
            answer = f"{head}{first} → {second}：{direction} {abs(delta):.4f}。"
        return {"answer": answer, "value": value, "agg": agg,
                "rows_used": rows, "csv": str(csv_path), "unverified": False}
    if isinstance(value, list):            # 分组 max/min：值是若干行，不是标量
        parts = [str(row.get("location_name", row)) if isinstance(row, dict) else str(row)
                 for row in value[:10]]
        answer = "；".join(parts) + "。"
        return {"answer": answer, "value": value, "agg": agg,
                "rows_used": rows, "csv": str(csv_path), "unverified": False}
    try:
        shown = f"{float(value):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        shown = str(value)
    source = ""
    if agg == "topk" and rows:
        parts = []
        for index, row in enumerate(rows[:5], 1):
            parts.append(f"第{index}：{row.get('location_name', '')} "
                         f"{row.get('mean_value', '')}")
        answer = "；".join(parts) + "。"
    else:
        rows = rows[:1]
        if rows and agg != "count":        # 计数题的「数据」行没有意义
            row = rows[0]
            source = (f"《{row.get('covariate_name_short', '')}》· "
                      f"{row.get('location_name', '')} · {row.get('year_id', '')}")
        answer = f"{shown}（{agg}）。" + (f"数据：{source}。" if source else "")
    return {"answer": answer, "value": value, "agg": agg,
            "rows_used": rows, "csv": str(csv_path), "unverified": False}


__all__ = ["csv_for", "build_schema", "normalize_question", "diff_answer",
           "rank_answer", "answer_table"]

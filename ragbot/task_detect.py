# -*- coding: utf-8 -*-
"""判断一句话是「一个问题」还是「一个任务」。

为什么要这一层（2026-12-06）：

以前界面上有个「任务模式」开关，要用户自己记得点——产品上说不通：
用户说的是「把三个省两年的报名时间列个表」，他不知道自己该勾什么。

这里的判断**只用规则**，不调模型：
- 认错了的代价是把一句普通问题送进多步循环，慢一点、贵一点，答案还是对的；
- 用模型判断会多一次调用（首字更慢），而且判断结果不稳定。

所以规则宁可宽一点，但要有明确的触发词。
"""
from __future__ import annotations

# 明确的「要一份结果」：列表、汇总、统计
LIST_WORDS = (
    "列个表", "列一个表", "列成表", "列出来", "列表", "表格", "清单",
    "汇总", "统计", "整理成", "做成表", "出一张表",
)

# 跨对象汇总：两个以上对象 + 一个汇总动作，才像任务
COMPARE_WORDS = ("对比", "比较", "分别", "各自", "逐个", "逐年")

# 多步才需要的东西
RANGE_WORDS = ("这几个库", "这三个库", "两个库", "多个库", "跨库", "全部地区", "各省", "各地区", "近三年", "近几年")

_MIN_STEPS = 0.0


def detect(question: str) -> dict:
    """返回 {"is_task": bool, "reason": str}。"""
    text = (question or "").strip()
    if not text:
        return {"is_task": False, "reason": ""}

    lists = [word for word in LIST_WORDS if word in text]
    compares = [word for word in COMPARE_WORDS if word in text]
    ranges = [word for word in RANGE_WORDS if word in text]

    if lists:
        return {"is_task": True, "reason": f"要一份整理好的结果：{'、'.join(lists[:2])}"}
    if ranges and compares:
        return {"is_task": True, "reason": f"跨对象汇总：{'、'.join((ranges + compares)[:2])}"}
    # 单纯的「对比/分别」不送进多步循环：它本来就是一次对比回答（还要出表），
    # 走进任务循环反而更慢、还容易丢掉表格（12-07 实测）。
    return {"is_task": False, "reason": ""}

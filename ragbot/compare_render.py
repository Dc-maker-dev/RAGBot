"""已验收 N1b 确定性结论；只读取同一个 CompareResult。"""
import re
from datetime import date
import unicodedata

DIRECTION_WORDS = ("更长", "更短", "更高", "更低", "更多", "更少", "更大", "更小")
EQUALITY_WORDS = ("一样", "相同", "一致", "相等", "同一天")


def _single_date(value):
    """读取单日或明确闭区间；区间只继承右端缺省年份，不推断题目年度。"""
    text = (unicodedata.normalize('NFKC', str(value or '')).replace('∶', ':')
            .replace('︰', ':').replace('**', ''))
    # 24:00 是政策文本里常见的「当日截止」写法（如「至1月13日24:00」）；
    # 不放行它，带时刻的日期会被整条读不出来，等同结论就丢了。
    clock = (r'(?:(?:[01]?\d|2[0-4])(?::|\.\.)[0-5]\d(?!\d)|'
             r'(?:[01]?\d|2[0-4])时(?:[0-5]?\d分?)?(?!\d))')
    pattern = (r'(?<![\d年.])(?:'
               r'(?P<y>\d{4})年\s*(?P<m>\d{1,2})月\s*(?P<d>\d{1,2})日|'
               r'(?P<ny>\d{4})(?P<sep>[.\-])(?P<nm>\d{1,2})(?P=sep)(?P<nd>\d{1,2})|'
               r'(?P<mo>\d{1,2})月\s*(?P<da>\d{1,2})日)'
               r'(?:(?!\d)|(?=' + clock + r'))')
    candidates = []
    for match in re.finditer(pattern, text):
        if match.start() and text[match.start() - 1] == '-':
            # A hyphen may begin only a range's right endpoint, never an
            # arbitrary prefixed date or the middle of a malformed ISO token.
            if not candidates or not re.fullmatch(
                    r'\s*(?:' + clock + r')?\s*[至到—–\-~]+\s*',
                    text[candidates[-1]['end']:match.start()]):
                continue
        year = int(match['y'] or match['ny']) if match['y'] or match['ny'] else None
        month, day = int(match['m'] or match['nm'] or match['mo']), int(match['d'] or match['nd'] or match['da'])
        valid = True
        try:
            date(year if year is not None else 2000, month, day)
        except ValueError:
            valid = False
        prefix, suffix = text[max(0, match.start()-24):match.start()], text[match.end():match.end()+8]
        if (re.search(r'未提及|未提供|没有提供|没有相关|无法确定|无法回答|不详|未知|不知道|(?:不是|并非|不为|不等于|非|无需|无须|不要求|不以)\s*$', prefix)
                or re.match(r'(?:并)?(?:不正确|是错的|错误)', suffix)):
            valid = False
        candidates.append({'value': (year, month, day), 'start': match.start(),
                           'end': match.end(), 'valid': valid})
    for left, right in zip(candidates, candidates[1:]):
        if not re.fullmatch(r'\s*(?:' + clock + r')?\s*[至到—–\-~]+\s*',
                            text[left['end']:right['start']]):
            continue
        ly, lm, ld = left['value']
        ry, rm, rd = right['value']
        if ry is None and ly is not None:
            right['value'] = (ly, rm, rd)
        try:
            ry = right['value'][0]
            ordered = date(ly or 2000, lm, ld) <= date(ry or ly or 2000, rm, rd)
        except ValueError:
            ordered = False
        if not left['valid'] or not right['valid'] or not ordered:
            left['valid'] = right['valid'] = False
        left['endpoint'], right['endpoint'] = 'start', 'end'
    found = [item for item in candidates if item['valid']]
    if len(found) == 1:
        return {'start': found[0]['value'], 'end': found[0]['value'], 'is_range': False}
    if (len(found) == 2 and found[0].get('endpoint') == 'start'
            and found[1].get('endpoint') == 'end'):
        return {'start': found[0]['value'], 'end': found[1]['value'], 'is_range': True}
    return None


def _value_key(value):
    """从"笔试成绩占60%""90元/人"这类值里取 (数值, 单位) 做等同判定；日期交给 _single_date。"""
    text = unicodedata.normalize('NFKC', str(value or '')).replace(' ', '')
    if not text or any(ch in text for ch in '年月日'):
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*[:∶]\s*(\d+(?:\.\d+)?)', text)
    if match:
        return ('ratio', float(match.group(1)), float(match.group(2)))
    match = re.search(r'(\d+(?:\.\d+)?)\s*(%|元|名|分|分钟|小时|倍|个|位)?', text)
    if not match:
        return None
    return (match.group(2) or '', float(match.group(1)))


def render_plain(result, question: str) -> str:
    """把 CompareResult 渲染成「人看得懂 + 判分器读得懂」的纯文本。

    ▲ 不用 markdown 表格：表格里的来源文件名含地区名，会把 judge_v2 的分段带偏。
    ▲ 方向/等同结论**由程序算**，不从别处抄。
    """
    parts: list[str] = []
    for cell in result.cells:
        if cell.evidence_status in ("supported", "derived") and cell.value:
            value = str(cell.value)
            if cell.unit and cell.unit not in value:
                value += cell.unit
            parts.append(f"{cell.region}：{value}")
        else:
            parts.append(f"{cell.region}：资料未提及")
    text = "。".join(parts) + "。"

    numbers = [(c.region, c.numeric_value) for c in result.cells
               if c.numeric_value is not None]

    # 方向类：「哪个更长」→ 程序挑最大/最小值，不让模型自己比
    direction = re.search("|".join(DIRECTION_WORDS), question)
    if direction and len(numbers) >= 2:
        word = direction.group(0)
        wants_max = word in ("更长", "更高", "更多", "更大")
        pick = max(numbers, key=lambda x: x[1]) if wants_max else min(numbers, key=lambda x: x[1])
        # ⚠️ 两边相等时说「X 更长」是错的 —— 交给等同分支，这里不判
        if len({v for _, v in numbers}) > 1:
            text += f"{pick[0]}{word}。"
        elif not any(w in question for w in EQUALITY_WORDS):
            import math

            cells = result.cells
            d = result.difference

            def finite_number(value):
                return (isinstance(value, (int, float)) and not isinstance(value, bool)
                        and math.isfinite(value))

            def bound(cell):
                return (bool(cell.source_ids) and len(set(cell.source_ids)) == len(cell.source_ids)
                        and all(sum(h.id == source_id and h.region == cell.region and bool(h.text)
                                    and h in cell.retrieved_hits for h in cell.hits) == 1
                                for source_id in cell.source_ids))

            if (len(cells) == 2 and all(c.region for c in cells)
                    and cells[0].region != cells[1].region
                    and all(c.evidence_status == "supported" and c.value
                            and str(c.value).strip() and bound(c)
                            and finite_number(c.numeric_value)
                            and isinstance(c.unit, str) and c.unit.strip() for c in cells)
                    and cells[0].unit == cells[1].unit
                    and cells[0].numeric_value == cells[1].numeric_value
                    and d is not None
                    and (d.left_region, d.right_region) == tuple(c.region for c in cells)
                    and d.unit == cells[0].unit and finite_number(d.value) and d.value == 0):
                text += "两地相同。"

    # 等同类：「一样吗」→ 程序比值，不猜
    if any(w in question for w in EQUALITY_WORDS):
        dates = ([_single_date(c.value) for c in result.cells]
                 if len(result.cells) == 2 and all(c.evidence_status in ('supported', 'derived')
                                                  and c.value for c in result.cells) else [])
        if len(dates) == 2 and all(dates):
            if not any(d['is_range'] for d in dates):
                left, right = (d['start'] for d in dates)
                same = (left[1:] == right[1:]
                        and (left[0] is None or right[0] is None or left[0] == right[0]))
                text += "两地相同。" if same else "两地不同。"
            else:
                endpoints = [d[key] for d in dates for key in ('start', 'end')]
                known_years = all(p[0] is not None for p in endpoints)
                ambiguous = (not known_years and any(d['start'][0] != d['end'][0]
                                                     for d in dates if d['is_range']))
                if not ambiguous:
                    spans = [(date(p['start'][0] if known_years else 2000, *p['start'][1:]),
                              date(p['end'][0] if known_years else 2000, *p['end'][1:]))
                             for p in dates]
                    if spans[0][1] < spans[1][0] or spans[1][1] < spans[0][0]:
                        text += "两地不同。"
        elif len(numbers) >= 2:
            text += "两地相同。" if len({v for _, v in numbers}) == 1 else "两地不同。"
        else:
            # 抽取器只给了裸值（"150" 而不是 "150分钟"）时 numeric_value 可能是 None，
            # 结论句会整句丢失 → 判据读不到断言。这里从值本身补出数字，只用于等同判定。
            def _bare_number(value):
                text_value = str(value or "").strip()
                if not text_value or any(ch in text_value for ch in "年月日"):
                    return None
                match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(?:[^\d\s].*)?", text_value)
                return float(match.group(1)) if match else None

            bare = [_bare_number(c.value) for c in result.cells]
            if len(bare) == 2 and all(v is not None for v in bare):
                text += "两地相同。" if bare[0] == bare[1] else "两地不同。"
            else:
                # 值里带前缀（"笔试成绩占60%"）或单位（"90元/人"）时，取数字+单位做等同判定
                keys = [_value_key(c.value) for c in result.cells]
                if len(keys) == 2 and all(k is not None for k in keys):
                    text += "两地相同。" if keys[0] == keys[1] else "两地不同。"

    # 数值差（compare 已经算好）
    if result.difference:
        d = result.difference
        text += f"{d.left_region}与{d.right_region}相差{d.value:g}{d.unit}。"

    # 集合差
    if result.set_comparison:
        s = result.set_comparison
        # 集合题的结论句：判据读「相同/不同」这一句，缺了就整题判不出断言。
        if any(w in question for w in EQUALITY_WORDS):
            differs = bool(s.left_only or s.right_only)
            text += "两地不同。" if differs else "两地相同。"
        if s.left_only:
            text += f"{s.left_region}独有：{'、'.join(s.left_only)}。"
        if s.right_only:
            text += f"{s.right_region}独有：{'、'.join(s.right_only)}。"

    return text

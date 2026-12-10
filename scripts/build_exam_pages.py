# -*- coding: utf-8 -*-
"""从官方考试大纲里抽「卷面结构」与「官方例题」。

只收大纲原文里写的东西：
  * 卷面结构：行测的考试时限 / 满分 / 出现的模块标题；找不到就留空，不推算
  * 官方例题：例题整块照抄（题干 + 选项 + 答案 + 解析），附来源文件与字符区间

为什么不做题目生成：官方大纲里的例题已经是真题级材料，
自造题会把「官方」两个字变成假的。抽取错一条比少抽十条更糟，
所以每块都保存原文，界面上逐字显示。

用法：
    python scripts/build_exam_pages.py
输出：
    data/exam/exam_structure.json
    data/exam/examples.jsonl
    data/exam/report.json
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "exam"

# 只认这些模块名，其余（申论分类、报考条件等）不进结构表
KNOWN_MODULES = [
    "政治理论", "常识判断", "常识应用", "言语理解与表达", "数量关系",
    "判断推理", "资料分析", "职业素养", "基础知识", "基本能力",
]

MODULE_RE = re.compile(r"（[一二三四五六七八九十]+）\s*([^\n。，（]{2,16})")
# 例题标记：允许在行首，也允许紧跟在上一题的「）」或「。」后面（安徽就是这种排法）
EXAM_RE = re.compile(r"(?:^|[\n。）])[ \t]*(?:【)?例题\s*\d*\s*(?:】)?\s*[：:]?")
DURATION_RE = re.compile(
    r"考试时限(?:为|均为)?\s*(\d+)\s*分钟[^。\n]{0,40}?满分(?:为|均为)?\s*(\d+)\s*分")
DURATION_ONLY_RE = re.compile(r"考试时限(?:为|均为)?\s*(\d+)\s*分钟")
SCORE_ONLY_RE = re.compile(r"满分(?:为|均为)?\s*(\d+)\s*分")
COUNT_RE = re.compile(r"(?:试题数量|题量)\s*(?:为)?\s*(\d+)\s*题")
SENTENCE_RE = re.compile(r"[^。\n]{0,40}考试时限(?:为)?\s*\d+\s*分钟[^。\n]{0,80}")
LINE_MODULE_RE = re.compile(
    r"(?:^|\n)\s*(?:\d+(?:[.．]\d+)*[.．、]?\s*)?(" +
    "|".join(sorted(KNOWN_MODULES, key=len, reverse=True)) +
    r")\s*(?:主要测查|[：:]|。|部分)")

ANSWER_PATTERNS = [
    # 国考 / 天津 / 山西 / 河北 / 重庆 / 陕西：（答案：B。……）
    re.compile(r"（答案[：:]\s*(.*?)(?:）|$)", re.S),
    # 广东：答案：正确。……
    re.compile(r"\n答案[：:]\s*(.*)", re.S),
    # 北京：解答：正确答案为 D。……
    re.compile(r"解答[：:]\s*(.*)", re.S),
]


def pick_exam_numbers(text: str):
    """在一份大纲里找行测的考试时限 / 满分 / 题量。

    各家写法不一样（考试时限120分钟 / 考试时限为120分钟 / 考试时限 120 分钟），
    所以先找出所有「时限 + 满分」配对，再挑上下文提到行政职业能力测验或客观性试题的那一组。
    找不到就返回空，不推算。
    """
    first = None
    for match in DURATION_RE.finditer(text):
        before = text[max(0, match.start() - 160):match.start()]
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        sentence = text[line_start: line_end if line_end > 0 else len(text)].strip()
        row = (int(match.group(1)), int(match.group(2)), sentence)
        if first is None:
            first = row
        if "行政职业能力测验" in before or "客观性" in before or "客观性" in sentence:
            count = COUNT_RE.search(sentence)
            return row[0], row[1], int(count.group(1)) if count else None, sentence
    if first:
        count = COUNT_RE.search(first[2])
        return first[0], first[1], int(count.group(1)) if count else None, first[2]
    # 时限和满分写在两句里的（山西就是），各自找一次，满分只认时限后面 200 字以内的
    duration = DURATION_ONLY_RE.search(text)
    if duration:
        tail = text[duration.end(): duration.end() + 200]
        score = SCORE_ONLY_RE.search(tail)
        if score:
            line_start = text.rfind("\n", 0, duration.start()) + 1
            line_end = text.find("\n", duration.end() + score.end())
            sentence = text[line_start: line_end if line_end > 0 else len(text)].strip()
            count = COUNT_RE.search(sentence)
            return (int(duration.group(1)), int(score.group(1)),
                    int(count.group(1)) if count else None, sentence)
    return None, None, None, ""


def module_at(text: str, pos: int) -> str:
    """返回 pos 之前最近的一个已知模块标题（编号式「（一）常识判断」或独立成行的「常识判断主要测查…」）。"""
    last, last_pos = "", -1
    for scorer in (MODULE_RE, LINE_MODULE_RE):
        for match in scorer.finditer(text):
            if match.start() > pos:
                break
            name = match.group(1).strip()
            if name in KNOWN_MODULES and match.start() > last_pos:
                last, last_pos = name, match.start()
    return last


def split_answer(block: str) -> tuple[str, str]:
    """把整块拆成（题目原文，答案解析原文）。"""
    for pattern in ANSWER_PATTERNS:
        found = pattern.search(block)
        if not found:
            continue
        answer = found.group(1).strip()
        if not answer:
            continue
        question = block[:found.start()].rstrip()
        if len(question) < 10:
            continue
        return question, answer
    return block.strip(), ""


def normalise(text: str) -> str:
    return re.sub(r"\s+", "", text)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    docs, examples, problems = [], [], []
    seen: dict[str, dict] = {}

    for path in sorted(glob.glob(str(RAW / "*" / "*" / "大纲_*.txt"))):
        path = Path(path)
        region = path.parts[-3]
        year = path.parts[-2]
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8", errors="ignore")

        duration_min, full_score, question_count, sentence = pick_exam_numbers(text)
        heads = []
        for scorer in (MODULE_RE, LINE_MODULE_RE):
            for match in scorer.finditer(text):
                name = match.group(1).strip()
                if name in KNOWN_MODULES:
                    heads.append((match.start(), name))
        modules = []
        for _, name in sorted(heads):
            if name not in modules:
                modules.append(name)
        docs.append({
            "region": region,
            "year": year,
            "file": rel,
            "duration_min": duration_min,
            "full_score": full_score,
            "question_count": question_count,
            "sentence": sentence,
            "modules": modules,
        })
        if duration_min is None:
            problems.append({"file": rel, "issue": "没找到行测的考试时限/满分句子"})

        marks = list(EXAM_RE.finditer(text))
        if not marks:
            continue
        bounds = [mark.end() for mark in marks] + [len(text)]
        for index, mark in enumerate(marks):
            start, end_pos = bounds[index], bounds[index + 1]
            raw_block = text[start:end_pos].strip()
            if len(raw_block) < 20:
                problems.append({"file": rel, "issue": f"例题块过短，跳过：{raw_block[:40]!r}"})
                continue
            question, answer = split_answer(raw_block)
            if question.startswith(("（答案", "答案")):
                problems.append({"file": rel, "issue": f"块以答案开头，跳过：{question[:30]!r}"})
                continue
            if len(question) < 12:
                problems.append({"file": rel, "issue": f"题干过短，跳过：{question[:40]!r}"})
                continue
            key = hashlib.sha1(normalise(question).encode("utf-8")).hexdigest()[:16]
            module = module_at(text, mark.start())
            if key in seen:
                seen[key]["also_in"].append(f"{region}{year}")
                continue
            row = {
                "id": key,
                "region": region,
                "year": year,
                "file": rel,
                "module": module,
                "question": question,
                "answer": answer,
                "char_start": start,
                "char_end": start + len(raw_block),
                "also_in": [],
            }
            seen[key] = row
            examples.append(row)

    module_rank = {name: index for index, name in enumerate(KNOWN_MODULES)}
    examples.sort(key=lambda row: (module_rank.get(row["module"], 99),
                                   0 if row["region"] == "国考" else 1,
                                   row["region"], row["year"]))
    docs.sort(key=lambda doc: (0 if doc["region"] == "国考" else 1, doc["region"], doc["year"]))
    structure = {
        "updated": "2026-11-26",
        "note": "全部取自官方考试大纲原文；大纲没写的字段留空，不推算。",
        "docs": docs,
        "modules": KNOWN_MODULES,
    }
    (OUT / "exam_structure.json").write_text(
        json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "examples.jsonl").open("w", encoding="utf-8") as handle:
        for row in examples:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    by_module: dict[str, int] = {}
    for row in examples:
        by_module[row["module"] or "未标注"] = by_module.get(row["module"] or "未标注", 0) + 1
    report = {
        "docs": len(docs),
        "docs_with_duration": sum(1 for doc in docs if doc["duration_min"]),
        "examples": len(examples),
        "examples_with_answer": sum(1 for row in examples if row["answer"]),
        "by_module": by_module,
        "duplicates": sum(len(row["also_in"]) for row in examples),
        "problems": problems,
    }
    (OUT / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.chdir(ROOT)
    main()

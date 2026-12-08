"""Conservative local classification; unknown is a valid result, not a failure."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import PurePath
from statistics import mean

from .chunkers import _HEADINGS, _paragraphs, row

DOC_TYPES = ('policy_notice','literary','legal_contract','technical_doc','textbook','tabular','academic_paper','unknown')

# 缩进行里出现这些才算"代码"：英文字母、赋值/括号/分号/尖括号。
# 中文小说的段落也常用空格缩进，不含这些，不该被当成代码块。
_CODE_LINE = re.compile(r'[A-Za-z]|[=(){}\[\];<>]')


@dataclass
class DocTypeResult:
    type: str
    confidence: float
    signals: dict
    reasons: list[str]


def structural_fingerprint(text):
    lines = [line for line in text.splitlines() if line.strip()]
    spans = _paragraphs(text)
    lengths = [b-a for a,b in spans]
    styles = dict(chinese=0,arabic=0,roman=0,circled=0,chapter=0)
    headings = 0
    fenced, in_fence, indented = 0, False, 0
    for line in lines:
        s = line.strip()
        if s.startswith(('```','~~~')):
            in_fence = not in_fence
            fenced += 1
        elif in_fence:
            fenced += 1
        elif line.startswith(('    ','\t')):
            # 缩进行里要有代码特征才算代码：中文小说的段落也常用空格缩进，
            # 一律算成代码会把文学类直接判死（红楼梦就是这么被挡掉的）。
            if _CODE_LINE.search(s):
                indented += 1
        found = next((level for level,p in _HEADINGS if p.match(s)), None)
        if found is not None and len(s) <= 80:
            headings += 1
            styles['chapter' if found == 0 else 'chinese' if found in (1,2) else 'arabic' if found == 3 else 'circled'] += 1
        if re.match(r'^(?:[IVXLCDM]+[.)、]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+[、.])\s*',s):
            styles['roman'] += 1
            if len(s) <= 80:
                headings += 1
    table_lines = sum('|' in s or '\t' in s for s in lines)
    quoted = sum(len(m.group()) for m in re.finditer(r'“[^”]*”|「[^」]*」|"[^"\n]*"',text))
    return dict(chars=len(text),paragraphs=len(lengths),
                heading_count=headings,heading_density=headings/max(1,len(text))*1000,
                mean_paragraph_chars=mean(lengths) if lengths else 0,
                max_paragraph_chars=max(lengths,default=0),
                quote_mark_ratio=sum(text.count(c) for c in '“”「」"')/max(1,len(text)),
                dialogue_ratio=quoted/max(1,len(text)),
                code_fence_ratio=fenced/max(1,len(lines)),
                indented_code_ratio=indented/max(1,len(lines)),
                table_row_ratio=table_lines/max(1,len(lines)),numbering_styles=styles)


def classify(path, text: str, llm_fallback=None) -> DocTypeResult:
    """Optional callable(path, text) is an injected interface, never a built-in API."""
    if not isinstance(text,str):
        raise TypeError('text must be str')
    path = str(path)
    fp = structural_fingerprint(text)
    groups = {
        'policy_notice': ('报考条件','报名时间','招录','公务员','笔试','报名资格'),
        'legal_contract': ('本合同','甲方','乙方','违约责任','合同约定','当事人'),
        'technical_doc': ('参数','返回值','接口','API','函数','安装','调用'),
        'textbook': ('定义','定理','例题','习题','证明','解答'),
        # 英文学术论文按小写匹配：Summary/DOI 在句首或全大写时也要算。
        # 只收论文特有的词；summary/methods/discussion 这类词小说序言里也有，
        # 收进来会把《简爱》顶成论文（2026-12-08 回归）。
        'academic_paper': ('confidence interval','systematic analysis','meta-analysis','cohort study',
                           'randomised controlled','摘要','关键词','参考文献'),
    }
    lower_text = text.lower()
    hits = {kind:[word for word in words if (word in lower_text if kind == 'academic_paper' else word in text)]
            for kind,words in groups.items()}
    scores = {kind:0. for kind in DOC_TYPES if kind != 'unknown'}
    reasons = {kind:[] for kind in scores}
    substantive = len(text.strip()) >= 120
    def add(kind, weight, reason):
        scores[kind] += weight
        reasons[kind].append(reason)
    for kind, words in hits.items():
        if len(words) >= 2 and substantive:
            add(kind, min(.65, .22*len(words)), '正文标志词：'+ '、'.join(words))
    if substantive and fp['heading_count'] >= 2 and len(hits['policy_notice']) >= 2:
        add('policy_notice',.25,'存在多个政策条款标题')
    if substantive and re.search(r'公告|简章|招考|大纲',path) and len(hits['policy_notice']) >= 2:
        add('policy_notice',.15,'路径与政策正文信号相符')
    clauses = len(re.findall(r'^\s*第[一二三四五六七八九十百零〇\d]+条',text,re.M))
    if clauses >= 2 and substantive:
        add('legal_contract',.55,'存在多条独立的第X条条款')
        if hits['legal_contract']:
            add('legal_contract',.25,'存在合同主体或责任信号')
    if fp['code_fence_ratio']+fp['indented_code_ratio'] >= .15 and hits['technical_doc']:
        add('technical_doc',.35,'代码块占比显著且有技术语义')
    if len(hits['textbook']) >= 3 and substantive:
        add('textbook',.20,'定义、例题或推导等教学特征共同出现')
    # 论文靠结构认，不靠词频：页边目录注入的 # 标题是最强证据。
    academic_heads = {m.group(1).lower() for m in re.finditer(
        r'^#\s+(summary|abstract|introduction|methods|results|discussion|references|摘\s*要|引\s*言|方\s*法|结\s*果|讨\s*论|参考文献)',
        text, re.M | re.I)}
    if substantive and len(academic_heads) >= 3:
        add('academic_paper',.9,'论文结构标题：'+'、'.join(sorted(academic_heads)))
    elif substantive and len(hits['academic_paper']) >= 2:
        add('academic_paper',min(.45,.15*len(hits['academic_paper'])),
            '论文标志词：'+'、'.join(hits['academic_paper'][:4]))
    if substantive and re.search(r'\b10\.\d{4,9}/[^\s，。]+',text):
        add('academic_paper',.15,'存在 DOI 编号')
    if (len(text)>1200 and fp['mean_paragraph_chars']>=50 and fp['dialogue_ratio']>.10
            and fp['heading_density']<3 and fp['code_fence_ratio']+fp['indented_code_ratio']<.05):
        add('literary',.85,'长篇低标题密度文本，段落较长且对话显著')
    rows = row(text)
    if len(rows) >= 2:
        add('tabular',.85,'多行CSV/TSV字段数量一致且表头有效')
    pipe_lines = [line.strip().strip('|').split('|') for line in text.splitlines() if line.strip()]
    markdown_table = (len(pipe_lines)>=3 and len(pipe_lines[0])>=2
                      and all(len(cells)==len(pipe_lines[0]) for cells in pipe_lines)
                      and all(re.fullmatch(r'\s*:?-{3,}:?\s*',cell) for cell in pipe_lines[1]))
    if markdown_table:
        add('tabular',.85,'Markdown表头、分隔行与数据列数一致')
    scores = {k:min(.98,round(v,4)) for k,v in scores.items()}
    ranking = sorted(scores,key=scores.get,reverse=True)
    first, second = ranking[:2]
    confidence = scores[first]
    # 法条结构是很强的证据：条款数 >= 10 时，legal_contract 的领先视为决定性。
    # 否则「民法典」会被 textbook 的泛化关键词（定义/证明/解答）顶成 unknown——
    # 917 条「第X条」显然比几个泛化词更有说服力。
    legal_decisive = (first == 'legal_contract' and clauses >= 10)
    ambiguous = (not legal_decisive) and (scores[second] >= .6 or confidence - scores[second] < .15)
    signals = dict(fp,keyword_hits=hits,type_scores=scores,clause_count=clauses,
                   path_hint=PurePath(path.replace('\\','/')).name,stage='local')
    if confidence >= .6 and not ambiguous:
        return DocTypeResult(first,confidence,signals,reasons[first])
    confidence = min(.59,confidence if not ambiguous else max(0,confidence-.25))
    unknown = DocTypeResult('unknown',confidence,signals,['本地证据不足或类型冲突，不强行分类'])
    if llm_fallback is not None:
        candidate = llm_fallback(path,text)
        if (not isinstance(candidate,DocTypeResult) or candidate.type not in DOC_TYPES
                or type(candidate.confidence) not in (int,float)
                or not math.isfinite(candidate.confidence) or not 0<=candidate.confidence<=1
                or not isinstance(candidate.signals,dict) or not isinstance(candidate.reasons,list)
                or not all(isinstance(r,str) for r in candidate.reasons)):
            raise ValueError('llm_fallback must return a valid DocTypeResult')
        if candidate.type != 'unknown' and candidate.confidence >= .6:
            return DocTypeResult(candidate.type,candidate.confidence,
                                 dict(signals,fallback_signals=candidate.signals,stage='fallback'),candidate.reasons)
    return unknown

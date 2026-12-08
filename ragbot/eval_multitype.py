"""Deterministic offline grading for four document types.

Confirmed 2026-11-15: a correct quote in evidence alone NEVER passes a wrong
answer. Evidence is used for attribution, not as a substitute for the answer.

Order: malformed/empty response -> answer_missing; answerable + refusal ->
refusal; correct answer/quote in answer -> pass; otherwise quote in evidence ->
wrong_value, quote absent from evidence -> retrieval_miss. Missing gold quote
uses answer_missing as the residual category. Unanswerable questions pass iff
the nonempty answer contains a refusal marker, otherwise answer_missing.

Text matching is literal after normalization, not a semantic correctness claim.
Tabular gold answer numbers (or quote numbers if answer has none) must ALL match
numbers in the actual answer with absolute tolerance <= 1e-6; evidence numbers
never rescue a wrong answer. No relative tolerance, rounding, or unit conversion.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from decimal import Decimal,DecimalException

TYPES = ('legal_contract','technical_doc','textbook','tabular')
REFUSALS = ('无法回答','资料中没有','未提及','没有找到')
_PUNCT = str.maketrans({'，':',','。':'.','；':';','：':':','、':',',
                      '（':'(', '）':')'})
_NUMBER = re.compile(r'(?<![\d.])[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?![\d.])')


def normalize(text: str) -> str:
    if not isinstance(text,str):
        raise TypeError('text must be str')
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',text).translate(_PUNCT))


def _numbers(text):
    # Keep whitespace between distinct values; removing it could turn “1 2” into 12.
    text=unicodedata.normalize('NFKC',text).translate(_PUNCT)
    return [Decimal(m.group().replace(',','')) for m in _NUMBER.finditer(text)]


def _numeric_match(wanted,observed):
    # Sorted interval matching avoids a greedy near-equal value stealing the
    # only valid match of another expected cell. Tokens are used at most once.
    observed=sorted(observed)
    position=0
    tolerance=Decimal('0.000001')
    try:
        for value in sorted(wanted):
            while position<len(observed) and observed[position]<value-tolerance:
                position+=1
            if position==len(observed) or observed[position]>value+tolerance:
                return False
            position+=1
    except DecimalException:
        return False
    return True


def validate_items(items):
    """Validate the whole batch before invoking a possibly expensive answer_fn."""
    if not isinstance(items,list):
        raise ValueError('items must be a list of dictionaries')
    seen=set()
    for index,item in enumerate(items):
        if not isinstance(item,dict):
            raise ValueError(f'items[{index}] must be a dictionary')
        for key in ('id','type','question','answer','quote','source_file'):
            if key not in item or not isinstance(item[key],str):
                raise ValueError(f'items[{index}].{key}: string required')
        if not item['id'].strip() or item['id'] in seen:
            raise ValueError(f'items[{index}].id: empty or duplicate')
        seen.add(item['id'])
        if item['type'] not in TYPES:
            raise ValueError(f'items[{index}].type: unsupported type')
        if not item['question'].strip():
            raise ValueError(f'items[{index}].question: empty')
        if type(item.get('answerable')) is not bool:
            raise ValueError(f'items[{index}].answerable: bool required')
        if item['answerable'] and not (normalize(item['answer']) or normalize(item['quote'])):
            raise ValueError(f'items[{index}]: answerable gold requires answer or quote')
        if 'notes' in item and not isinstance(item['notes'],str):
            raise ValueError(f'items[{index}].notes: string required')


def _contains(needle,haystack):
    if not needle:
        return False
    for match in re.finditer(re.escape(needle),haystack):
        before=haystack[match.start()-1] if match.start() else ''
        after=haystack[match.end()] if match.end()<len(haystack) else ''
        # Short numeric answers must not match prefixes of a different number.
        if needle[0].isdigit() and before and (before.isdigit() or before in '.-+'):
            continue
        if needle[-1].isdigit() and after and (after.isdigit() or after=='.'):
            continue
        if len(needle)<=4 and before in ('不','未','非','无'):
            continue
        return True
    return False


def _grade(item,response):
    if (not isinstance(response,dict) or not isinstance(response.get('answer'),str)
            or not isinstance(response.get('evidence'),list)):
        return 'answer_missing','answer_fn返回值须包含answer字符串和evidence列表'
    texts=[]
    for evidence in response['evidence']:
        if not isinstance(evidence,dict) or not isinstance(evidence.get('text',''),str):
            return 'answer_missing','证据须为字典，text存在时必须是字符串'
        texts.append(normalize(evidence.get('text','')))
    actual=normalize(response['answer'])
    if not actual:
        return 'answer_missing','系统答案为空'
    refused=any(normalize(marker) in actual for marker in REFUSALS)
    if not item['answerable']:
        return (None,'') if refused else ('answer_missing','本题资料不可答，但答案没有拒答标记')
    if refused:
        return 'refusal','本题可答，但系统答案含拒答标记'
    expected,quote=normalize(item['answer']),normalize(item['quote'])
    if item['type']=='tabular' and (wanted:=(_numbers(item['answer']) or _numbers(item['quote']))):
        correct=_numeric_match(wanted,_numbers(response['answer']))
    else:
        correct=_contains(expected,actual) or _contains(quote,actual)
    if correct:
        return None,''
    if quote and any(quote in text for text in texts):
        return 'wrong_value','证据包含金标原句，但系统答案未匹配金标答案/原句或表格数值'
    if quote:
        return 'retrieval_miss','系统答案错误，证据未包含归一化后的金标原句'
    return 'answer_missing','没有可匹配的金标原句，系统答案也未匹配金标短答案'


def evaluate(items: list[dict], answer_fn, *, kb_for_type: dict | None = None) -> dict:
    validate_items(items)
    if not callable(answer_fn):
        raise ValueError('answer_fn must be callable')
    if kb_for_type is not None and not isinstance(kb_for_type,dict):
        raise ValueError('kb_for_type must be a dictionary')
    mapping={} if kb_for_type is None else dict(kb_for_type)
    if set(mapping)-set(TYPES) or any(value is not None and not isinstance(value,str) for value in mapping.values()):
        raise ValueError('kb_for_type must map known types to string kb_id or None')
    result={'total':len(items),'passed':0,'rate':0.,'by_type':{},'failures':[]}
    for original in items:
        item=copy.deepcopy(original)
        counters=result['by_type'].setdefault(item['type'],{'total':0,'passed':0,'rate':0.})
        counters['total']+=1
        try:
            response=answer_fn(item['question'],mapping.get(item['type']))
        except Exception as exc:
            category,why='answer_missing',f'answer_fn执行失败：{type(exc).__name__}'
        else:
            category,why=_grade(item,response)
        if category is None:
            result['passed']+=1
            counters['passed']+=1
        else:
            result['failures'].append({'id':item['id'],'type':item['type'],'category':category,'why':why})
    result['rate']=result['passed']/result['total'] if result['total'] else 0.
    for counters in result['by_type'].values():
        counters['rate']=counters['passed']/counters['total']
    return result

"""Auditable table queries: constrained structures, never generated SQL/eval.

Group max/min return all winning groups. Group topk requires a unique metric
per group; it never invents an averaging rule. Count counts rows (including nulls).
Invalid query/column names raise ValueError; data ambiguities return candidates.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

AGGS = frozenset({'lookup','max','min','topk','mean','sum','count','diff'})


@dataclass
class Query:
    metric: str
    agg: str
    filters: dict = field(default_factory=dict)
    group_by: str = ''
    top_k: int = 1
    # 差值：{列: [值A, 值B]}，结果按 值B − 值A 计算；配 group_by 时逐组相减再排序。
    compare: dict = field(default_factory=dict)
    # "相差/差距"问的是高低幅度，取绝对值；"上升/下降"保留方向。
    absolute: bool = False


@dataclass
class TableAnswer:
    value: object
    agg: str
    rows_used: list[dict]
    explanation: str
    candidates: list = field(default_factory=list)
    status: str = 'ok'


def _validate(query, columns):
    if not isinstance(query,Query) or not isinstance(query.agg,str) or query.agg not in AGGS:
        raise ValueError('query.agg must be lookup|max|min|topk|mean|sum|count')
    if not isinstance(query.metric,str) or (query.metric not in columns and not (query.agg=='count' and query.metric=='')):
        raise ValueError(f'query.metric: missing/unknown column {query.metric!r}')
    if not isinstance(query.group_by,str) or (query.group_by and query.group_by not in columns):
        raise ValueError(f'query.group_by: unknown column {query.group_by!r}')
    if query.group_by and query.group_by==query.metric and query.agg!='count':
        raise ValueError('query.group_by must differ from metric')
    if type(query.top_k) is not int or not 0<=query.top_k<=10000:
        raise ValueError('query.top_k must be an integer in [0,10000]')
    if not isinstance(query.filters,dict) or set(query.filters)-set(columns):
        raise ValueError('query.filters contains missing/unknown columns')
    if query.agg=='diff':
        if not isinstance(query.compare,dict) or len(query.compare)!=1:
            raise ValueError('diff needs compare={column: [值A, 值B]}')
        column,values=next(iter(query.compare.items()))
        if column not in columns or column==query.metric:
            raise ValueError('compare column must be a known column different from metric')
        if (not isinstance(values,(list,tuple)) or len(values)!=2
                or any(not isinstance(v,(str,int,float)) for v in values) or values[0]==values[1]):
            raise ValueError('compare values must be two distinct scalars')
    elif query.compare or query.absolute:
        raise ValueError('compare/absolute are only valid with agg=diff')
    if type(query.absolute) is not bool:
        raise ValueError('query.absolute must be a bool')
    if query.agg!='diff' and query.top_k==0:
        raise ValueError('top_k=0（全部）only applies to agg=diff')


def parse(question: str, schema: dict, *, llm_fallback=None) -> Query:
    """Schema aliases identify columns, not arbitrary categorical value dictionaries.

    Use column=value or quoted locations for unfamiliar category names. If two
    metrics, dates, operations or location values compete, ask instead of guessing.
    Injected fallback receives (question, schema) and must return a Query-shaped dict.
    """
    if not isinstance(question,str) or not question.strip():
        raise ValueError('question must be nonempty text')
    if (not isinstance(schema,dict) or not schema or
            any(not isinstance(k,str) or not k or not isinstance(v,list)
                or not all(isinstance(a,str) and a for a in v) for k,v in schema.items())):
        raise ValueError('schema must map column names to alias lists')
    aliases={k:list(dict.fromkeys([k]+v)) for k,v in schema.items()}
    def mentions(alias):
        if re.fullmatch(r'[\w -]+',alias,re.ASCII):
            return bool(re.search(r'(?<![A-Za-z0-9_])'+re.escape(alias)+r'(?![A-Za-z0-9_])',question,re.I))
        return alias in question
    years=[k for k,v in aliases.items() if any(a in ('年','年度','年份') for a in v) or re.search(r'(^|_)year($|_)',k,re.I)]
    locations=[k for k,v in aliases.items() if set(v)&{'国家','地区','地域','城市'} or re.search(r'location.*name|country|region|city',k,re.I)]
    operations=[]
    for agg,pattern in [('topk',r'前\s*\d+|top\s*\d+|排名|排行'),('max',r'最高|最大|\bmax(?:imum)?\b'),
                        ('min',r'最低|最小|\bmin(?:imum)?\b'),('mean',r'平均|均值|\baverage\b|\bmean\b'),
                        ('sum',r'总和|求和|合计|\bsum\b'),('count',r'多少(?:条|行|个记录)|计数|数量|\bcount\b')]:
        if re.search(pattern,question,re.I):
            operations.append(agg)
    # A metric alias such as “均值” isn't itself an aggregation instruction.
    operations=[a for a in operations if not (a=='mean' and '均值' in question
                 and '平均' not in question and any('均值' in v for v in aliases.values()))]
    if 'topk' in operations and 'max' in operations:
        operations.remove('max')
    error=''
    if len(operations)>1:
        error='问题同时包含多个聚合操作，请拆分查询'
    agg=operations[0] if operations else 'lookup'
    group_by=''
    for col,values in aliases.items():
        if any(re.search(r'按\s*'+re.escape(a)+r'\s*(?:分组|统计|排名|排行)',question) for a in values):
            if group_by and group_by!=col:
                error='分组字段不唯一'
            group_by=col
        elif col in locations and agg in {'max','min','topk'} and (
                any(re.search(r'(?:哪个|哪些|哪一|哪几)\s*'+re.escape(a),question) for a in values)
                or any(re.search(re.escape(a)+r'[^。；\n]{0,8}(?:是|为)?\s*(?:哪个|哪些|哪一|哪几)',question)
                       for a in values)):
            if group_by and group_by!=col:
                error='分组字段不唯一'
            group_by=col
    metrics=[k for k,v in aliases.items() if k not in years+locations and k!=group_by and any(mentions(a) for a in v)]
    if len(metrics)!=1 and not (agg=='count' and not metrics):
        error=error or '无法唯一确定指标列，请写明列名'
    metric=metrics[0] if len(metrics)==1 else ''
    filters={}
    for col,values in aliases.items():
        for alias in sorted(values,key=len,reverse=True):
            pattern=r'(?<![A-Za-z0-9_])'+re.escape(alias)+r'\s*[=:：]\s*(?:"([^"]*)"|\x27([^\x27]*)\x27|([^,，;；?？]+))'
            match=re.search(pattern,question,re.I)
            if match:
                value=next(v for v in match.groups() if v is not None).strip()
                filters[col]=int(value) if re.fullmatch(r'-?\d+',value) else value
                break
    found_years=list(dict.fromkeys(int(y) for y in re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',question)))
    if len(found_years)>1:
        error='多个年度的含义不明确，请使用结构化 filters 或分开查询'
    elif found_years:
        if len(years)!=1:
            error='无法唯一确定年度列'
        elif years[0] not in filters:
            filters[years[0]]=found_years[0]
    location_values=[]
    # Translation aliases are linguistic, not a list of IDs or corpus-specific countries.
    for name,value in [('中国','China'),('全球','Global'),('美国','United States'),('日本','Japan')]:
        if name in question:
            location_values.append(value)
    location_values += re.findall(r'(?<![A-Za-z0-9_])[A-Z][a-z]+(?:(?:\s+(?:of|and|the|del|la|el)\s+|\s+)[A-Z][a-z]+)*(?![A-Za-z0-9_])',question)
    location_values=[v for v in dict.fromkeys(location_values) if v.casefold() not in
                     {'what','which','highest','lowest','average','count','top','mean','sum'}
                     and not any(v.casefold()==a.casefold() for vs in aliases.values() for a in vs)]
    if len(locations)==1 and locations[0] not in filters and location_values:
        if len(location_values)>1:
            error='地区不唯一，请写明筛选条件'
        else:
            filters[locations[0]]=location_values[0]
    # 差值题：同年两个地区相减，或同地区两个年度相减；再按地区分组时逐组相减排序。
    # 只有出现明确的"差/上升/下降"等词才走这条路，避免把普通比较题猜成差值。
    compare={}
    absolute=False
    top_k=0
    if (re.search(r'相差|差值|差距|高多少|低多少|上升|下降|增长|减少|变化|幅度|升幅|降幅|提高|降低|增加|提升',question)
            and len(years)==1 and locations):
        if len(found_years)==2 and len(location_values)<=1:
            # 「2019 比 2018 提高多少」的基线是 2018：差值按 目标 − 基线 算，
            # 否则问「提高」会得到负数。
            base=re.search(r'比\s*(20\d{2})',question)
            ordered=found_years
            if base and int(base.group(1)) in found_years:
                b=int(base.group(1))
                ordered=[b]+[y for y in found_years if y!=b]
            compare={years[0]:ordered}
            if len(location_values)==1 and locations[0] not in filters:
                filters[locations[0]]=location_values[0]
            error=''
        elif len(found_years)<=1 and len(location_values)==2:
            compare={locations[0]:location_values}
            if found_years:
                filters[years[0]]=found_years[0]
            error=''
        if compare:
            agg='diff'
            absolute=bool(re.search(r'相差|差距|差多少',question))
            entity_words=[a for a in aliases[locations[0]] if re.search(r'地区|国家|地域|城市',a)]
            asks_group=(bool(entity_words)
                        and any(a in question for a in entity_words)
                        and bool(re.search(r'哪个|哪些|哪一|最大|最高|最多|最小|最低|最少|排名|前\s*\d+',question)))
            if asks_group:
                group_by=locations[0]
                top_k=1
                ranked=re.search(r'(?:前|top)\s*(\d+)',question,re.I)
                if ranked:
                    top_k=int(ranked.group(1))
    top=re.search(r'(?:前|top)\s*(\d+)',question,re.I)
    if agg=='topk' and top is None:
        error='请明确排名的前几名'
    if error:
        if llm_fallback is None:
            raise ValueError(error)
        raw=llm_fallback(question,schema)
        if not isinstance(raw,dict) or set(raw)-{'metric','agg','filters','group_by','top_k','compare','absolute'}:
            raise ValueError('fallback must return a Query-shaped dict')
        try:
            query=Query(**raw)
        except TypeError as exc:
            raise ValueError('fallback missing Query fields') from exc
    else:
        query=Query(metric,agg,filters,group_by,top_k if compare else (int(top.group(1)) if top else 1),
                    compare,absolute)
    _validate(query,schema)
    return query


def _filter(frame, conditions, label):
    if not isinstance(conditions,dict):
        raise ValueError(f'{label} must be a mapping')
    for column,value in conditions.items():
        if column not in frame.columns:
            raise ValueError(f'{label}: missing column {column!r}')
        series=frame[column]
        if isinstance(value,dict):
            if not value or set(value)-{'min','max'}:
                raise ValueError(f'{label}.{column}: only min/max range bounds are supported')
            mask=series.notna()
            for bound,limit in value.items():
                if limit is None or isinstance(limit,(list,dict,set,tuple,bool)):
                    raise ValueError(f'{label}.{column}: invalid range bound')
                if isinstance(limit,float) and not math.isfinite(limit):
                    raise ValueError(f'{label}.{column}: nonfinite range bound')
                mask &= series.ge(limit) if bound=='min' else series.le(limit)
        elif isinstance(value,(list,tuple,set)):
            mask=series.isin(value)
        elif value is None:
            mask=series.isna()
        elif isinstance(value,(str,int,float,bool)):
            if isinstance(value,float) and not math.isfinite(value):
                raise ValueError(f'{label}.{column}: nonfinite filter')
            mask=series.eq(value)
        else:
            raise ValueError(f'{label}.{column}: unsupported filter value')
        frame=frame.loc[mask]
    return frame


def execute(csv_path, query: Query, *, subset: dict | None = None) -> TableAnswer:
    """Read a local CSV, filter subset then query, and run a fixed pandas operation."""
    from pathlib import Path
    import pandas as pd

    # pandas accepts HTTP/S3 URLs; deliberately restrict this offline agent to files.
    if str(csv_path).startswith(('\\\\','//')):
        raise ValueError('csv_path must be local, not a network share')
    path=Path(csv_path)
    if not path.is_file():
        raise ValueError('csv_path must be an existing local file')
    frame=pd.read_csv(path)
    _validate(query,frame.columns)
    frame=_filter(frame,subset if subset is not None else {},'subset')
    frame=_filter(frame,query.filters,'query.filters')
    def records(data):
        rows=data.astype(object).where(data.notna(),None).to_dict(orient='records')
        # Invalid numeric input still needs to be representable in audit JSON.
        return [{k:str(v) if isinstance(v,float) and not math.isfinite(v) else v
                 for k,v in record.items()} for record in rows]
    audit=records(frame.head(10))
    explanation=(f'subset={subset or {}}；filters={query.filters}；筛后{len(frame)}行；'
                 f'agg={query.agg}；metric={query.metric or "行数"}；group_by={query.group_by or "无"}。'
                 '未根据名称猜测国家/区域：结果包含筛选后全部行；如需仅国家，请以ID名单限定。')
    def answer(value=None,status='ok',candidates=None,note='',rows=None):
        return TableAnswer(value,query.agg,audit if rows is None else rows,
                           explanation+note,candidates or [],status)
    if frame.empty:
        return answer(status='empty')
    if query.agg=='diff':
        # 差值 = 第二个值 − 第一个值；逐组时先相减再按差值降序，绝不擅自求均值。
        column,(first,second)=next(iter(query.compare.items()))
        key=frame[column].astype(str)
        left=frame[key==str(first)]
        right=frame[key==str(second)]
        if left.empty or right.empty:
            return answer(status='empty',rows=records(frame),
                          note=f'对比列 {column} 中没有 {first} 或 {second}')
        left_values=pd.to_numeric(left[query.metric],errors='coerce')
        right_values=pd.to_numeric(right[query.metric],errors='coerce')
        if left_values.isna().any() or right_values.isna().any():
            return answer(status='ambiguous',candidates=records(pd.concat([left,right])),
                          note='差值列的取值不是数值，未静默忽略')
        left=left.assign(_diff_value=left_values.values)
        right=right.assign(_diff_value=right_values.values)
        if query.group_by:
            # 地区名会重名（Georgia/Punjab），按"帧内非常量列"当实体键，避免把两个同名地区并成一组。
            keys=[c for c in frame.columns
                  if c not in (query.metric,column) and frame[c].nunique(dropna=False)>1
                  and not pd.api.types.is_float_dtype(frame[c])]   # 浮点列是数值不是实体标识
            if not keys:
                keys=[query.group_by]
            wide=pd.concat([left.assign(_side='a'),right.assign(_side='b')])
            if wide.groupby(keys+['_side'],dropna=False)['_diff_value'].nunique().gt(1).any():
                return answer(status='ambiguous',candidates=records(pd.concat([left,right])),
                              note='同一实体在同一边有多个取值，差值不唯一')
            table=(wide.pivot_table(index=keys,columns='_side',values='_diff_value',aggfunc='first')
                   .dropna(subset=['a','b']))
            if table.empty:
                return answer(status='empty',note='两边分组没有交集')
            table=(table['b']-table['a']).to_frame(query.metric).reset_index()
            table=table.sort_values(query.metric,ascending=False)
            limit=query.top_k if query.top_k>0 else len(table)
            return answer(records(table.head(limit)),rows=records(pd.concat([left,right])),
                          note=f'按 {second}−{first} 的差值降序，保留前 {limit} 组。')
        if len(left)!=1 or len(right)!=1:
            return answer(status='ambiguous',candidates=records(pd.concat([left,right])),
                          note='对比两行的取值不唯一，请补充筛选条件')
        start=float(left_values.iloc[0]); end=float(right_values.iloc[0])
        difference=end-start
        if query.absolute:
            difference=abs(difference)
            note=f'相差 = |{second} − {first}| = |{end} − {start}| = {difference}'
        else:
            note=f'差值 = {second} − {first} = {end} − {start} = {difference}'
        return answer(difference,rows=records(pd.concat([left,right])),note=note)
    if query.group_by and frame[query.group_by].isna().any():
        return answer(status='ambiguous',candidates=records(frame[frame[query.group_by].isna()]),note='分组字段存在空值，未静默丢弃。')
    if query.agg=='lookup':
        if query.group_by:
            if frame.groupby(query.group_by).size().gt(1).any():
                return answer(status='ambiguous',candidates=records(frame),note='每组不止一行，lookup不唯一。')
            return answer(records(frame[[query.group_by,query.metric]]))
        if len(frame)!=1:
            return answer(status='ambiguous',candidates=records(frame),note='lookup不唯一，请补充年度、年龄、性别等条件。')
        value=records(frame[[query.metric]])[0][query.metric]
        if value is None:
            return answer(status='empty',note='唯一行的指标为空。')
        return answer(value)
    if query.agg=='count':
        if not query.group_by:
            return answer(int(len(frame)))
        grouped=frame.groupby(query.group_by,sort=True,dropna=False).size().reset_index(name='count')
        return answer(records(grouped))
    values=pd.to_numeric(frame[query.metric],errors='coerce')
    valid=values.map(lambda x: bool(pd.notna(x)) and math.isfinite(float(x)))
    if not valid.all():
        return answer(status='ambiguous',candidates=records(frame.loc[~valid]),note='指标含空值、非数值或无限值，未静默忽略。')
    frame=frame.copy()
    if query.agg=='sum' and pd.api.types.is_integer_dtype(values.dtype):
        # Object integers keep Python's exact arithmetic instead of int64 wraparound.
        values=values.astype(object)
    frame[query.metric]=values
    if query.group_by:
        if query.group_by==query.metric:
            raise ValueError('group_by must differ from metric')
        grouped=frame.groupby(query.group_by,sort=True,dropna=False)[query.metric]
        if query.agg=='topk':
            if grouped.nunique().gt(1).any():
                return answer(status='ambiguous',candidates=records(frame),note='每组有多个指标值；topk不会擅自选择均值或求和。')
            data=grouped.first().reset_index()
        else:
            data=getattr(grouped,query.agg)().reset_index()
    else:
        data=frame
    if query.agg in {'mean','sum'}:
        if query.group_by:
            if not data[query.metric].map(lambda x: math.isfinite(float(x))).all():
                return answer(status='ambiguous',note='聚合结果溢出，未返回无穷值。')
            return answer(records(data))
        from numpy import errstate
        with errstate(over='ignore',invalid='ignore'):
            value=getattr(values,query.agg)()
        value=value.item() if hasattr(value,'item') else value
        if not math.isfinite(float(value)):
            return answer(status='ambiguous',note='聚合结果溢出，未返回无穷值。')
        return answer(value)
    if query.agg in {'max','min'}:
        target=getattr(data[query.metric],query.agg)()
        if not query.group_by:
            selected=frame[frame[query.metric].eq(target)]
            return answer(target.item() if hasattr(target,'item') else target,
                          rows=records(selected))
        selected=data[data[query.metric].eq(target)]
        return answer(records(selected),note='并列结果全部保留。',rows=records(selected))
    # Descending topk includes every row tied at the cutoff.
    selected=data.nlargest(query.top_k,query.metric,keep='all')
    return answer(records(selected),note=f'降序前{query.top_k}名，截止位并列全部保留。',
                  rows=records(selected))

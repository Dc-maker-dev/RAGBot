"""Give the web writer stable evidence numbers without changing retrieval results."""
from dataclasses import is_dataclass, replace
from functools import wraps
import hashlib
import json
import re
from design_crane.insights import _cache_path

INTENTS={'evidence','development','character','compare','conditions','action','example','explore'}


def _publish(items):
    if not isinstance(items,dict):return
    if not all(isinstance(items.get(lang),list) and len(items[lang])>=2 and all(isinstance(q,str) and 5<=len(q)<=300 for q in items[lang][:2]) for lang in ('zh','en')):return
    tags=items.get('intents') or []
    if not isinstance(tags,list):tags=[]
    clean={lang:items[lang][:2] for lang in ('zh','en')}|{'intents':[key if isinstance(key,str) and key in INTENTS else 'explore' for key in tags[:2]]}
    from design_crane.stage_events import emit
    emit({'step':'suggestions','items':clean})


def recommendation_cache(owner,payload,result,items=None):
    key=hashlib.sha256(json.dumps([owner,payload.get('question'),payload.get('kb_ids'),result.get('answer')],ensure_ascii=False).encode()).hexdigest()
    path=_cache_path('followups-'+key)
    try:
        if items:
            path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(items,ensure_ascii=False),encoding='utf-8')
            return items
        if path.is_file():return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):pass
    return None


def numbered_writer(handlers, preferences=None):
    original=handlers.get('generate')
    if original is None:return handlers
    @wraps(original)
    def write(question,slots,context=None):
        context=dict(context or {})
        numbered=[]
        for index,row in enumerate(context.get('evidence') or [],1):
            if isinstance(row,dict):row={**row,'rank':index}
            elif is_dataclass(row):row=replace(row,rank=index)
            numbered.append(row)
        context['evidence']=numbered
        context['_web_numbered_citations']=True
        context['_web_suggestion_preferences']=[key for key in (preferences if isinstance(preferences,list) else []) if isinstance(key,str) and key in INTENTS][:3]
        text=original(question,slots,context)
        structured=re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip())
        if structured.startswith('{'):
            try:
                body,_=json.JSONDecoder().raw_decode(structured)
                if isinstance(body.get('answer'),str):
                    _publish(body.get('suggestions'))
                    return body['answer'].strip()
            except (ValueError,TypeError,AttributeError):pass
            raise ValueError('回答格式未完成，请重新尝试。')
        marker='\nRAGBOT_NEXT:'
        if marker in text:
            answer,raw=text.rsplit(marker,1)
            try:
                items,_=json.JSONDecoder().raw_decode(raw.strip())
                _publish(items)
            except (ValueError,TypeError,AttributeError):pass
            return answer.rstrip()
        return text
    write.__self__=getattr(original,'__self__',None)
    return {**handlers,'generate':write}

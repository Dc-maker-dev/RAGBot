"""Validated declarative profiles. Reading a profile never executes its references."""
from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from . import chunkers
from .doc_type import DOC_TYPES

PROFILE_DIR = Path(__file__).resolve().parents[1] / 'profiles'
_STRATEGIES = {'heading_tree':chunkers.heading_tree,'paragraph_pack':chunkers.paragraph_pack,
               'clause':chunkers.clause,'row':chunkers.row}
_PARAMS = {'heading_tree':{'max_chars':1,'overlap':0},
           'paragraph_pack':{'target_chars':1,'overlap_paras':0},'clause':{},'row':{'table_name':None}}
_METADATA = {'region','year','doc_type','authority','source_url','source_file',
             'para_start','para_end','parent_id','title','chapter','doc_id',
             'source','clause_no','module','version','table','metric'}


class _Loader(yaml.SafeLoader):
    pass


def _mapping(loader,node,deep=False):
    result = {}
    for k,v in node.value:
        key = loader.construct_object(k,deep=deep)
        if not isinstance(key,str):
            raise ValueError('YAML keys must be strings')
        if key in result:
            raise ValueError(f'duplicate YAML key: {key}')
        result[key] = loader.construct_object(v,deep=deep)
    return result


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,_mapping)


def _object(value, label, allowed, required=()):
    if not isinstance(value,dict):
        raise ValueError(f'{label} must be a mapping')
    for key in required:
        if key not in value:
            raise ValueError(f'missing {label}.{key}')
    if extra := set(value)-set(allowed):
        raise ValueError(f'{label}: invalid keys {sorted(extra)}')


def _strings(value,label,allowed=None):
    if not isinstance(value,list) or not all(isinstance(v,str) and v.strip() for v in value):
        raise ValueError(f'{label} must be a list of nonempty strings')
    if len(set(value)) != len(value) or (allowed is not None and set(value)-allowed):
        raise ValueError(f'{label}: duplicate or unsupported fields {value}')


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    version: int
    detect: dict
    chunk: dict
    metadata: dict
    retrieval: dict
    prompt: str
    judge: dict

    def chunker(self):
        strategy = self.chunk['strategy']
        if strategy not in _STRATEGIES:
            raise ValueError(f'chunk.strategy: unsupported {strategy}')
        return _STRATEGIES[strategy]


def load_profile(path) -> Profile:
    try:
        data = yaml.load(Path(path).read_text(encoding='utf-8-sig'),Loader=_Loader)
    except yaml.YAMLError as exc:
        raise ValueError(f'{path}: invalid YAML') from exc
    keys = ('id','name','version','detect','chunk','metadata','retrieval','prompt','judge')
    _object(data,'profile',keys,keys)
    if data['id'] not in DOC_TYPES:
        raise ValueError('profile.id: unsupported document type')
    for key in ('name','prompt'):
        if not isinstance(data[key],str) or not data[key].strip():
            raise ValueError(f'profile.{key}: nonempty string required')
    if type(data['version']) is not int or data['version']<1:
        raise ValueError('profile.version: positive integer required')
    chunk = data['chunk']
    _object(chunk,'chunk',('strategy','params','post'),('strategy',))
    strategy = chunk['strategy']
    if not isinstance(strategy,str) or strategy not in _STRATEGIES:
        raise ValueError(f'chunk.strategy: unsupported {strategy}')
    params = chunk.setdefault('params',{})
    _object(params,'chunk.params',_PARAMS[strategy])
    for key,value in params.items():
        minimum = _PARAMS[strategy][key]
        if minimum is None:
            valid = isinstance(value,str)
        else:
            valid = type(value) is int and value>=minimum
        if not valid:
            raise ValueError(f'chunk.params.{key}: invalid value {value!r}')
    post = chunk.get('post')
    if post not in (None,'merge_small') or (post == 'merge_small' and strategy != 'heading_tree'):
        raise ValueError('chunk.post: merge_small is only supported by heading_tree')
    metadata = data['metadata']
    _object(metadata,'metadata',('required','optional'),('required',))
    for key in ('required','optional'):
        _strings(metadata.setdefault(key,[]),f'metadata.{key}',_METADATA)
    if set(metadata['required']) & set(metadata['optional']):
        raise ValueError('metadata: required and optional fields overlap')
    detect = data['detect']
    _object(detect,'detect',('rules','need'),('rules','need'))
    _strings(detect['rules'],'detect.rules')
    if type(detect['need']) is not int or not 1<=detect['need']<=len(detect['rules']):
        raise ValueError('detect.need: outside rule count')
    retrieval = data['retrieval']
    _object(retrieval,'retrieval',('k','filters','compare','rerank_pool'),('k','filters','compare','rerank_pool'))
    for key in ('k','rerank_pool'):
        if type(retrieval[key]) is not int or retrieval[key]<1:
            raise ValueError(f'retrieval.{key}: positive integer required')
    if retrieval['rerank_pool']<retrieval['k'] or type(retrieval['compare']) is not bool:
        raise ValueError('retrieval: rerank_pool must cover k and compare must be bool')
    _strings(retrieval['filters'],'retrieval.filters',_METADATA)
    judge = data['judge']
    _object(judge,'judge',('engine','note','gold_set','calibration'),('engine',))
    if not all(isinstance(v,str) and v.strip() for v in judge.values()):
        raise ValueError('judge: values must be nonempty references/notes')
    return Profile(**data)


@lru_cache(maxsize=16)
def _registry(directory,signature):
    profiles = {}
    for filename,_ in signature:
        profile = load_profile(Path(directory)/filename)
        if profile.id in profiles:
            raise ValueError(f'duplicate profile.id: {profile.id}')
        profiles[profile.id] = profile
    return profiles


def resolve_by_type(type: str) -> Profile | None:
    directory = Path(PROFILE_DIR).resolve()
    signature = tuple((p.name,hashlib.sha256(p.read_bytes()).hexdigest())
                      for p in sorted(directory.glob('*.yaml')))
    return copy.deepcopy(_registry(str(directory),signature).get(type))

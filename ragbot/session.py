"""Explicit per-session entities; no global user state or answer-to-fact promotion."""
import copy
import re
from dataclasses import dataclass, field

from .contracts import IntentSlots, Target
from .intent import IntentDecision


@dataclass
class SessionState:
    targets: list[Target] = field(default_factory=list)
    field: str = ''
    conclusion: str = ''

    def update(self, slots: IntentSlots, conclusion: str = ''):
        if slots.needs_clarify:
            return
        self.targets = copy.deepcopy(slots.targets)
        self.field = slots.field
        self.conclusion = conclusion

    def resolve(self, decision: IntentDecision) -> IntentDecision:
        result = copy.deepcopy(decision)
        slots = result.slots
        if not slots.implicit_ref:
            return result
        if len(self.targets) != 1:
            slots.needs_clarify = True
            slots.clarify_question = '你指的是上一轮的哪个地区和年度？'
            result.path = 'clarify'
            return result
        previous = self.targets[0]
        if not slots.targets:
            slots.targets = [Target(previous.region, previous.year, 'memory')]
            result.slot_sources['targets.0.region'] = 'memory'
            result.slot_sources['targets.0.year'] = 'memory'
        else:
            for i, target in enumerate(slots.targets):
                if not target.region:
                    target.region = previous.region
                    result.slot_sources[f'targets.{i}.region'] = 'memory'
                if target.year is None:
                    target.year = previous.year
                    result.slot_sources[f'targets.{i}.year'] = 'memory'
        if not slots.field:
            slots.field = self.field
            result.slot_sources['field'] = 'memory'
        if not slots.field:
            # 上一轮也没问到具体事项（比如只问了"考试时限"而词表里没有），
            # 这时补全地区/年度也答不对——宁可问一句，不要拿别的事项顶上去。
            slots.needs_clarify = True
            slots.clarify_question = '你想问的是哪一项？比如报名时间、考试时限、报考条件。'
            result.path = 'clarify'
            return result
        slots.source = '+'.join(dict.fromkeys([slots.source, 'memory']))
        # 只要这一轮用上了记忆，就标记出来——上层据此把槽位拼回检索问句
        # （"那上海呢" 本身不含信息，直接拿去检索会召回该地区最泛的段落）。
        result.path = 'memory'
        # Only a narrow elliptical follow-up can be certified by the entity table.
        # Never override an LLM failure/conflict, relative date or multi-question ambiguity.
        if (decision.path == 'clarify' and not decision.error
                and not decision.signals.get('conflict')
                and decision.signals.get('question_marks', 0) <= 1
                and slots.intent == 'single_qa' and slots.field
                and re.fullmatch(r'(?:那|这|它).{0,12}呢[？?]?', slots.implicit_ref)
                and not re.search(r'今年|去年|明年|\d{2}年', slots.implicit_ref)):
            slots.needs_clarify = False
            slots.clarify_question = ''
            slots.confidence = .90
            result.path = 'memory'
            for key in ('intent', 'confidence', 'needs_clarify', 'clarify_question'):
                result.slot_sources[key] = 'memory'
        return result

    def clear(self):
        self.targets.clear()
        self.field = self.conclusion = ''

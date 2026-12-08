"""Facts supplied by ingest are read-only; preferences require explicit provenance."""
import copy
from dataclasses import dataclass
from types import MappingProxyType

from .session import SessionState


@dataclass(frozen=True)
class Preference:
    value: object
    provenance: str


class Memory:
    PREFERENCE_KEYS = frozenset({'region', 'verbosity', 'include_sources'})

    def __init__(self, facts=None):
        self._facts = copy.deepcopy(dict(facts or {}))
        self._preferences = {}
        self.session = SessionState()

    @property
    def facts(self):
        return MappingProxyType(copy.deepcopy(self._facts))

    def get_fact(self, key):
        return copy.deepcopy(self._facts.get(key))

    def set_preference(self, key, value, *, provenance, explicit=False, confirmed=False):
        if key not in self.PREFERENCE_KEYS:
            raise ValueError('Not a preference field')
        if not provenance or not isinstance(provenance, str) or not provenance.strip():
            raise ValueError('Provenance required')
        if not (explicit or confirmed):
            raise PermissionError('User instruction or confirmation required')
        if key == 'region' and not isinstance(value, str):
            raise ValueError('region must be text')
        if key == 'verbosity' and value not in ('brief', 'normal', 'detailed'):
            raise ValueError('Unknown verbosity')
        if key == 'include_sources' and type(value) is not bool:
            raise ValueError('include_sources must be bool')
        self._preferences[key] = Preference(copy.deepcopy(value), provenance)

    def preferences(self):
        return copy.deepcopy(self._preferences)

    def delete_preference(self, key):
        return self._preferences.pop(key, None) is not None

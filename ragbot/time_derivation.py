"""独立、显式许可的行测总时长推导；不接管数字原文门禁。"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlparse

FIELD = 'xingce_total_duration'
SUBJECT = r'(?:《?行政职业能力测验》?|行测)'
TIME_RANGE = re.compile(r'(?<!\d)(\d{1,2})[:：︰](\d{2})\s*[-–—－﹣−至]\s*'
                        r'(\d{1,2})[:：︰](\d{2})(?!\d)')
EXCLUDED = ('申论', '报名', '缴费', '公安', '专业', '职位', '岗位', '模块',
            '部分', '年龄', '满分', '题量', '分值', '资料分析', '判断推理', '几题')
_SOURCES_FILE = Path(__file__).resolve().parents[1] / 'data/SOURCES.md'
_DERIVATION_HOSTS_FILE = _SOURCES_FILE.with_name('derivation_hosts.json')
_EXTRA_APPROVED_HOSTS = ('cms.dtdjzx.gov.cn',)
_HOST_RULE = 'v1:source-note-prefix=省级原站|官方转载;exact-host;extra=cms.dtdjzx.gov.cn(user-2026-10-26)'


def _host_manifest_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def _approved_source_rows(raw: bytes) -> list[dict]:
    rows = []
    seen_extra = set()
    for line_number, line in enumerate(raw.decode('utf-8-sig').splitlines(), 1):
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) < 2 or not re.fullmatch(r'20\d{2}', cells[1]):
            continue
        if len(cells) not in (7, 8):
            raise ValueError(f'SOURCES表格列数错误：第{line_number}行')
        source_url = cells[5]
        if source_url.startswith('<') and source_url.endswith('>'):
            source_url = source_url[1:-1]
        parsed = urlparse(source_url)
        note = cells[7] if len(cells) == 8 else ''
        by_note = note.startswith(('省级原站', '官方转载'))
        by_extra = parsed.hostname in _EXTRA_APPROVED_HOSTS
        if not by_note and not by_extra:
            continue
        if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError(f'SOURCES已批准行URL无效：第{line_number}行')
        if by_extra:
            seen_extra.add(parsed.hostname)
        rows.append({'line': line_number, 'region': cells[0], 'year': int(cells[1]),
                     'doc_type': cells[2], 'source_url': source_url, 'hostname': parsed.hostname,
                     'source_note': note, 'authorization': 'source_note' if by_note else 'user_extra_exact_host'})
    if seen_extra != set(_EXTRA_APPROVED_HOSTS):
        raise ValueError('额外批准主机必须仍能反查SOURCES真实来源行')
    return rows


def _derivation_host_manifest(raw: bytes, generated_at: str) -> dict:
    rows = _approved_source_rows(raw)
    hosts = sorted({row['hostname'] for row in rows})
    if not isinstance(generated_at, str) or not generated_at:
        raise ValueError('来源清单缺少生成时间')
    data = {'schema_version': 1, 'sources_sha256': hashlib.sha256(raw).hexdigest(),
            'extraction_rule': _HOST_RULE, 'generated_at': generated_at,
            'extra_approved_hosts': list(_EXTRA_APPROVED_HOSTS),
            'entry_count': len(rows), 'host_count': len(hosts), 'hosts': hosts, 'rows': rows}
    data['payload_sha256'] = hashlib.sha256(_host_manifest_bytes(data)).hexdigest()
    return data


def _derivation_hosts() -> frozenset[str]:
    """每次复核来源与清单，不缓存一个可能已经被手改的许可结果。"""
    try:
        raw = _DERIVATION_HOSTS_FILE.read_bytes()
        data = json.loads(raw)
        sources = _SOURCES_FILE.read_bytes()
        if data.get('sources_sha256') != hashlib.sha256(sources).hexdigest():
            raise ValueError('SOURCES.md SHA不符，须用生成脚本另行重建清单')
        expected = _derivation_host_manifest(sources, data.get('generated_at'))
        if raw != _host_manifest_bytes(expected):
            raise ValueError('推导来源清单SHA/规范字节不符，禁止手改JSON')
        return frozenset(expected['hosts'])
    except (OSError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError('推导来源清单缺失或损坏，禁止回退来源门禁') from exc


@dataclass(frozen=True)
class TimeRangeEvidence:
    source_id: str
    source: str
    region: str
    year: int
    source_url: str
    quote: str
    start: str
    end: str
    minutes: int


@dataclass(frozen=True)
class TimeDerivation:
    field: str
    value: int
    unit: str
    formula: str
    evidence: tuple[TimeRangeEvidence, ...]


def duration_question(question: str) -> bool:
    return (any(s in question for s in ('行测', '行政职业能力测验'))
            and any(s in question for s in ('时长', '时限', '用时', '多少分钟', '多久'))
            and not any(s in question for s in EXCLUDED))


def time_ranges(records, *, region: str, year: int | None = None) -> tuple[TimeRangeEvidence, ...]:
    """只认明确主体的同日24小时制时间行；保留原文，不修补上午下午。"""
    approved_hosts = _derivation_hosts()
    found = []
    for record in records:
        parsed = urlparse(record.source_url or '')
        if (record.region != region or (year is not None and record.year != year)
                or not record.id or record.year < 2000
                or record.doc_type not in {'公告', '大纲', '报考指南'}
                or parsed.scheme not in {'https', 'http'}
                or parsed.hostname not in approved_hosts
                or parsed.username is not None or parsed.password is not None
                or any(s in record.section for s in ('例题', '公安', '专业', '申论'))):
            continue
        intro = re.split(r'【?例题|【例\s*\d', record.text, maxsplit=1)[0]
        for line in intro.splitlines():
            if (not re.search(SUBJECT, line)
                    or any(s in line for s in EXCLUDED + ('不', '否', '跨日', '次日', '例如',
                                                        '可能', '假设', '调整', '另行', '分别'))):
                continue
            matches = list(TIME_RANGE.finditer(line))
            if len(matches) != 1:
                continue
            match = matches[0]
            remaining = line[:match.start()] + '@' + line[match.end():]
            date = r'(?:20\d{2}年)?(?:\d{1,2}月\d{1,2}日)?\s*(?:(?:上午|下午|晚上)[:：]?)?'
            if not re.fullmatch(r'\s*(?:' + date + r'\s*@\s*' + SUBJECT + r'|'
                                + SUBJECT + r'(?:考试时间(?:为)?|[:：])?\s*' + date
                                + r'\s*@)[。.]?\s*', remaining):
                continue
            sh, sm, eh, em = map(int, match.groups())
            if max(sh, eh) > 23 or max(sm, em) > 59:
                continue
            if ('下午' in line or '晚上' in line) and min(sh, eh) < 12:
                continue
            if '上午' in line and max(sh, eh) >= 12:
                continue
            minutes = (eh * 60 + em) - (sh * 60 + sm)
            if not 0 < minutes <= 240 or len(re.findall(SUBJECT, line)) != 1:
                continue
            found.append(TimeRangeEvidence(record.id, record.source, record.region,
                                          record.year, record.source_url, line,
                                          f'{sh:02d}:{sm:02d}', f'{eh:02d}:{em:02d}', minutes))
    return tuple(dict.fromkeys(found))


def derive_duration(question: str, records, *, region: str, year: int | None = None,
                    enabled: bool = False) -> TimeDerivation | None:
    if not enabled or not duration_question(question):
        return None
    years = {int(y) for y in re.findall(r'(?<!\d)20\d{2}(?!\d)', question)}
    if len(years) > 1 or (years and year is not None and year not in years):
        return None
    if years and year is None:
        year = next(iter(years))
    records = tuple(records)
    scoped = tuple(r for r in records if r.region == region and (year is None or r.year == year))
    if len({r.year for r in scoped}) != 1:
        return None
    evidence = time_ranges(scoped, region=region, year=year)
    if not evidence or len({e.minutes for e in evidence}) != 1:
        return None
    minutes = evidence[0].minutes
    explicit = []
    for record in scoped:
        for match in re.finditer(SUBJECT + r'[^。；\n]{0,50}?考试时限(?:为)?\s*(\d+)\s*分钟', record.text):
            explicit.append(int(match[1]))
    if any(value != minutes for value in explicit):
        return None
    e = evidence[0]
    return TimeDerivation(FIELD, minutes, '分钟',
                          f'{e.start}–{e.end} → {minutes}分钟', evidence)

"""知识库加载 —— 打开向量库，并把所有片段读出来（BM25 需要全量片段）。

【元数据是本项目的地基】
每个片段都带 地区/年度/文种 标签，检索时才能按地区过滤、按年度排序。
标签不是手工标的，是 `scripts/ingest.py` 从**文件路径**反推出来的 ——
所以「放对文件夹、起对文件名」比什么都重要。

【2026-09-17 起换了库】
以前加载的是教程自带的南瓜书预建库，现在加载的是我们自己采集的行测语料。
换库靠 `config.VECTOR_DB_DIR`，代码一行没改。
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List
from collections import OrderedDict
import logging
import threading

from langchain_chroma import Chroma

import json

from .config import EMBED_MODEL, PARENT_STORE_FILE, VECTOR_DB_DIR
from .embeddings import build_embeddings
from .kb import FULL_DIM, KBMeta, _query_dim, collection_exists, discover_kbs, find_kb


@dataclass
class Doc:
    """一个知识库片段。"""
    id: str
    text: str
    source: str          # 文件名，如「大纲_广东2026.txt」
    section: str         # 条款位置，如「三、报考条件」
    region: str = ""     # 地区：广东 / 国考 / …
    year: int = 0        # 年度
    doc_type: str = ""   # 文种：公告 / 大纲
    authority: str = ""  # 发布机构（引用时必须标）
    source_url: str = "" # 政府原始网页（点击溯源）
    parent_id: str = ""
    section_order: int = 0
    # 字段索引不放进 dataclass：corpus_sha 用 asdict() 算，加字段会改历史指纹。


@dataclass
class ParentDoc:
    id: str
    text: str
    source: str
    section: str
    region: str = ""
    year: int = 0
    doc_type: str = ""
    authority: str = ""
    source_url: str = ""


@lru_cache(maxsize=1)
def get_store() -> Chroma:
    """打开默认向量库。@lru_cache 保证整个程序只加载一次。"""
    return Chroma(
        persist_directory=str(VECTOR_DB_DIR),
        embedding_function=build_embeddings(),
    )


# ---------------------------------------------------------------------------
# 多库能力（T4）：按 kb_id 打开「非默认」库。默认库仍走 get_store()，行为不变。
# ---------------------------------------------------------------------------
_OPENED: "OrderedDict[str, Chroma]" = OrderedDict()
_OPEN_LIMIT = 2   # 同时常驻的热库上限；BM25 是全量索引，库多了内存扛不住
_OPEN_LOCK = threading.Lock()   # 并发问答时，换库表必须串行，否则会重复打开/重复淘汰


def build_embeddings_for(meta: KBMeta):
    """给一个库配它自己的 embedding 函数（维度 / 投影跟库走，不跟全局 RAGBOT_DIM 走）。"""
    from .embeddings import ProjectedEmbeddings, ZhipuEmbeddings

    if meta.dim and meta.dim != FULL_DIM:
        if not meta.projection or not Path(meta.projection).exists():
            raise FileNotFoundError(
                f"库 {meta.kb_id} 是 {meta.dim} 维但没有投影矩阵：{meta.projection or '(缺)'}"
            )
        return ProjectedEmbeddings(projection=meta.projection)
    return ZhipuEmbeddings()


def get_store_for(kb_id: str) -> Chroma:
    """按 id 打开一个知识库。

    - 打开前校验身份：维度 / embed 模型对不上 → 抛 ValueError，不静默打开；
    - 有限常驻：最多热 _OPEN_LIMIT 个，多的按 LRU 关闭。
    """
    meta = find_kb(kb_id)
    if meta is None:
        available = [m.kb_id for m in discover_kbs()]
        raise KeyError(f"未知知识库：{kb_id}（可用库：{available}）")

    problems = meta.problems_for_query(EMBED_MODEL, _query_dim())
    if problems:
        raise ValueError(f"库 {kb_id} 与当前查询侧不配套：{'；'.join(problems)}")

    # 打开前先查 collection 在不在：Chroma 打开不存在的 collection 会静默新建空集合，
    # 于是「库能开、但 0 条」。简爱库建在自定义的 `jane` 下，不查就会踩这个坑。
    name = meta.collection_name or "langchain"
    if collection_exists(Path(meta.path), name) is False:
        raise ValueError(
            f"库 {kb_id} 里没有 collection「{name}」；检查 kb_meta.json 的 collection_name"
        )

    with _OPEN_LOCK:
        if kb_id in _OPENED:
            _OPENED.move_to_end(kb_id)
            return _OPENED[kb_id]

    # 打开库可能要好几百毫秒，放在锁外面；并发下可能都打开一次，后面只留一个
    store = Chroma(
        persist_directory=meta.path,
        embedding_function=build_embeddings_for(meta),
        collection_name=name,
    )
    # 开着之后核对条数与切片指纹：只报警、不中断——policy 老库有 2 条历史差，
    # 硬抛异常会让整条主线打不开；真正的空库/错库前面已经拦过了。
    try:
        actual = store._collection.count()
    except Exception:                                            # noqa: BLE001
        actual = 0
    for problem in meta.problems_for_store(actual) + meta.chunker_drift():
        logging.getLogger(__name__).warning("知识库 %s：%s", kb_id, problem)

    with _OPEN_LOCK:
        if kb_id in _OPENED:            # 别人先打开了，用他那份，自己这份丢掉
            _OPENED.move_to_end(kb_id)
            return _OPENED[kb_id]
        _OPENED[kb_id] = store
        while len(_OPENED) > _OPEN_LIMIT:
            _OPENED.popitem(last=False)   # 关掉最久没用过的
        return store


def _parse_fields(raw) -> dict:
    """Chroma 的 metadata 只能存标量，字段索引是 JSON 字符串；坏数据当空处理。"""
    if not raw or not isinstance(raw, str):
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _docs_from_raw(raw) -> List[Doc]:
    """把 Chroma 的 get() 结果转成 Doc 列表。单库 / 多库共用这一份解析。"""
    docs = []
    for i, text in enumerate(raw["documents"]):
        m = raw["metadatas"][i] or {}
        docs.append(
            Doc(
                id=raw["ids"][i],
                text=text,
                source=m.get("source_file") or short_source(m.get("source", "未知")),
                section=m.get("section", "-"),
                region=m.get("region", ""),
                year=int(m.get("year", 0) or 0),
                doc_type=m.get("doc_type") or m.get("profile", ""),
                authority=m.get("authority", ""),
                source_url=m.get("source_url", ""),
                parent_id=m.get("parent_id", ""),
                section_order=int(m.get("section_order", 0) or 0),
            )
        )
        docs[-1].fields = _parse_fields(m.get("fields"))
    return docs


@lru_cache(maxsize=1)
def get_all_docs() -> List[Doc]:
    """把所有片段读进内存（默认库）。

    BM25 是"词频统计"算法，不像向量检索那样有索引可用，
    它需要看到全部文本才能算分，所以必须全量读出来。
    """
    return _docs_from_raw(get_store().get(include=["documents", "metadatas"]))


@lru_cache(maxsize=4)
def get_all_docs_for(kb_id: str) -> List[Doc]:
    """读**指定库**的全部片段（多库用）。与 get_all_docs 同一套解析，只是换库。"""
    return _docs_from_raw(get_store_for(kb_id).get(include=["documents", "metadatas"]))


def _read_parents_file(path: Path) -> dict[str, ParentDoc]:
    """读一份父章节索引。默认库 / 指定库共用。"""
    if not path.exists():
        raise FileNotFoundError(f"父章节索引不存在：{path}，请重建向量库")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or not isinstance(payload.get("parents"), dict):
        raise ValueError("父章节索引 schema 无效")
    out = {}
    for parent_id, item in payload["parents"].items():
        out[parent_id] = ParentDoc(
            id=parent_id,
            text=item["text"],
            source=item.get("source_file", "未知"),
            section=item.get("section", "-"),
            region=item.get("region", ""),
            year=int(item.get("year", 0) or 0),
            doc_type=item.get("doc_type") or item.get("profile", ""),
            authority=item.get("authority", ""),
            source_url=item.get("source_url", ""),
        )
    return out


@lru_cache(maxsize=1)
def get_parent_docs() -> dict[str, ParentDoc]:
    """读取和当前向量库同批生成的父章节。"""
    return _read_parents_file(PARENT_STORE_FILE)


@lru_cache(maxsize=4)
def get_parent_docs_for(kb_id: str) -> dict[str, ParentDoc]:
    """读取**指定库**的父章节（多库用）：parents.json 跟库走，不跟全局走。"""
    meta = find_kb(kb_id)
    if meta is None:
        raise KeyError(f"未知知识库：{kb_id}")
    return _read_parents_file(Path(meta.path) / "parents.json")


def short_source(path: str) -> str:
    """把 '../../data_base/knowledge_db/pumkin_book/pumpkin_book.pdf' 变成 'pumpkin_book.pdf'。"""
    return Path(path).name


@lru_cache(maxsize=1)
def available_facets() -> tuple[List[str], List[int]]:
    """库里现在有哪些地区、哪些年度 —— 给界面做选择器用。

    从数据里现算，不写死。以后加了第三个省，界面自动就多一个选项。
    """
    docs = get_all_docs()
    regions = sorted({d.region for d in docs if d.region})
    years = sorted({d.year for d in docs if d.year})
    return regions, years


@lru_cache(maxsize=1)
def available_sources() -> List[str]:
    """库里现在有哪些**资料文件** —— 给界面做「来源清单」用。

    对应 NotebookLM 的那个交互：左侧列出所有来源，每个可以勾选启停。
    这里返回的是文件名列表，如 `['公告_广东2024.txt', '大纲_广东2024.txt', ...]`。
    """
    return sorted({d.source for d in get_all_docs() if d.source})


def doc_count() -> int:
    return len(get_all_docs())

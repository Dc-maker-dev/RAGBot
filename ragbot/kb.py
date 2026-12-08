# -*- coding: utf-8 -*-
"""知识库注册表与身份校验（T4）。

一个知识库 = 一个目录，目录里至少有 Chroma 的 `chroma.sqlite3`。

「身份」信息（`kb_meta.json`）只在**新库**里写；**老库**没有这个文件，就从
`build_meta.json` / `meta.json` 里能读到什么读什么，读不到就留默认值——
这样既不给现有 6 个库补文件，也能把它们登记进来。

身份的用途（方案 §1.5）：
- 打开前校验 embed 模型 / 维度 / 投影是否配套，配套才打开，否则**宁可拒绝**；
  维度对不上是灾难性的（Chroma 会静默给垃圾相似度或直接报错），要在打开前拦住；
- 语料变了（corpus_sha256 变）→ 上层缓存全部失效（见 cache.py，本模块只存身份）。

本模块只做「只读登记 + 校验」，不写任何现有数据文件。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .config import DATA_DIR, EMBED_MODEL, EMBED_DIM, PROJECT_ROOT

FULL_DIM = 2048                 # embedding-3 的原始维度
KB_META_FILE = "kb_meta.json"   # 新库的规范身份文件
CHROMA_FILE = "chroma.sqlite3"  # 判定「这是一个库」的标记


def _query_dim() -> int:
    """当前查询侧的实际向量维度：RAGBOT_DIM=0 → 2048，否则 = 那个数。"""
    return EMBED_DIM or FULL_DIM


@dataclass
class KBMeta:
    """一个知识库的身份。全部字段可缺省，缺省 = 未知（不参与强校验）。"""
    kb_id: str
    path: str
    profile: str = ""            # 文档类型：policy_notice / literary / …（§1.3）
    embed_model: str = ""        # 建库时的 embed 模型名
    dim: int = 0                 # 向量维度；0 = 未知
    collection_name: str = ""    # Chroma collection 名；空 = 默认 langchain
    projection: str = ""         # 投影矩阵路径（空 = 不降维）
    corpus_sha256: str = ""      # 语料身份；一变缓存全失效
    chunker: str = ""            # 切片策略名
    chunker_sha256: str = ""     # 切片算法指纹：算法改了但语料没改，靠它发现
    chunk_count: int = 0
    parents_count: int = 0
    built_at: str = ""
    description: str = ""
    display_name: str = ""       # 中文显示名；界面用这个，避免把 kb_id 甩给用户
    owner: str = ""              # 创建者 user_id；空 = 历史库/未归属
    shared: bool = False         # True = 所有登录账号可读；只有管理员可改

    def problems_for_query(self, query_embed_model: str = "", query_dim: int = 0) -> list[str]:
        """拿这个库去服务「当前查询侧」之前，先问一句：配套吗？返回问题清单，空 = 可用。"""
        problems: list[str] = []
        if self.embed_model and query_embed_model and self.embed_model != query_embed_model:
            problems.append(f"库 embed 模型 {self.embed_model} ≠ 当前查询侧 {query_embed_model}")
        if self.dim and query_dim and self.dim != query_dim:
            problems.append(f"库维度 {self.dim} ≠ 当前查询侧维度 {query_dim}（会静默产生垃圾相似度）")
        return problems

    def problems_for_store(self, actual_count: int) -> list[str]:
        """开库后核对条数：库被重建过、或者元数据过期，条数会对不上。"""
        if not actual_count:
            return [f"collection 里 0 条（kb_meta 记录 {self.chunk_count} 条），库是空的"]
        if self.chunk_count and actual_count != self.chunk_count:
            return [f"实际 {actual_count} 条 ≠ kb_meta 记录 {self.chunk_count} 条（可能重建过）"]
        return []

    def chunker_drift(self) -> list[str]:
        """语料没变、切片算法变了——corpus_sha256 查不出来，这里能。"""
        if not self.chunker_sha256:
            return []
        try:
            from .chunkers import fingerprint
        except Exception:                                        # noqa: BLE001
            return []
        now = fingerprint()
        if now == self.chunker_sha256:
            return []
        return [f"库由切片器 {self.chunker_sha256} 建，当前代码是 {now}（建议重建）"]


def _id_for_dir(kb_dir: Path) -> str:
    """给库起一个稳定 id：在 data/ 下用相对路径，否则用目录名。"""
    try:
        rel = kb_dir.resolve().relative_to(DATA_DIR.resolve())
        return str(rel).replace("\\", "/")
    except ValueError:
        return kb_dir.name


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_kb_meta(kb_dir: Path) -> KBMeta:
    """读一个库的身份：优先 kb_meta.json，其次 build_meta.json / meta.json，再退默认。"""
    kb_dir = Path(kb_dir)
    meta = KBMeta(kb_id=_id_for_dir(kb_dir), path=str(kb_dir))

    canonical = _read_json(kb_dir / KB_META_FILE)
    if canonical:
        meta.kb_id = canonical.get("kb_id") or meta.kb_id
        meta.profile = canonical.get("profile", "")
        meta.embed_model = canonical.get("embed_model", "")
        meta.dim = int(canonical.get("dim", 0) or 0)
        meta.collection_name = canonical.get("collection_name", "")
        meta.projection = canonical.get("projection", "")
        meta.corpus_sha256 = canonical.get("corpus_sha256", "")
        meta.chunker = canonical.get("chunker", "")
        meta.chunker_sha256 = canonical.get("chunker_sha256", "")
        meta.chunk_count = int(canonical.get("chunk_count", 0) or 0)
        meta.parents_count = int(canonical.get("parents_count", 0) or 0)
        meta.built_at = canonical.get("built_at", "")
        meta.description = canonical.get("description", "")
        meta.display_name = canonical.get("display_name", "")
        return meta

    # 老库：从既有文件里捡能用的字段
    build = _read_json(kb_dir / "build_meta.json")
    meta.chunk_count = int(build.get("chunks", 0) or 0)
    meta.parents_count = int(build.get("parents", 0) or 0)

    side = _read_json(kb_dir / "meta.json")   # 降维库的 meta.json
    meta.dim = int(side.get("dim", 0) or 0)
    meta.corpus_sha256 = side.get("library_sha256", "")
    meta.built_at = side.get("built_at", "")
    # 降维库（build_db_dim 产物）用的是 n_chunks 字段，不是 chunk_count
    if not meta.chunk_count:
        meta.chunk_count = int(side.get("n_chunks", 0) or 0)
    if meta.dim and meta.dim != FULL_DIM:
        meta.projection = side.get("projection", "") or _locate_projection(meta.dim)
    return meta


def _locate_projection(dim: int) -> str:
    """降维库的投影矩阵按约定放在 data/dim<dim>/projection.npy。"""
    candidate = DATA_DIR / f"dim{dim}" / "projection.npy"
    return str(candidate) if candidate.exists() else ""


def _resolve_kb_dir(entry_dir: str) -> Path:
    """清单里的 dir 可以是绝对路径，也可以是相对项目根的路径。"""
    p = Path(entry_dir)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _read_manifest(manifest_path: Path) -> dict:
    return _read_json(manifest_path) if manifest_path.exists() else {}


def collection_exists(kb_dir: Path, name: str) -> bool | None:
    """检查库里有没有这个 collection。None = 查不了（不是 chroma 库或读失败）。

    为什么要在打开前查：Chroma 打开一个不存在的 collection 会**静默新建一个空的**，
    于是「库能打开、但 0 条」——这正是简爱库踩过的坑（它建在自定义的 `jane` 下）。
    """
    sqlite = Path(kb_dir) / CHROMA_FILE
    if not sqlite.exists():
        return None
    import sqlite3

    try:
        con = sqlite3.connect(f"file:{sqlite}?mode=ro", uri=True)
        row = con.execute("select 1 from collections where name = ?", (name,)).fetchone()
        con.close()
        return row is not None
    except Exception:
        return None


def _discover_by_scan() -> list[KBMeta]:
    """兜底：只认带 kb_meta.json 的目录（注册过的库），不扫 chroma.sqlite3。

    扫 sqlite 会把 data/vector_db/ 下那一堆 backup / previous / candidates 目录
    也当成库——那些是中间产物，不是能切换的库。所以兜底也只认「有身份文件」的。
    """
    found: dict[Path, KBMeta] = {}
    for meta_file in DATA_DIR.rglob(KB_META_FILE):
        found[meta_file.parent] = load_kb_meta(meta_file.parent)
    return sorted(found.values(), key=lambda m: m.kb_id)


def discover_kbs(manifest_path: Path | None = None) -> list[KBMeta]:
    """列出可切换的库。**清单优先**：data/kb_registry.json 是唯一权威来源，
    清单里的 kb_id / profile / description 会覆盖目录推导值。
    没有清单时退回「只扫带 kb_meta.json 的目录」。"""
    manifest_path = Path(manifest_path or (DATA_DIR / "kb_registry.json"))
    data = _read_manifest(manifest_path)
    if not data.get("kbs"):
        return _discover_by_scan()

    metas: list[KBMeta] = []
    for entry in data["kbs"]:
        meta = load_kb_meta(_resolve_kb_dir(entry["dir"]))
        if entry.get("kb_id"):
            meta.kb_id = entry["kb_id"]
        if entry.get("profile"):
            meta.profile = entry["profile"]
        if entry.get("description"):
            meta.description = entry["description"]
        if entry.get("display_name"):
            meta.display_name = entry["display_name"]
        meta.owner = str(entry.get("owner") or "")
        meta.shared = bool(entry.get("shared"))
        metas.append(meta)
    return sorted(metas, key=lambda m: m.kb_id)


def find_kb(kb_id: str, manifest_path: Path | None = None) -> KBMeta | None:
    """按 id 找一个库。找不到返回 None（不抛异常，交给上层决定怎么报）。"""
    for meta in discover_kbs(manifest_path):
        if meta.kb_id == kb_id:
            return meta
    return None

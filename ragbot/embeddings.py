"""向量化（Embedding）—— 把文字变成一串数字，机器才能算"像不像"。

用的是智谱的 embedding-3 模型：在云端算，本地不用下载模型，所以没显卡也能跑。
"""
import os
from typing import List

from langchain_core.embeddings import Embeddings
from zhipuai import ZhipuAI

from .config import EMBED_MODEL


class ZhipuEmbeddings(Embeddings):
    """智谱向量模型。继承 LangChain 的 Embeddings 接口，这样 Chroma 能直接用。

    必须实现两个方法：
      embed_documents -> 一次处理一批文档（建库时用）
      embed_query     -> 处理一个问题（检索时用）
    """

    def __init__(self, api_key: str | None = None):
        # 超时（2026-11-18）：SDK 默认无超时，一次 embed 挂住会让检索永远不返回。
        # 建库时是批量调用，给 60 秒；正常单条 <1 秒。
        self.api_key = api_key or ""
        self._key = ""
        self.client = None

    def _client(self):
        # Key 可能来自请求上下文（用户自己的 Key）；缓存开库时不能把 Key 固定死。
        from .credentials import current_api_key

        # 单测会用 __new__ 注入一个假 client；没有 _key 说明不是正常构造的实例。
        if not hasattr(self, "_key") and getattr(self, "client", None) is not None:
            return self.client
        key = self.api_key or current_api_key()
        if key and (key != getattr(self, "_key", "") or getattr(self, "client", None) is None):
            self.client = ZhipuAI(api_key=key, timeout=60.0, max_retries=1)
            self._key = key
        if getattr(self, "client", None) is None:
            raise RuntimeError("没有配置智谱 API Key：请在设置里填写，或在 .env 里设置 ZHIPUAI_API_KEY")
        return self.client

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        """批量向量化。智谱单次最多 64 条，所以分批送。"""
        result = []
        for i in range(0, len(texts), 64):
            batch = texts[i : i + 64]
            resp = self._client().embeddings.create(model=EMBED_MODEL, input=batch)
            result.extend(item.embedding for item in resp.data)
        return result

    def embed_query(self, text: str) -> List[float]:
        """把一个问题变成向量。"""
        return self.embed_documents([text])[0]


class ProjectedEmbeddings(Embeddings):
    """降维包装：基座向量乘上拟合好的投影矩阵（只旋转、不减均值）。

    为什么不是 PCA：检索用余弦/L2，只关心方向。PCA 会先减去全体均值再旋转，
    把方向也改了 —— 实测掉 4.7 个点；只做旋转则 2048→256 维一点不掉。
    （见 experiments/probe_dim_reduction.py）

    投影矩阵必须和降维库一起冻结：库是 `E @ P`，查询也必须 `q @ P`，
    任何一边漏了都会静默降级。
    """

    def __init__(self, base=None, projection=None):
        import numpy as np

        self.base = base or ZhipuEmbeddings()
        self.P = np.load(projection).astype("float32")

    def _apply(self, vectors: List[List[float]]) -> List[List[float]]:
        import numpy as np

        arr = np.asarray(vectors, dtype="float32")
        if arr.shape[1] != self.P.shape[0]:
            raise ValueError(f"向量维度 {arr.shape[1]} 与投影矩阵 {self.P.shape} 不匹配")
        return (arr @ self.P).tolist()

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._apply(self.base.embed_documents(texts))

    def embed_query(self, text: str) -> List[float]:
        return self._apply([self.base.embed_query(text)])[0]


def build_embeddings() -> Embeddings:
    """按 `RAGBOT_DIM` 决定用原样还是降维。默认原样，不改变现有行为。"""
    from .config import DIM_PROJECTION_FILE, EMBED_DIM

    if not EMBED_DIM:
        return ZhipuEmbeddings()
    if DIM_PROJECTION_FILE is None or not DIM_PROJECTION_FILE.exists():
        raise FileNotFoundError(
            f"RAGBOT_DIM={EMBED_DIM} 但找不到投影矩阵 {DIM_PROJECTION_FILE}；"
            "先跑 experiments/build_dim_projection.py 和 build_db_dim.py"
        )
    return ProjectedEmbeddings(projection=DIM_PROJECTION_FILE)

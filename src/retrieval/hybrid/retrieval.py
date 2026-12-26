"""Hybrid retrieval: BM25 keyword route + vector semantic route, fused and ranked.

Design (mirrors the reference pipeline):

* ``BM25`` scores literal overlap (keyword hits, model numbers, API names).
* ``HashEmbedder`` is an offline, deterministic stand-in for a real BGE-M3 /
  sentence encoder; the embedding interface is the same, so swapping in a real
  model does not touch the fusion code.
* ``weighted_fuse`` / ``rrf`` combine the two routes; the LLM rerank is an
  optional ``reranker`` callback on top of the top-k shortlist.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field


def tokenize(text: str) -> list[str]:
    """Whitespace / punctuation split for Latin words, CJK char + bigrams for Chinese."""
    lower = text.lower()
    tokens = re.findall(r"[a-z0-9]+", lower)
    cjk = re.findall(r"[\u4e00-\u9fff]", lower)
    tokens.extend(cjk)
    tokens.extend(cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1))
    return tokens


# --------------------------------------------------------------------- BM25
class BM25:
    """Pure-Python Okapi BM25. Fit on a corpus, score one query."""

    def __init__(self, k1: float = 1.2, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._doc_len: list[int] = []
        self._tf: list[dict[str, int]] = []
        self._df: dict[str, int] = {}
        self._n = 0
        self._avgdl = 0.0

    def fit(self, documents: list[list[str]]) -> "BM25":
        self._doc_len = [len(tokens) for tokens in documents]
        self._tf = [dict(__import__("collections").Counter(tokens)) for tokens in documents]
        self._n = len(documents)
        self._avgdl = sum(self._doc_len) / self._n if self._n else 0.0
        self._df = {}
        for tf in self._tf:
            for term in tf:
                self._df[term] = self._df.get(term, 0) + 1
        return self

    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        return math.log(1 + (self._n - df + 0.5) / (df + 0.5))

    def score(self, query: list[str]) -> list[float]:
        scores: list[float] = []
        for tf, dl in zip(self._tf, self._doc_len):
            score = 0.0
            for term in query:
                if term not in tf:
                    continue
                freq = tf[term]
                denom = freq + self.k1 * (1 - self.b + self.b * dl / self._avgdl)
                score += self._idf(term) * (freq * (self.k1 + 1)) / denom
            scores.append(score)
        return scores


# ----------------------------------------------------------------- embedder
class HashEmbedder:
    """Deterministic offline bag-of-words vector stand-in for a real encoder.

    Real deployment plugs a BGE-M3 / sentence-transformer encoder here;
    ``embed`` and ``cosine`` keep the same signature.
    """

    def __init__(self, dim: int = 128) -> None:
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in tokenize(text):
            vector[hash(token) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0:
            return vector
        return [v / norm for v in vector]

    @staticmethod
    def cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)


# ------------------------------------------------------------------ fusion
def _minmax(values: list[float]) -> list[float]:
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        return [0.0] * len(values)
    return [(v - lo) / (hi - lo) for v in values]


def weighted_fuse(
    bm25_scores: list[float],
    vec_scores: list[float],
    w_bm25: float = 0.7,
    w_vec: float = 0.3,
) -> list[float]:
    """Normalize both routes to [0, 1], then take a weighted blend.

    Score scales are incompatible (BM25 unbounded, cosine in [-1, 1]), so
    blending raw numbers would let BM25 dominate by default.
    """
    bm = _minmax(bm25_scores)
    vc = _minmax([max(0.0, s) for s in vec_scores])
    return [w_bm25 * b + w_vec * v for b, v in zip(bm, vc)]


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion: rank-only, no score normalization needed."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: -item[1])


# --------------------------------------------------------------- retriever
@dataclass
class Hit:
    doc_id: int
    text: str
    score: float
    bm25: float
    vec: float


class HybridRetriever:
    """Keyword + semantic two-route retrieval with a shortlist for reranking."""

    def __init__(self, documents: list[str], embedder: HashEmbedder | None = None) -> None:
        self.documents = list(documents)
        self.embedder = embedder or HashEmbedder()
        self.bm25 = BM25().fit([tokenize(doc) for doc in self.documents])
        self._vecs = [self.embedder.embed(doc) for doc in self.documents]

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        mode: str = "weighted",
    ) -> list[Hit]:
        q_vec = self.embedder.embed(query)
        vec_scores = [self.embedder.cosine(q_vec, v) for v in self._vecs]
        bm_scores = self.bm25.score(tokenize(query))

        if mode == "rrf":
            bm_rank = sorted(range(len(self.documents)), key=lambda i: -bm_scores[i])
            vec_rank = sorted(range(len(self.documents)), key=lambda i: -vec_scores[i])
            order = [doc_id for doc_id, _ in rrf([bm_rank, vec_rank])]
        else:
            fused = weighted_fuse(bm_scores, vec_scores)
            order = sorted(range(len(self.documents)), key=lambda i: -fused[i])

        hits: list[Hit] = []
        for i in order[:top_k]:
            hits.append(Hit(doc_id=i, text=self.documents[i], score=0.0, bm25=bm_scores[i], vec=vec_scores[i]))
        if mode != "rrf":
            fused = weighted_fuse(bm_scores, vec_scores)
            for hit, score in zip(hits, [fused[i] for i in order[:top_k]]):
                hit.score = score
        return hits

    def rerank(self, hits: list[Hit], reranker) -> list[Hit]:
        """Top-k shortlist handed to an optional LLM reranker; desc by its score."""
        scored = reranker(hits)
        return sorted(scored, key=lambda hit: -hit.score)

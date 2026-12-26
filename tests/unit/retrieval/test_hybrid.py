from src.retrieval.hybrid import HybridRetriever, rrf, weighted_fuse

CORPUS = [
    "GPU 显存带宽 1.2TB/s，显存容量 24GB",
    "深度学习训练需要大量显存和算力",
    "Python 函数用于数据处理与批量计算",
    "2026 年城市物流配送路线规划与调度",
]


def test_bm25_ranks_keyword_hit_first():
    retriever = HybridRetriever(CORPUS)
    hits = retriever.retrieve("GPU 显存", top_k=3)
    assert hits[0].doc_id == 0
    assert hits[0].bm25 > hits[1].bm25


def test_weighted_fuse_scores_are_normalized():
    fused = weighted_fuse([3.0, 0.1, 0.0], [0.8, 0.2, 0.0])
    assert min(fused) >= 0.0
    assert max(fused) <= 1.0


def test_rrf_merges_two_routes():
    bm_rank = [0, 1, 3, 2]
    vec_rank = [1, 0, 2, 3]
    ranking = rrf([bm_rank, vec_rank])
    ids = [doc_id for doc_id, _ in ranking]
    assert ids[0] in (0, 1)
    assert set(ids) == set(range(4))


def test_retrieve_returns_top_k_with_routes():
    retriever = HybridRetriever(CORPUS)
    hits = retriever.retrieve("Python 函数", top_k=2)
    assert len(hits) == 2
    assert hits[0].doc_id == 2
    for hit in hits:
        assert 0.0 <= hit.vec <= 1.0

"""Hybrid RAG retriever combining BM25, TF-IDF cosine vector similarity, RRF fusion, and domain tag reranking."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..config import ROOT


def tokenize(text: str) -> list[str]:
    """Tokenize mixed Chinese/English text using unigrams, bigrams, and ASCII words."""
    if not text:
        return []
    lowered = text.lower()
    tokens: list[str] = []
    tokens.extend(re.findall(r"[a-z0-9_.-]+", lowered))
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", lowered)
    for run in cjk_runs:
        for ch in run:
            tokens.append(ch)
        for idx in range(len(run) - 1):
            tokens.append(run[idx : idx + 2])
    return tokens


@dataclass(frozen=True)
class KnowledgeDoc:
    doc_id: str
    title: str
    category: str
    tags: dict
    content: str
    tokens: tuple[str, ...]


class HybridKnowledgeRetriever:
    """In-process hybrid retriever (BM25 + Dense TF-IDF Vector + RRF + Metadata Rerank)."""

    def __init__(self, knowledge_path: Path | None = None):
        self.knowledge_path = knowledge_path or (ROOT / "data" / "knowledge" / "ice_sop_and_cases.json")
        raw_items = json.loads(self.knowledge_path.read_text(encoding="utf-8"))
        self.docs: list[KnowledgeDoc] = []
        for item in raw_items:
            full_text = f"{item['title']} {item['category']} {item['content']}"
            self.docs.append(
                KnowledgeDoc(
                    doc_id=item["doc_id"],
                    title=item["title"],
                    category=item["category"],
                    tags=item.get("tags", {}),
                    content=item["content"],
                    tokens=tuple(tokenize(full_text)),
                )
            )
        self._build_index()

    def _build_index(self) -> None:
        self.n_docs = len(self.docs)
        self.doc_tfs = [Counter(doc.tokens) for doc in self.docs]
        self.doc_lens = [len(doc.tokens) for doc in self.docs]
        self.avg_dl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0

        df: Counter[str] = Counter()
        for tf in self.doc_tfs:
            for term in tf:
                df[term] += 1

        self.bm25_idf = {
            term: math.log(1.0 + (self.n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }
        self.tfidf_idf = {
            term: math.log((1.0 + self.n_docs) / (1.0 + freq)) + 1.0
            for term, freq in df.items()
        }

        self.doc_vectors: list[dict[str, float]] = []
        self.doc_norms: list[float] = []
        for tf in self.doc_tfs:
            vec = {term: (1.0 + math.log(count)) * self.tfidf_idf[term] for term, count in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self.doc_vectors.append(vec)
            self.doc_norms.append(norm)

    def _bm25_score(self, query_tokens: list[str], idx: int, k1: float = 1.5, b: float = 0.75) -> float:
        tf = self.doc_tfs[idx]
        dl = self.doc_lens[idx]
        score = 0.0
        for term in query_tokens:
            freq = tf.get(term, 0)
            if freq == 0:
                continue
            idf = self.bm25_idf.get(term, 0.0)
            denom = freq + k1 * (1.0 - b + b * dl / self.avg_dl)
            score += idf * (freq * (k1 + 1.0)) / denom
        return score

    def _vector_cosine(self, query_tokens: list[str], idx: int) -> float:
        q_tf = Counter(query_tokens)
        q_vec = {
            term: (1.0 + math.log(cnt)) * self.tfidf_idf[term]
            for term, cnt in q_tf.items()
            if term in self.tfidf_idf
        }
        if not q_vec:
            return 0.0
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        d_vec = self.doc_vectors[idx]
        dot = sum(weight * d_vec.get(term, 0.0) for term, weight in q_vec.items())
        return dot / (q_norm * self.doc_norms[idx])

    def search(
        self,
        query: str,
        risk_level: str | None = None,
        evidence_state: str | None = None,
        road_type: str | None = None,
        top_k: int = 3,
    ) -> list[dict]:
        query_tokens = tokenize(query)
        if not query_tokens and not risk_level and not evidence_state:
            return []

        bm25_scores = [self._bm25_score(query_tokens, i) for i in range(self.n_docs)]
        vec_scores = [self._vector_cosine(query_tokens, i) for i in range(self.n_docs)]

        bm25_order = sorted(range(self.n_docs), key=lambda i: bm25_scores[i], reverse=True)
        vec_order = sorted(range(self.n_docs), key=lambda i: vec_scores[i], reverse=True)
        bm25_rank = {doc_idx: rank + 1 for rank, doc_idx in enumerate(bm25_order)}
        vec_rank = {doc_idx: rank + 1 for rank, doc_idx in enumerate(vec_order)}

        rrf_k = 60.0
        candidates = []
        for idx, doc in enumerate(self.docs):
            rrf = (1.0 / (rrf_k + bm25_rank[idx])) + (1.0 / (rrf_k + vec_rank[idx]))
            tag_boost = 0.0
            if risk_level and risk_level in doc.tags.get("risk_levels", []):
                tag_boost += 0.015
            if evidence_state and evidence_state in doc.tags.get("evidence_states", []):
                tag_boost += 0.015
            if road_type and road_type in doc.tags.get("road_types", []):
                tag_boost += 0.008
            final_score = rrf + tag_boost
            candidates.append({
                "doc_id": doc.doc_id,
                "citation": f"[{doc.doc_id}]",
                "title": doc.title,
                "category": doc.category,
                "content": doc.content,
                "bm25_score": round(bm25_scores[idx], 4),
                "vector_score": round(vec_scores[idx], 4),
                "rrf_score": round(final_score, 6),
            })

        candidates.sort(key=lambda item: item["rrf_score"], reverse=True)
        return candidates[: max(1, min(top_k, 8))]

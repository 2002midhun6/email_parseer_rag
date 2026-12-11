"""Step 1 of the query phase: find the evidence for a question.

Three searches over the email's eligible chunks (thread + latest extraction run), all read
from Postgres, so results are the same after a restart:

1. Vector search  - question embedded with the SAME Gemini model and settings as the chunks.
2. Keyword search - Postgres full-text search (OR of the question's key terms).
3. Exact tokens   - numbers, years and labels such as "2024-25" or "Figure 2" that must
                    match literally (embeddings are weak at exact numbers).

The three rankings are merged with Reciprocal Rank Fusion. Every message of the email
thread is always included (in date order), because scope and instructions come from the
conversation and the latest message can override earlier ones.
"""
import re
from dataclasses import dataclass, field
from functools import reduce
from operator import or_

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import Q

from ..services import embeddings

RRF_K = 60
_STOP = set("""a an and are as at be by can confirm do does for from give has have how identify in is it its
of on or our report show state that the their them these this to use using was what when where which
who why will with without would""".split())


@dataclass
class Evidence:
    chunk: object
    score: float = 0.0
    ranks: dict = field(default_factory=dict)       # {"vector": 1, "keyword": 4, "exact": 2}
    always_included: bool = False


def key_terms(question):
    words = re.findall(r"[A-Za-z][A-Za-z\-]{2,}", question)
    return [w.lower() for w in words if w.lower() not in _STOP]


def exact_tokens(question):
    """Literal tokens worth matching exactly: years, periods, numbers, figure/note labels."""
    tokens = set(re.findall(r"\b\d{4}-\d{2}\b|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d+(?:\.\d+)?%?", question))
    tokens |= {m.group(0) for m in re.finditer(r"\b(?:Figure|Table|Note|Chart)\s+\d+[A-Za-z]?\b", question, re.I)}
    tokens |= set(re.findall(r'"([^"]{3,80})"', question))
    return sorted(t for t in tokens if len(t) >= 2)


def _vector_ranking(email, question, limit):
    results = embeddings.search(email, question, top_k=limit)
    return [(chunk.id, score) for score, chunk in results]


def _keyword_ranking(chunks, question, limit):
    terms = key_terms(question)
    if not terms:
        return []
    query = reduce(or_, [SearchQuery(t, config="english") for t in terms])
    rows = (chunks.annotate(rank=SearchRank(SearchVector("embedding_text", config="english"), query))
            .filter(rank__gt=0).order_by("-rank").values_list("id", "rank")[:limit])
    return list(rows)


def _exact_ranking(chunks, question, limit):
    tokens = exact_tokens(question)
    if not tokens:
        return []
    hits = {}
    for t in tokens:
        for cid in chunks.filter(embedding_text__icontains=t).values_list("id", flat=True)[:200]:
            hits[cid] = hits.get(cid, 0) + 1
    return sorted(hits.items(), key=lambda kv: -kv[1])[:limit]


def retrieve(email, question, top_k=None):
    """Return (evidence list, diagnostics). Thread messages first (oldest -> latest), then
    document chunks by fused score."""
    top_k = top_k or settings.QUERY_TOP_K
    chunks = embeddings.eligible_chunks(email)
    pool = top_k * 3

    rankings = {
        "vector": _vector_ranking(email, question, pool),
        "keyword": _keyword_ranking(chunks, question, pool),
        "exact": _exact_ranking(chunks, question, pool),
    }
    fused = {}
    for name, ranking in rankings.items():
        for rank, (cid, _score) in enumerate(ranking, start=1):
            ev = fused.setdefault(cid, {"score": 0.0, "ranks": {}})
            ev["score"] += 1.0 / (RRF_K + rank)
            ev["ranks"][name] = rank

    by_id = {c.id: c for c in chunks.filter(Q(id__in=fused.keys()) | Q(kind="email_message"))
             .select_related("thread_message")}
    thread = sorted((c for c in by_id.values() if c.kind == "email_message"),
                    key=lambda c: (c.thread_message.chronological_index if c.thread_message else 0, c.chunk_index))
    docs = sorted((cid for cid in fused if cid in by_id and by_id[cid].kind != "email_message"),
                  key=lambda cid: -fused[cid]["score"])[:top_k]

    evidence = [Evidence(c, fused.get(c.id, {}).get("score", 0.0), fused.get(c.id, {}).get("ranks", {}), True)
                for c in thread]
    evidence += [Evidence(by_id[cid], fused[cid]["score"], fused[cid]["ranks"]) for cid in docs]
    diagnostics = {
        "eligible_chunks": chunks.count(),
        "candidates": {name: len(r) for name, r in rankings.items()},
        "key_terms": key_terms(question),
        "exact_tokens": exact_tokens(question),
        "thread_messages_included": len(thread),
        "document_chunks_included": len(docs),
    }
    return evidence, diagnostics

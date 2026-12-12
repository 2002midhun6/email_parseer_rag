"""Embedding stage: turn every eligible chunk into a vector with Google Gemini and store it.

Eligible chunks = the email's thread chunks + the chunks of the latest extraction run
(complete or partial) of each approved attachment. Older, superseded runs are not embedded.

Guarantees:
- One request item per chunk (gemini-embedding-2 merges a plain list of strings into ONE
  vector, so each text is wrapped as its own Content).
- Documents and questions use Google's documented prefixes for gemini-embedding-2
  (task_type is not supported by that model).
- Text that could exceed the model's input limit is refused, never silently truncated.
- Already-embedded chunks with unchanged text are skipped: safe to re-run, no duplicates.
- After writing, vectors are read back from the database and checked (count, size, norm, hash),
  and the eligible and embedded chunk populations are reconciled by ID.
- Vectors live in a pgvector column. Search is exact kNN inside PostgreSQL (cosine distance,
  no ANN index), so every vector is compared and the true nearest chunks are always found.
"""
import hashlib
import json
import logging
import os
import time
from pathlib import Path

import numpy as np
from django.conf import settings
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone
from pgvector.django import CosineDistance

from ..models import Chunk, ChunkEmbedding, EmailAttachment, ExtractionRun

logger = logging.getLogger(__name__)

# How each supported Gemini embedding model is driven. Documents and questions must be embedded
# the same way the model expects, or search quality drops.
#  - gemini-embedding-2: no task_type support; Google's documented text prefixes; auto-normalised.
#  - gemini-embedding-001: task_type RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY; vectors are only
#    normalised at 3072 dims, so they are normalised here; input limit reported as 2,048 tokens,
#    so the guard is set well below that (Google would silently truncate longer text).
MODEL_PROFILES = {
    "gemini-embedding-2": {
        "doc_format": "title|text v1", "query_prefix": "task: question answering | query: ",
        "doc_task": None, "query_task": None, "normalize": False, "max_chars": 20000,
    },
    "gemini-embedding-001": {
        "doc_format": "task_type RETRIEVAL_DOCUMENT v1", "query_prefix": "",
        "doc_task": "RETRIEVAL_DOCUMENT", "query_task": "RETRIEVAL_QUERY", "normalize": True, "max_chars": 6000,
    },
}
MAX_INPUT_CHARS = 20000            # absolute ceiling for any model


def profile(model=None):
    model = model or settings.EMBEDDING_MODEL
    if model not in MODEL_PROFILES:
        raise EmbeddingError(f"Unsupported embedding model '{model}'. Supported: {', '.join(MODEL_PROFILES)}")
    return MODEL_PROFILES[model]


class EmbeddingError(Exception):
    pass


def _client():
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise EmbeddingError("GEMINI_API_KEY is not set in .env")
    from google import genai
    return genai.Client(api_key=key)


def document_input(chunk, model=None):
    if profile(model)["doc_task"]:                       # task_type models: the chunk text as is
        return chunk.embedding_text                     # (its header already names source/section/pages)
    title = " > ".join(chunk.section_path) if chunk.section_path else "none"
    return f"title: {title} | text: {chunk.embedding_text}"


def query_input(question, model=None):
    return f"{profile(model)['query_prefix']}{question}"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _estimate_tokens(texts):
    return sum(len(t) for t in texts) // 4 + 1        # ~4 characters per token for English


class _Pacer:
    """Keep the request rate under a tokens-per-minute budget (free-tier rate limits), so batches
    are spread out instead of sent back to back and rejected with 429."""

    def __init__(self, tokens_per_minute):
        self.tpm = tokens_per_minute
        self.sent = []                                  # (monotonic time, tokens) in the last 60 s

    def wait(self, tokens):
        if self.tpm <= 0:
            return
        while True:
            now = time.monotonic()
            self.sent = [(t, n) for t, n in self.sent if now - t < 60]
            used = sum(n for _, n in self.sent)
            if not self.sent or used + tokens <= self.tpm:
                self.sent.append((now, tokens))
                return
            time.sleep(max(0.5, 60 - (now - self.sent[0][0])))   # until the oldest request ages out


_pacer = None


def _get_pacer():
    global _pacer
    if _pacer is None or _pacer.tpm != settings.EMBEDDING_TOKENS_PER_MINUTE:
        _pacer = _Pacer(settings.EMBEDDING_TOKENS_PER_MINUTE)
    return _pacer


def _suggested_delay(exc):
    """Google's 429 response may say how long to wait (RetryInfo.retryDelay, e.g. '37s')."""
    try:
        for d in (exc.details or {}).get("error", {}).get("details", []):
            if "retryDelay" in d:
                return float(str(d["retryDelay"]).rstrip("s"))
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def _call(client, texts, model, dims, attempts=8, task_type=None):
    """Embed a batch; one vector per text. Paced to the token budget; retries rate limits and
    server errors, waiting as long as Google asks (or with exponential backoff)."""
    from google.genai import errors, types
    contents = [types.Content(parts=[types.Part(text=t)]) for t in texts]
    config = types.EmbedContentConfig(output_dimensionality=dims, task_type=task_type)
    tokens = _estimate_tokens(texts)
    delay = 10
    for attempt in range(1, attempts + 1):
        _get_pacer().wait(tokens)
        try:
            resp = client.models.embed_content(model=model, contents=contents, config=config)
            vectors = [e.values for e in resp.embeddings]
            if len(vectors) != len(texts):
                raise EmbeddingError(f"asked for {len(texts)} vectors, got {len(vectors)}")
            return vectors
        except errors.APIError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            if not retryable or attempt == attempts:
                raise EmbeddingError(f"Gemini API error {exc.code}: {exc.message}") from exc
            wait = _suggested_delay(exc) or delay
            logger.warning("Gemini %s (rate limit or server error), retry %s/%s in %.0fs",
                           exc.code, attempt, attempts - 1, wait)
            time.sleep(wait)
            delay = min(delay * 2, 90)


def _as_vector(values, dims, normalize=False):
    """Validate a model output and return it as float32 (the precision pgvector stores)."""
    v = np.asarray(values, dtype=np.float64)
    if v.shape != (dims,) or not np.all(np.isfinite(v)):
        raise EmbeddingError(f"bad vector: shape {v.shape}, expected ({dims},)")
    if normalize:
        n = np.linalg.norm(v)
        if n == 0:
            raise EmbeddingError("zero vector returned by the model")
        v = v / n
    return v.astype(np.float32)


def vector_hash(v):
    return hashlib.sha256(np.asarray(v, dtype=np.float32).tobytes()).hexdigest()


def eligible_chunks(email):
    """Thread chunks + chunks of the latest usable extraction run per approved attachment."""
    runs = []
    for att in email.attachments.filter(processing_status=EmailAttachment.ProcStatus.APPROVED):
        usable = att.extraction_runs.filter(status__in=[ExtractionRun.Status.COMPLETE, ExtractionRun.Status.PARTIAL])
        latest = usable.aggregate(m=Max("revision"))["m"]
        if latest is not None:
            runs.append(usable.get(revision=latest).id)
    return Chunk.objects.filter(email=email).filter(Q(run__isnull=True) | Q(run_id__in=runs))


def embed_email(email, model=None, dims=None, progress=None):
    model = model or settings.EMBEDDING_MODEL
    dims = dims or settings.EMBEDDING_DIMS
    started = time.monotonic()
    chunks = list(eligible_chunks(email).order_by("run_id", "chunk_index"))
    prof = profile(model)
    call_kw = {"task_type": prof["doc_task"]} if prof["doc_task"] else {}

    existing = {e.chunk_id: e for e in ChunkEmbedding.objects.filter(chunk__in=chunks, model=model, dims=dims)}
    todo, skipped = [], 0
    for c in chunks:
        text = document_input(c, model)
        if len(text) > min(MAX_INPUT_CHARS, prof["max_chars"]):
            raise EmbeddingError(f"chunk {c.id} is {len(text)} chars; refusing to let the model truncate it")
        prev = existing.get(c.id)
        if prev and prev.input_sha256 == _sha(text):
            skipped += 1
            continue
        todo.append((c, text))

    client = _client() if todo else None
    written = 0
    for start in range(0, len(todo), settings.EMBEDDING_BATCH):
        batch = todo[start:start + settings.EMBEDDING_BATCH]
        vectors = _call(client, [t for _, t in batch], model, dims, **call_kw)
        with transaction.atomic():                       # each batch commits whole or not at all
            for (c, text), values in zip(batch, vectors):
                v = _as_vector(values, dims, prof["normalize"])
                ChunkEmbedding.objects.update_or_create(
                    chunk=c, model=model, dims=dims,
                    defaults={"input_format": prof["doc_format"], "input_sha256": _sha(text),
                              "embedding": v, "vector_sha256": vector_hash(v)})
        written += len(batch)
        if progress:
            progress(written, len(todo))

    report = reconcile(email, model, dims)
    report.update(model=model, dims=dims, embedded_now=written, skipped_unchanged=skipped,
                  elapsed_seconds=round(time.monotonic() - started, 1))
    _write_receipt(email, report)
    return report


def reconcile(email, model, dims):
    """Compare eligible chunks with stored embeddings by ID and verify every stored vector."""
    eligible = {str(i) for i in eligible_chunks(email).values_list("id", flat=True)}
    rows = ChunkEmbedding.objects.filter(chunk__email=email, model=model, dims=dims)
    embedded, bad = set(), []
    for e in rows.iterator():
        v = np.asarray(e.embedding, dtype=np.float32)
        problems = []
        if v.shape != (dims,):
            problems.append(f"size {v.shape}")
        if vector_hash(v) != e.vector_sha256:
            problems.append("hash mismatch")
        if v.shape == (dims,) and abs(float(np.linalg.norm(v)) - 1.0) > 0.01:
            problems.append(f"norm {np.linalg.norm(v):.3f}")
        if problems:
            bad.append({"chunk_id": str(e.chunk_id), "problems": problems})
        embedded.add(str(e.chunk_id))
    missing = sorted(eligible - embedded)
    stale = sorted(embedded - eligible)          # vectors for chunks no longer eligible (old runs)
    return {
        "eligible_chunks": len(eligible), "embedded_chunks": len(embedded & eligible),
        "missing": missing, "not_eligible_but_embedded": stale, "invalid_vectors": bad,
        "complete": not missing and not bad,
    }


def _write_receipt(email, report):
    d = Path(settings.PRIVATE_STORAGE_ROOT).resolve() / "receipts"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"embedding_{email.id}.json"
    path.write_text(json.dumps({"stage": "embedding", "email_id": str(email.id),
                                "generated_at": timezone.now().isoformat(), **report}, indent=2))
    return path


# ---------- query side (used by retrieval) ----------

def embed_query(question, model=None, dims=None):
    model = model or settings.EMBEDDING_MODEL
    dims = dims or settings.EMBEDDING_DIMS
    prof = profile(model)
    call_kw = {"task_type": prof["query_task"]} if prof["query_task"] else {}
    values = _call(_client(), [query_input(question, model)], model, dims, **call_kw)[0]
    return _as_vector(values, dims, prof["normalize"])


def search(email, question, top_k=8, model=None, dims=None):
    """Exact kNN in PostgreSQL: cosine distance (pgvector `<=>`) to every stored vector of the
    email's eligible chunks, nearest first. No ANN index exists on the column, so the planner
    compares all of them: recall is 100%. Returns [(cosine similarity, chunk)]."""
    model = model or settings.EMBEDDING_MODEL
    dims = dims or settings.EMBEDDING_DIMS
    ids = eligible_chunks(email).values_list("id", flat=True)
    rows = ChunkEmbedding.objects.filter(chunk_id__in=ids, model=model, dims=dims)
    if not rows.exists():
        return []
    q = embed_query(question, model, dims)
    nearest = (rows.annotate(distance=CosineDistance("embedding", q))
               .order_by("distance", "chunk_id").select_related("chunk")[:top_k])
    return [(1.0 - float(r.distance), r.chunk) for r in nearest]

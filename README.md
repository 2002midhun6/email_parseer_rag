# Email-to-Answer Intelligence Pipeline

A Django application that takes an incoming email (`.eml`), safely extracts and scans its
attachments, reads scanned PDFs with OCR, indexes the content, and answers questions about the
email and its attachments with **source-grounded, verified answers** (every statement cites the
email message or the PDF page it comes from).

Built for the *Email-to-answer intelligence challenge*:
incoming email → attachment acquisition → malware scan → visual/native extraction → semantic
reconstruction → chunking → durable storage → indexing → retrieval → grounded answer →
verification and readback.

---

## How it works

```
 Upload page                       Web request (seconds)                      Worker (minutes)
 ───────────                       ─────────────────────                      ────────────────
 .eml file ──► validate ──► store original (SHA-256) ──► parse MIME + split thread
                                    │
                                    ├─► attachments ──► quarantine ──► magic-byte check
                                    │                   ──► ClamAV scan ──► hash re-check ──► approved
                                    └─► email thread chunks
                                                                     approved PDF ──► page accounting (254/254)
                                                                     ──► OCR (rotation fix, tables) ──► cleaning
                                                                     ──► structure-based chunking ──► stored
                                                                     ──► Gemini embeddings ──► pgvector
 Ask page
 ────────
 question ──► exact kNN (pgvector) + keyword (Postgres FTS) + exact tokens ──► RRF merge
          ──► top 12 document chunks + every email message ──► Gemini LLM (JSON answer)
          ──► verifier (citations, quoted values, calculations) ──► answer with page citations
```

| Stage | What it does | Main code |
|---|---|---|
| Upload & storage | Accepts an `.eml`, documents on their own (PDF, DOCX, XLSX, PPTX, images, TXT, CSV), or both (documents are then added to the email as attachments); stores every original byte-for-byte under a UUID with its SHA-256 | `core/forms.py`, `core/services/secure_storage.py` |
| Parsing | Headers, bodies, defects; splits the quoted thread into messages in date order | `core/services/email_parser.py`, `thread_parser.py` |
| Security | Every attachment and directly uploaded document: quarantine → magic bytes → ClamAV (fail closed) → hash check → approved | `core/services/email_processor.py`, `antivirus_scanner.py` |
| Page accounting | Counts pages with two libraries (must agree) and renders each page to PNG | `core/services/page_accounting.py` |
| Extraction | Native text or Tesseract OCR, rotation detection, paragraphs/headings; tables rebuilt from word layout (values aligned to their column headers, empty cells kept); printed page numbers read from the margins | `core/extraction/ocr.py`, `layout.py`, `sources.py` |
| Cleaning | Unicode/ligatures, de-hyphenation, number parsing (`(1,234)` = negative), header/footer removal | `core/extraction/cleaner.py` |
| Chunking | Structure-based: by heading/section, tables kept whole (headers repeated), no overlap, coverage check | `core/extraction/chunker.py` |
| Embedding | Gemini embeddings, paced for rate limits, verified on read-back | `core/services/embeddings.py` |
| Retrieval | Hybrid search merged with Reciprocal Rank Fusion; whole email thread always included | `core/querying/retriever.py` |
| Answering | Gemini with strict rules: evidence only, latest email overrides, cite pages | `core/querying/answerer.py` |
| Verification | Checks every citation, quoted value and calculation (recomputed in Python); gives each claim its document page, and finds the page for email-only claims whose values appear in the document | `core/querying/verifier.py` |
| Automation | Background worker: extraction → chunking → embedding after each upload | `core/services/worker.py` |

---

## Requirements

| Component | Version used | Notes |
|---|---|---|
| Python | 3.15 | other recent versions should work, not tested |
| PostgreSQL | 16 | with the **pgvector** extension (0.8.7) |
| ClamAV | 1.5 | `clamscan` on `PATH`, signatures updated with `freshclam` |
| Tesseract | 5.5 | with the `eng` and `osd` language data |
| Google Gemini API key | — | embeddings + answering; the free tier works (see limits below) |

On macOS (Homebrew):

```bash
brew install tesseract clamav
freshclam                       # download virus signatures (configure clamav first if asked)
```

### PostgreSQL + pgvector

pgvector must be installed **into** your PostgreSQL and enabled by a superuser. Enable it in
your database **and in `template1`**: Django's test runner creates a fresh database from
`template1`, and the app's database user is not expected to be a superuser.

```bash
git clone --branch v0.8.7 https://github.com/pgvector/pgvector.git
cd pgvector
make PG_CONFIG=/path/to/pg_config
sudo make install PG_CONFIG=/path/to/pg_config

psql -U postgres -d <your_db>  -c "CREATE EXTENSION IF NOT EXISTS vector;"
psql -U postgres -d template1  -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

> With the EDB installer for macOS (`/Library/PostgreSQL/16`), its `pg_config` points at an old
> macOS SDK. Add `PG_SYSROOT="$(xcrun --show-sdk-path)"` to both `make` commands.

---

## Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env            # then fill in the values (never commit .env)
python manage.py migrate
```

### Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | — | Django secret key (required) |
| `DEBUG` | — | `True` for local development |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | — | PostgreSQL connection |
| `GEMINI_API_KEY` | — | Google Gemini key (required for embedding and answering) |
| `EMBEDDING_MODEL` | `gemini-embedding-001` | or `gemini-embedding-2` |
| `EMBEDDING_DIMS` | `3072` | 768, 1536 or 3072; changing it requires re-embedding |
| `EMBEDDING_TOKENS_PER_MINUTE` | `20000` | request pacing for the free tier; `0` = no pacing |
| `AUTO_EMBED` | `true` | worker embeds automatically after extraction |
| `QUERY_LLM_MODEL` | `gemini-3.5-flash` | model that writes the answers |
| `EXTRACTION_ENGINE` | `tesseract` | `tesseract` (free, local); `auto`/`claude` need `ANTHROPIC_API_KEY` |
| `EXTRACTION_MAX_ATTEMPTS` | `3` | failed extraction attempts before the worker gives up |
| `EMBED_RETRY_SECONDS` | `300` | wait before retrying an email whose embedding failed |
| `EXTRA_PAGES` | `false` | `true` re-enables the email details page, security report and admin |

---

## Running

Two processes, in two terminals:

```bash
python manage.py runserver      # terminal 1: the website
python manage.py worker         # terminal 2: extraction, chunking and embedding
```

1. Open `http://127.0.0.1:8000/` and upload an `.eml` file.
2. You are taken to the **Ask** page for that email. A banner shows the index state:
   **Indexing** → **Ready** (or **Ready with gaps**, naming what is missing).
3. Ask your own question, or click one of the questions found in the latest email.

While indexing is incomplete, questions are held (with an *Ask anyway* option); such answers are
never shown as fully answered.

Only two pages are public: **Upload** and **Ask**. Set `EXTRA_PAGES=true` to also serve the email
details page, the security report and the Django admin.

### Reading an answer

- Citations appear as chips: green **`Email 3 · latest`** for email messages, blue **`pp. 228–229`**
  for PDF pages (PDF page positions, as shown in a PDF viewer). Click a chip to see the exact text.
- **Sources used** lists everything the answer relies on; **Retrieved evidence** shows all
  searched chunks.
- **Verification issues** means the verifier found a citation, quoted value or calculation that the
  cited source does not support; the answer is then marked *Partially answered*.

### Management commands

| Command | Purpose |
|---|---|
| `worker [--once]` | run the background pipeline (or process what is waiting, then exit) |
| `account_pages --email <id>` | count and render PDF pages |
| `extract --email <id> [--pages 1-5]` | OCR, clean and chunk (a `--pages` run is marked partial) |
| `embed --email <id> [--search "..."]` | embed chunks; optionally run a test search |
| `ask --email <id> "question"` / `--from-email` | answer one question, or every `Qn.` in the email |
| `split_threads`, `recover_stuck_emails` | rebuild thread messages; recover emails left "processing" |

---

## Tests

```bash
python manage.py test core
```

71 tests cover thread splitting, page accounting, OCR rotation, cleaning, chunking, embedding
(including exact-kNN equivalence and the absence of approximate indexes), the worker (retries,
recovery, locking), index status, the verifier and the public pages. Tests that need external
services mock them; no API calls are made.

---

## Design decisions

- **Original preserved, everything hashed.** The EML, each attachment, each page image and each
  vector carry a SHA-256 that is re-checked before use.
- **Fail closed.** Only an explicit ClamAV "clean" approves a file; a scanner error or timeout
  keeps it in quarantine. A virus in one attachment does not stop the others.
- **Structure-based chunking.** Chunks follow headings, paragraphs and tables, so no embedding
  model is needed to chunk and tables are never split from their headers.
- **Exact kNN, no ANN index.** Every vector is compared, so recall is 100%. At this scale it is
  fast, and 3072-dimension vectors exceed pgvector's 2,000-dimension HNSW/IVFFlat limit anyway.
- **Hybrid retrieval.** Embeddings are weak at exact years, note numbers and figures, so keyword
  and exact-token search run alongside vector search (no extra API cost).
- **Whole email thread in every prompt.** Later messages can withdraw earlier instructions
  (e.g. Core Department vs. Departmental Group figures); the model always sees all of them in order.
- **Verified answers.** Document facts must cite a PDF page; quoted values must appear in the cited
  text; calculations are recomputed with `Decimal`. Failures are shown, not hidden.

---

## Known limitations

- **Tables in scanned PDFs** are read row by row from OCR gaps; column headers are not detected,
  so table chunks are marked uncertain. Grid detection (e.g. OpenCV) would improve this.
- **Charts:** only printed text and labels are read; values drawn as bars or lines are not.
- **OCR uncertainty:** low-confidence readings are kept and flagged, not corrected.
- **Duplicate uploads are not detected:** uploading the same email again repeats OCR and
  embedding (and spends API quota).
- **Gemini free-tier quotas:** when the daily quota is used up, Google asks for a wait of many
  hours and the worker currently sleeps for that time; stop it and restart after the reset.
- **Speed:** `clamscan` reloads its signature database on every scan (~1 minute); a 254-page
  scanned PDF takes several minutes to OCR on a laptop.
- **Page numbers** in citations are PDF page positions, not the numbers printed on the pages.

---

## Security notes

- Secrets live only in `.env` (git-ignored); `.env.example` contains no values.
- Uploaded files are stored outside any web-served folder, under random UUID names, with
  owner-only permissions; the user's filename never reaches a file path.
- Model output is rendered with `textContent` only, never as HTML.

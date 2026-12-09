# ContractBuddy

Ask questions about a PDF or Word contract and open the passage behind the answer.

![ContractBuddy with the payment clause highlighted beside its cited answer](samples/contract-review.png)

## Why I built it

Finding a payment deadline or a termination clause in a long contract takes time.
Even after getting an answer, I still want to find the wording it came from.
I built ContractBuddy to learn how to get from a document upload to an answer
with a source I can check. That meant working through text extraction, search,
and what happens when indexing fails or a worker stops.

- Upload PDF and DOCX files, track processing status, and retry failed jobs.
- Ask about one document, a selection, or your whole library. Open cited passages
  and download the original file.
  The search scope stays selected while a document is reindexing.
- Run a separate clause analysis for details such as parties, obligations, and
  missing clauses. The report identifies whether it used rules or a hosted model.
  PDF and DOCX reports share their original with the document library.

## Run locally

Use Python 3.12 and Node.js 22.12 or newer. The local setup uses SQLite and can
answer with quoted passages without a Groq key. The first upload needs access
to Hugging Face if the embedding model is missing from the cache.

Run these commands from the repository root on Windows.

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

On macOS or Linux, use `test -f .env || cp .env.example .env` for the first
command and `.venv/bin/python` for the last two.

Open [localhost:8000](http://localhost:8000), create an account, and upload the
[sample agreement](samples/service-agreement.pdf). Once it is ready, ask
“What are the payment terms?” and open the source attached to the answer.

For frontend development, leave FastAPI running and run `npm --prefix frontend run dev`
from the repository root. Open [localhost:5173](http://localhost:5173). Vite proxies
`/api` to FastAPI during development. FastAPI serves the compiled build at port 8000.

### Docker and database migrations

With Docker Compose installed, create `.env` from `.env.example` and run the command
below from the repository root.

```sh
docker compose up --build
```

Compose builds the React assets and starts FastAPI, PostgreSQL, Qdrant, and Redis.
FastAPI serves the UI and API on the same origin. Compose binds the app to
`127.0.0.1:8000` and persists the database, index, uploads, and model cache.
The API entrypoint runs Alembic before starting. For separately managed
PostgreSQL, set `DATABASE_URL` and run `python -m alembic upgrade head` from
`backend/` with the virtual environment active. SQLite sets up its schema at startup.

Set `WEB_CONCURRENCY=2` in `.env` to try multiple API workers.
Use a shared PostgreSQL database, upload directory, Qdrant collection, and
embedding configuration. Use one worker with SQLite.

For a hosted install, put an HTTPS reverse proxy in front of the API and allow SSE
responses to stream through it. Set `APP_ENV=production`, a random `JWT_SECRET`,
and `CORS_ORIGINS` for your hostname. Supply a URL-safe `POSTGRES_PASSWORD` on a
fresh Compose install. An existing database volume keeps its current password.
Keep the backing services private and check `/health` after startup.

## Architecture

```mermaid
flowchart LR
    Browser[React workspace] --> API[FastAPI]
    API --> SQL[(PostgreSQL or SQLite)]
    API --> Redis[(Redis)]
    API --> Files[Private uploads]
    SQL -->|Pending documents| Worker[Indexing worker]
    Worker -->|Read originals| Files
    Worker -->|Write vectors| Vectors[(Qdrant or SQL vectors)]
    Worker -->|Update status| SQL
    API -->|Vector search| Vectors
    API -->|Optional hosted answers| Groq[Groq]
```

| Technology | What it does here |
| --- | --- |
| Python, FastAPI, Uvicorn | API, static file serving, and background worker lifecycle |
| SQLAlchemy and Alembic | Async data access and PostgreSQL schema migrations |
| PostgreSQL and SQLite | Application records and keyword retrieval. SQLite supports local development |
| PyMuPDF and python-docx | Extract PDF text and read Word paragraphs and tables |
| Sentence Transformers and Qdrant | Generate embeddings locally and search them in Qdrant. The local setup stores vectors in SQL |
| Redis | Rate limiting and access-token revocation |
| Groq | Optional hosted answers and clause extraction. The app can answer with excerpts locally |
| React, TypeScript, Vite, Tailwind CSS | Workspace, typed API client, uploads, chat, and citation navigation |
| Docker Compose | Runs the app together with PostgreSQL, Qdrant, and Redis |

### From upload to index

1. The upload handler checks the file type, size, and account quota. It stores the
   original privately and saves a `queued` record. An identical file can reuse
   an existing document in the same account.
2. A worker reads PDF text blocks and ruled tables or Word headings and table rows.
   Numbered clauses stay together across consecutive PDF pages when they fit.
   Oversized clauses split into passages that share the same clause number.
3. The worker saves passages and embeds them in batches. It sets the document to
   `ready` after the vector writes finish. Failed jobs report an error and can be retried.

### From question to cited answer

1. The API checks the account and conversation scope. Search only considers
   owned, ready documents.
2. A reference such as `Section 4.2(b)` restricts the search to that clause and its subclauses.
   For comparisons, retrieval and prompt construction reserve room for each requested clause.
   General questions use vector search and BM25 ranking over a keyword shortlist.
   Reciprocal Rank Fusion combines the lists. The local cross-encoder can rerank
   up to 25 candidates and keep five passages by default.
3. Each hosted answer point needs a source ID and a verbatim quote. The app
   checks the quote and adds the clause number and PDF page or page range from
   the source. Dates, amounts, and deadlines use complete quoted sentences or
   table rows. Clicking the citation highlights the quote in the reader.
   When there is insufficient evidence, the app says so. If the provider fails
   or the answer fails validation, the app can fall back to quoted excerpts.

For existing documents, open the document library and choose **Reindex** to
rebuild clause metadata or refresh vectors after changing the embedding model
or its pinned revision. PostgreSQL installations need the latest Alembic
migration before starting the app.

### Engineering decisions

- **Hybrid search.** Keyword search can catch clause numbers and exact terms.
  Embeddings help when the question uses different wording. Rank fusion gives
  both searches a say without comparing their raw scores.
- **Evidence and access.** The user’s account scopes both SQL and vector queries.
  The app treats retrieved text as untrusted data and gives the model no tools
  or database access. With Groq enabled, the provider receives the question and
  selected excerpts for chat. Passwords use bcrypt, and refresh tokens are
  stored as hashes and rotated on use. The browser keeps tokens in session storage.
  Protected API responses use `no-store`. React renders answer text without raw
  HTML and FastAPI restricts scripts and styles to the app's origin.
- **Recovery.** Document state lives in SQL. A PostgreSQL advisory lock coordinates
  workers for each document and uses an extra connection during processing.
  After a worker stops, another can claim the job and repeat vector writes using
  stable IDs. SQL and Qdrant commit independently. SQL controls when a document
  is searchable and tracks file and vector deletions for retry.
- **Short database sessions.** Retrieval returns each SQL connection to the pool once
  its query finishes. Embedding, reranking, and answer generation can take longer
  than a SQL read, especially when a model is loading.

### Data and code layout

A user owns documents, conversations, refresh tokens, and clause-analysis reports.
Documents have passages. Conversations store messages and citations. Clause-analysis
reports keep file versions so an original can be analyzed again. New PDF and
DOCX reports reuse a library document in the same account and count its file
toward the quota once. Delete the linked reports before deleting their library
document. Existing reports keep their original files and can still be reanalyzed.
SQL stores these relationships and Qdrant stores vectors and their lookup metadata.

```text
backend/
  app/
    api/             HTTP routes
    services/        Uploads, indexing, retrieval, and answers
    models/          SQLAlchemy records
    schemas/         Request and response validation
    db/              Storage clients and Alembic migrations
    providers/       Embedding and answer providers
  tests/             API, storage, retrieval, and worker tests
frontend/
  src/               React pages, review components, and typed API client
  tests/             API client and browser workflows
samples/             Demo contract
```

## Configuration

Start from [.env.example](.env.example). It enables a working local setup.
Keep real keys and database credentials in the environment or a private `.env`.

| Setting | Example or purpose |
| --- | --- |
| `APP_ENV`, `JWT_SECRET`, `CORS_ORIGINS` | For an HTTPS deployment, set `APP_ENV=production`, use a random signing secret of at least 32 characters, and set allowed origins |
| `DATABASE_URL` | `sqlite+aiosqlite:///./contractbuddy.db` locally. Use a `postgresql+asyncpg://` DSN for PostgreSQL |
| `VECTOR_STORE`, `QDRANT_URL`, `QDRANT_COLLECTION`, `QDRANT_API_KEY` | Use `sql` locally and `qdrant` in Compose. Set the collection and key when your Qdrant setup needs them |
| `REDIS_URL` | Empty is allowed locally. Redis is required in production mode |
| `GROQ_API_KEY`, `GROQ_MODEL` | Leave the key empty for quoted excerpts. Set a key to enable hosted generation |
| `UPLOAD_DIR`, `MAX_UPLOAD_SIZE_MB`, `USER_STORAGE_QUOTA_MB`, `INGESTION_MAX_RETRIES` | Private upload path, upload limits, and indexing retry budget |
| `LOCAL_EMBED_MODEL`, `LOCAL_EMBED_REVISION`, `EMBEDDING_DIM` | Embedding model, pinned commit, and expected vector dimension |
| `RERANKER_MODEL`, `RERANKER_REVISION` | Reranker and pinned commit |
| `CHUNK_TOKENS`, `CONTEXT_CHARS`, `RERANK_ENABLED` | Passage size, prompt budget, and local reranking. The reranker downloads its model on the first question if it is missing from the cache |
| `APP_PORT`, `WEB_CONCURRENCY` | Compose host port and API worker count. Defaults are `8000` and `1` |

The built-in models use pinned Hugging Face commits and load safetensors weights.
Set a full commit SHA when overriding either model. Embedding overrides use a
standard Sentence Transformers layout with pooling and optional normalization.

## API overview

See [Swagger UI](http://localhost:8000/docs) for the full API.

| Route | What it does |
| --- | --- |
| `POST /api/auth/{register,login,refresh,logout}` | Account and token lifecycle |
| `GET, POST /api/documents` | List or upload documents |
| `GET /api/documents/{id}/{status,file,passages}` | Check indexing, download an original, or open a passage |
| `POST /api/documents/{id}/{retry,summarize}`, `POST /api/reindex` | Retry indexing, summarize, or rebuild an index |
| `GET, POST /api/conversations` | List or create conversations |
| `GET, POST /api/conversations/{id}/messages` | Read history or ask a question |
| `GET, POST /api/contracts`, `POST /api/contracts/{id}/analyze` | List, run, or rerun clause analysis |
| `GET /health` | Check backing services |

## Tests

From the repository root on Windows, after installing the dependencies:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m pytest -q
Pop-Location
npm --prefix frontend run build
npm --prefix frontend test
npm --prefix frontend run test:browser
$env:TEST_PYTHON = (Resolve-Path backend/.venv/Scripts/python.exe).Path
npm --prefix frontend run test:e2e
```

The browser tests use Edge by default. Set `BROWSER_CHANNEL=chrome` to use Chrome.
The focused workflow simulates upload and generation failures. The end-to-end
test starts FastAPI with a temporary database, uploads the bundled PDF, checks
its cited answer and download, and verifies that another account is denied access.
CI also runs linting, type checking, PostgreSQL migrations and worker recovery
against PostgreSQL, Qdrant, and Redis. [CI workflow](.github/workflows/ci.yml)

See the [audit](AUDIT_REPORT.md) and [implementation plan](IMPLEMENTATION_PLAN.md)
for the migration scope.

## Limitations and next steps

- Scanned PDFs need OCR before upload. Adding OCR would make image-only pages searchable.
- Numbered-clause detection uses visible numbering. Word files have section labels
  and clause numbers where available. PDF table extraction works best with ruled tables.
- Citation checks verify the quoted text. The reader still needs to check the
  model’s interpretation, especially when a clause has exceptions. I would test
  that against a larger set of contracts and questions.
- An embedding model change requires reindexing for vector search. A dimension
  change also requires a new Qdrant collection. Index reconciliation would help
  detect missing vectors when SQL and the vector store get out of sync.

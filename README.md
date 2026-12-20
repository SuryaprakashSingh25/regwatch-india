# regwatch-india

Lightweight, zero-cost monitor for Indian regulatory circulars and SEBI IPO filings. It polls the RBI Notifications page and the SEBI Public Issues listing on GitHub Actions schedules, extracts the official PDF (preferring SEBI's Abridged Prospectus over full DRHP/RHP documents), summarizes it with a failover LLM chain (Groq → Gemini → OpenRouter), verifies every extracted number against the PDF text, and delivers a clean alert to Telegram. The adapter architecture is ready for additional SEBI/FSSAI sources.

> Automated summaries are for informational purposes only — not legal or financial advice. Always verify against the official circular.

## Architecture

| Path | Purpose |
| --- | --- |
| `src/adapters/base.py` | `CircularItem` dataclass and abstract `RegulatorAdapter` |
| `src/adapters/rbi.py` | RBI notifications scraper (`requests` + `BeautifulSoup`, retries with backoff) |
| `src/adapters/sebi_ipo.py` | SEBI Public Issues (IPO) scraper; prefers Abridged Prospectus PDFs, keeps full DRHP/RHP link in metadata, `MAX_PDF_MB=15` / `MAX_PAGES=20` |
| `src/prompts/ipo_prompt.py` | Strict IPO extraction schema and forbidden-advice validation |
| `src/state.py` | SHA-256 deduplication (`pdf_url` + `title`) persisted to `data/state.json` |
| `src/pdf_parser.py` | PDF download (optional byte cap) + `pypdf` text extraction (first 10/20 pages; skips empty/scanned PDFs) |
| `src/llm_extractor.py` | Multi-provider failover LLM client (`rbi` and `sebi_ipo` profiles) |
| `src/verifier.py` | Verbatim grounding check for `numbers_mentioned` (tolerates whitespace/commas) |
| `src/notifiers/base.py` | Abstract `Notifier` interface (`send_alert(summary, pdf_url)`) |
| `src/notifiers/telegram.py` | Telegram Bot API HTML alerts (RBI and IPO formats, ≤ 4096 chars, disclaimer footer) |
| `src/notifiers/whatsapp.py` | Disabled-by-default stub for Meta WhatsApp Cloud API Utility Templates |
| `src/main.py` | CLI entry point (`--source rbi\|sebi_ipo`, `--dry-run`, `--limit N`) |
| `.github/workflows/poll-rbi.yml` | Scheduled RBI workflow (`0 4,8,12 * * 1-5` UTC + `workflow_dispatch`) |
| `.github/workflows/poll-sebi-ipo.yml` | Scheduled IPO workflow (`30 5,11 * * 1-5` UTC + `workflow_dispatch`) |

## Setup

### Local

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` — from [@BotFather](https://t.me/BotFather) and your chat.
- `TELEGRAM_IPO_CHAT_ID` — separate chat/channel for SEBI IPO alerts (used by the IPO workflow; falls back to `TELEGRAM_CHAT_ID` only during `--dry-run`).
- `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` — free-tier keys; at least one is required. Failover order is Groq → Gemini → OpenRouter.
- `ENABLE_WHATSAPP=false` — leave disabled; the notifier is a stub.
- Optional `GROQ_MODEL`, `GEMINI_MODEL`, `OPENROUTER_MODEL` overrides.

### GitHub Actions (zero cost)

Add the same keys under **GitHub → Settings → Secrets and variables → Actions**:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_IPO_CHAT_ID`
- `GEMINI_API_KEY`
- `GROQ_API_KEY`
- `OPENROUTER_API_KEY`

The workflow runs on the schedule, sends alerts for unseen circulars, and commits the updated `data/state.json` back to the repository (`contents: write` permission). If you protect `main`, allow GitHub Actions to push or adjust the branch protection rules.

## Usage

Preview alerts without sending or updating state:

```bash
python -m src.main --dry-run
```

Process at most 3 new circulars:

```bash
python -m src.main --limit 3
```

Combine flags as needed: `python -m src.main --dry-run --limit 2`.

Poll SEBI IPO filings instead of RBI circulars (preview first):

```bash
python -m src.main --source sebi_ipo --dry-run
```

Preview the IPO alert HTML without updating state or sending to Telegram.

## How verification works

1. **Scrape**: RBI rows are parsed in order; the date header (`td.tableheader h2.dop_header`) is carried forward to its circulars. Rows without an `APDF_` PDF link are skipped.
2. **Dedupe**: unseen circulars are selected via SHA-256 of `pdf_url` + `title`.
3. **Extract**: PDF text (max 10 pages) is summarized into strict JSON (`title`, `regulator`, `effective_date`, `who_is_impacted`, `key_changes`, `numbers_mentioned`). Advice/buy/sell phrasing is rejected.
4. **Verify**: each item in `numbers_mentioned` must appear verbatim in the PDF text (whitespace and commas are normalized). Unverified numbers are logged and dropped.
5. **Notify**: Telegram receives an HTML alert with a bold regulator badge, 3 bullets, effective date, impacted entities, a clickable official PDF link, and the disclaimer footer.
6. **Persist**: state is saved only after a successful alert (or a permanent skip such as an unreadable/scanned PDF). Per-circular failures never crash the run.

## Tests

```bash
python -m unittest discover -s tests -t .
# or, with pytest installed:
pytest
```

`tests/test_rbi_adapter.py` validates date statefulness, whitespace-normalized titles, resolved detail URLs, `APDF_` PDF URLs, and `SPDF_` file sizes against `tests/fixtures/rbi_sample.html`.

`tests/test_sebi_ipo_adapter.py` validates SEBI Public Issues parsing (company, filing type, date, PDF URL) and the Abridged Prospectus preference rule against `tests/fixtures/sebi_ipo_sample.html`, plus IPO schema validation, number verification, and Telegram formatting.

## Adding a regulator adapter

1. Create `src/adapters/sebi.py` (or `fssai.py`) subclassing `RegulatorAdapter` and returning `list[CircularItem]`.
2. Register it in `build_adapters()` in `src/main.py`.
3. Add a fixture and unit test under `tests/`.

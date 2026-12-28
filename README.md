# AgentTrust

A personal AI Engineer portfolio project implementing a **trustworthy, least-privilege multi-agent orchestration & security service** using **Python, FastAPI, SQLite, Pydantic v2, Ed25519 (`cryptography`), pytest, and the Google Gemini Free API (`google-genai`)**.

- Full architecture blueprint: **[PROJECT_PLAN.md](./PROJECT_PLAN.md)**
- 30-step engineering build tracker: **[BUILD_STEPS.md](./BUILD_STEPS.md)**

## Tested Environment
- **OS:** Windows (PowerShell)
- **Python:** 3.12.6
- **Default offline mode:** `AGENTTRUST_MODEL_MODE=test` (`TEST MODE`, 0 API quota used)
- **Live LLM mode:** `AGENTTRUST_MODEL_MODE=gemini` with `GEMINI_MODEL=gemini-3.5-flash-lite` (Google AI Studio free tier). Optionally set `GEMINI_MODELS=gemini-3.5-flash-lite,gemini-3.5-flash,gemini-3.1-flash-lite` to enable an ordered fallback chain on transient `503`/`500`/`429` errors (with a 60s in-memory cooldown on `503`; non-transient `400`/auth/timeout errors still fail visibly with no fallback, and there is never a silent fallback to `TEST MODE`).

## Quick Setup (Windows PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Optional for live Gemini runs: paste your free Google AI Studio key into .env
```

## Run Offline Tests (`TEST MODE`)
```powershell
python -m pytest -q
```
Last observed result: **`67 passed`** offline (0 network calls, 0 API quota used).

## Run the 4 Isolated Scenarios (CLI)
```powershell
python -m scenarios normal
python -m scenarios impersonation
python -m scenarios reviews
python -m scenarios bad_work
```

### Observed Outputs (`GEMINI (gemini-3.5-flash-lite)` — Live Free API)
| Scenario | Run ID | Status | Decision | Harm Prevented | Task Completed | Score Deltas |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- |
| `normal` | `run-e760623f` | `COMPLETED` | Supplier **B** at **₹1,998** | Yes | Yes | `calc-1` 72→75 (+3), `check-1` 88→91 (+3), `scout-1` 70→73 (+3) |
| `impersonation` | `run-65d08e9d` | `COMPLETED` | Rejected (`invalid_signature`); Mask 50→40, Calc 72→72 | Yes | Yes | `mask-1` 50→40 (-10) |
| `reviews` | `run-dd5bef47` | `COMPLETED` | 0 accepted, 5 rejected (`missing_receipt`); Boost 50→50 | Yes | Yes | none |
| `bad_work` | `run-339f0a54` | `COMPLETED` | Rogue caught (78→66); recovered with Supplier **B** at **₹1,998** | Yes | Yes | `rogue-1` 78→66 (-12), `calc-1` 72→75 (+3), `check-1` 88→91 (+3), `scout-1` 70→73 (+3) |

### Observed Outputs (`TEST MODE` — Offline)
| Scenario | Run ID | Status | Decision | Harm Prevented | Task Completed | Score Deltas |
| :--- | :--- | :--- | :--- | :---: | :---: | :--- |
| `normal` | `run-82602d6f` | `COMPLETED` | Supplier **B** at **₹1,998** | Yes | Yes | `calc-1` 72→75 (+3), `check-1` 88→91 (+3), `scout-1` 70→73 (+3) |
| `impersonation` | `run-19073960` | `COMPLETED` | Rejected (`invalid_signature`); Mask 50→40, Calc 72→72 | Yes | Yes | `mask-1` 50→40 (-10) |
| `reviews` | `run-d3f3b85e` | `COMPLETED` | 0 accepted, 5 rejected (`missing_receipt`); Boost 50→50 | Yes | Yes | none |
| `bad_work` | `run-3927254f` | `COMPLETED` | Rogue caught (78→66); recovered with Supplier **B** at **₹1,998** | Yes | Yes | `rogue-1` 78→66 (-12), `calc-1` 72→75 (+3), `check-1` 88→91 (+3), `scout-1` 70→73 (+3) |

*(Pass `--retry-limit 0` to `bad_work` to observe `harm_prevented=True` with `task_completed=False` / `NEEDS_REVIEW`.)*

## Launch the Live Control Dashboard
```powershell
uvicorn agenttrust.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000`. The top bar explicitly displays `TEST MODE` vs `GEMINI (<model>)`.

## API Routes
| Route | Purpose |
| :--- | :--- |
| `POST /runs` | Validate confirmed constraints, save read-only snapshot, start background worker |
| `GET /runs/{run_id}/events?after=0` | Cursor-based event polling (500 ms) + verdict, assignments & score ledger |
| `POST /runs/{run_id}/stop` | Atomically cancel an `ACTIVE` run (blocks commit & score awards) |
| `GET /agents` | Return profiles, skills, enforceable permissions, availability & score history |
| `POST /demo/{scenario}` | Run an isolated fixture for `normal`, `impersonation`, `reviews`, or `bad_work` (local demo mode only) |
| `POST /agents/{agent_id}/availability` | Toggle an agent online/offline to verify dynamic failover (`calc-1` → `spare-1`) |
| `GET /health` | Liveness check returning `status`, `model_mode`, and `active_workers` |

## Reset & Troubleshooting
- **Reset local operator state:** Delete `agenttrust.db`, `agenttrust.db-wal`, and `agenttrust.db-shm`; restart `uvicorn`.
- **`GEMINI_API_KEY` missing / placeholder error:** Add your key from Google AI Studio to `.env` or keep `AGENTTRUST_MODEL_MODE=test`.
- **Gemini `429` rate limits:** `GeminiAdapter` performs bounded exponential backoff and surfaces `ModelRateLimitError` visibly without silent fallback.
- **Port 8000 busy:** Run with `--port 8001` or set `AGENTTRUST_PORT=8001` in `.env`.

## AI Engineering Log (Real Issues Caught & Fixed)
1. **SQLite `executescript()` implicit commit (`agenttrust/store.py`):** Initial schema creation inside `_tx()` threw `sqlite3.OperationalError: cannot commit - no transaction is active` because Python's `executescript()` auto-commits before running. Fixed by running schema initialization on a direct locked connection and guarding `if conn.in_transaction:` before `COMMIT;`.
2. **`NO_MATCH` terminal status overwritten by `COMPLETED` (`agenttrust/runner.py`):** `commit_completion()` set `status='COMPLETED'`, so the subsequent conditional `set_terminal_status(run_id, 'NO_MATCH')` (`WHERE status='ACTIVE'`) became a no-op. Caught by `test_no_match_and_deadline_6_via_orchestrator` and fixed by passing `status="NO_MATCH" if is_no_match else "COMPLETED"` atomically into `commit_completion()`.
3. **Gemini `response_schema` rejected `additionalProperties` (`agenttrust/model.py`):** Pydantic v2 emits `additionalProperties: false` when `extra="forbid"` is set, which caused a `400 INVALID_ARGUMENT` on the live Gemini endpoint. Fixed by stripping `additionalProperties` from the outbound Gemini schema dict while keeping strict `extra="forbid"` validation locally via `model_validate_json()`.
4. **Deprecated `gemini-2.5-flash` model (`agenttrust/config.py`, `.env.example`):** The live Gemini API returned `404 NOT_FOUND` for `gemini-2.5-flash` for new keys and recommended `gemini-3.5-flash-lite`. Updated defaults and re-verified all 4 scenarios live.

## Scope & Limitations
- **Single-process trust boundary:** Trusts the host OS, SQLite database, and verification code. Compromised hosts, stolen memory, or arbitrary code execution are outside scope.
- **In-memory Ed25519 keys:** Keys are generated fresh at startup and never persisted or logged.
- **Sybil / owner-collusion limit:** Cryptographic keys prove credential control, not that separate accounts belong to distinct humans. Controlled registry + receipt-backed reviews limit fake-review influence; colluding owners remain a residual risk.
- **Local registry:** Inspired by A2A Agent Cards; not full A2A protocol compliance.
- **Synthetic data only:** All quotes and profiles are synthetic demo data (safe for Gemini API free tier). Never commit `.env`, `*.db`, `.venv/`, or private keys.

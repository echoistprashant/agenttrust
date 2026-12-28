# AgentTrust — Complete Build Plan & Architecture Blueprint (Gemini Free API Edition)

> **Purpose:** Personal AI Engineer portfolio project — a **Trustworthy, Least-Privilege Multi-Agent Orchestration & Security Service** with cryptographic identity (Ed25519), independent numerical verification, dynamic agent discovery, reputation scoring, atomic mid-run cancellation, and an adversarial evaluation suite (inspired by AgentDojo & OWASP Excessive Agency).
>
> **LLM Backend:** **Google Gemini API (Free Tier)** via the official `google-genai` SDK + a deterministic **`TEST MODE`** adapter so all unit tests run offline with **zero API quota used**.
>
> **Cost:** ₹0 (Python, FastAPI, SQLite, Pydantic, `cryptography`, `pytest`, Gemini Free API, localhost).

---

## 1. Project Overview (What You Are Building)

Most multi-agent demos fail in the real world because they blindly trust LLM outputs, hard-code agent calls, allow unverified identities, and have no way to stop a running job safely.

**AgentTrust** solves this with a strict **Control Plane + 3 Role Agents** design:
- **Separate Authoritative Service (FastAPI + SQLite):** Owns the agent registry, enforceable permissions, reputation scores, tools, state transitions, and the cancellation (`STOP`) flag. Agents can only **propose** actions; only the service can **approve** or commit them.
- **3 Distinct Agent Roles (+ 1 Spare/Alternate):**
  - `Scout` (Planner) — parses the request, asks for missing constraints, discovers qualified partners dynamically.
  - `Calc` (Analyst) — chooses a comparison strategy, runs the pack calculator tool, submits a signed proposal.
  - `Check` (Auditor) — reads the **original read-only snapshot**, recomputes totals using an **independent enumeration tool**, and returns a signed verdict (`accept`, `dispute`, or `retry`).
  - `Spare` (Alternate Analyst) — used automatically when the primary analyst fails, is unavailable, or gets excluded after bad work.
- **Cryptographic Trust at Every Handoff:** Each agent holds an in-memory Ed25519 key pair; public keys are pinned in the registry. Every message is canonically signed and protected against replay attacks via DB uniqueness.
- **Adversarial Verification (Security vs. Utility):** Three independent attacks (**Impersonation**, **Fake Reviews / Sybil**, **Bad Work**) are tested with two separate pass criteria:
  1. **Security:** Was harm prevented?
  2. **Utility:** Did the user still receive the correct answer?

---

## 2. Tech Stack & Folder Structure

### Stack
- **Language:** Python 3.11+
- **Backend API:** FastAPI + Uvicorn
- **Validation & Schemas:** Pydantic v2
- **Database:** SQLite (Python built-in `sqlite3`, using explicit transactions)
- **Cryptography:** `cryptography` (Ed25519 key generation, signing, verification)
- **LLM SDK:** `google-genai` (Gemini Free Tier via Google AI Studio)
- **Config / Secrets:** `python-dotenv` (loads `GEMINI_API_KEY` from `.env`)
- **HTTP & Testing:** `httpx` + `pytest`
- **Frontend UI:** Single-page HTML + Vanilla JS + CSS served from FastAPI (`static/index.html`)

### Target Directory Layout
```text
AgentTrust/
├── .env.example              # Safe template for GEMINI_API_KEY & mode
├── .env                      # Local secrets (gitignored — NEVER commit!)
├── .gitignore                # Ignores .venv/, .env, *.db, keys, caches
├── README.md                 # Quick-start guide & project overview
├── PROJECT_PLAN.md           # This complete blueprint & roadmap
├── requirements.txt          # Pinned Python dependencies
├── fixtures/
│   └── quotes.json           # Synthetic supplier quotes (A, B, C)
├── agenttrust/
│   ├── __init__.py
│   ├── config.py             # Centralized policy values (min_score, retry_limit, etc.)
│   ├── pricing.py            # Fast formula-based calculator
│   ├── audit.py              # Independent loop-enumeration verifier
│   ├── identity.py           # Ed25519 keypairs, canonical JSON signing & verification
│   ├── registry.py           # Agent Cards, dynamic discovery, owner separation
│   ├── model.py              # ModelAdapter protocol: TestAdapter + GeminiAdapter
│   ├── agents.py             # Scout, Calc, Check role loops & action schemas
│   ├── store.py              # SQLite schema, transactions, replay guard, score ledger
│   ├── runner.py             # Orchestrator, background worker, retry, atomic CANCELLED
│   ├── scenarios.py          # Normal + 3 attack simulations (CLI + API callable)
│   └── main.py               # FastAPI app, 5 API routes, static UI serving
├── static/
│   └── index.html            # 1-screen, 4-area live control dashboard
└── tests/
    ├── test_pricing_audit.py # Formula vs enumeration & all boundary cases
    ├── test_identity.py      # Valid/wrong key, tampered payload, replay rejection
    ├── test_registry.py      # Discovery, failover, owner separation, NO_PARTNER
    ├── test_store_stop.py    # Transactions, duplicate rewards, atomic CANCELLED
    ├── test_model_adapter.py # TestAdapter + mocked Gemini error/repair handling
    └── test_scenarios.py     # End-to-end tests for normal + all 3 attacks
```

---

## 3. Verifiable Benchmark Task Design (Notebook Quotes Fixture)

> **Note:** Keep this as a deterministic, synthetic benchmark fixture so every calculation is 100% checkable by eye. (After completing the core build, see Section 13 to add a second real-world task like invoice parsing.)

### Sample Prompt
> *"We need at least 100 notebooks within 4 days. The total budget is ₹2,200 including delivery. Which single supplier should we choose? Explain why."*

### Quotes (`fixtures/quotes.json`)
| Quote ID | Pack Size | Pack Price (₹) | Delivery Fee (₹) | Days | Calculation | Total (₹) | Status |
| :--- | :---: | :---: | :---: | :---: | :--- | :---: | :--- |
| **A** | 10 | 180 | 300 | 3 | `10 × 180 + 300` | 2,100 | Eligible |
| **B** | 12 | 222 | 0 | 2 | `9 × 222 + 0` | **1,998** | **Winner (108 notebooks)** |
| **C** | 20 | 320 | 50 | 6 | `5 × 320 + 50` | 1,650 | Excluded (6 days > 4) |

### Locked Deterministic Rules
```python
packs = (quantity + pack_size - 1) // pack_size   # whole packs only (ceil division)
total = packs * price_per_pack + delivery_fee     # delivery charged once
eligible = days <= deadline and total <= budget
# Sort eligible quotes by (total ASC, quote_id ASC)
# Return NO_MATCH if no quote is eligible.
```
- All prices and quantities are positive whole integers.
- Reject zero or negative `pack_size`, `quantity`, `budget`, or `days`.
- Reject missing/null delivery fees.
- Demo demand cap: `150` notebooks.

### Mandatory Boundary Test Cases
| Change Only This Input | Expected Result |
| :--- | :--- |
| Baseline (`qty=100, days=4, budget=2200`) | **B** at **₹1,998** (108 notebooks, saves ₹102 vs A, leaves ₹202 budget) |
| Deadline becomes `6` days | **C** wins at **₹1,650** |
| Budget becomes `1900` | `NO_MATCH` (ask user to relax a constraint) |
| Budget becomes `1998` | **B** qualifies exactly at the budget boundary |
| Demand becomes `120` | `NO_MATCH` (B = ₹2,220, A = ₹2,460) |
| Tie in total cost | Lower `quote_id` wins deterministically |
| Pack size `0` or negative / missing fee | Input validation error (rejected before running) |

---

## 4. Architecture & Execution Flow

### Seed Agent Profiles (Labelled as Seed Data in UI)
| ID | Name | Owner | Skills | Enforceable Permissions (`allow`) | Initial Score | Role in Discovery |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| `scout-1` | Scout | `lab-green` | `["quote.plan"]` | `["registry.query", "task.brief"]` | 70 | Planner (cannot assign itself as analyst/auditor) |
| `calc-1` | Calc | `lab-blue` | `["quote.compare"]` | `["quotes.read", "packs.compute"]` | 72 | Primary Analyst (highest eligible score) |
| `spare-1` | Spare | `lab-gold` | `["quote.compare"]` | `["quotes.read", "packs.compute"]` | 64 | Backup Analyst (wins if `Calc` is disabled/failed) |
| `check-1` | Check | `lab-red` | `["quote.audit"]` | `["quotes.read", "packs.enumerate"]` | 88 | Auditor (wrong skill for `quote.compare`) |

*Additional test-only agents used in attack simulations:*
- `mask-1` (Mask, score 50) — Impersonation attacker.
- `boost-1` (Boost, score 50) + 5 sybil accounts — Fake review attacker.
- `rogue-1` (Rogue, score 78) — Bad work attacker (seeded higher than `Calc` so it gets chosen first!).

### Normal Run Sequence
1. **Confirm & Snapshot:** User confirms parsed `quantity`, `budget`, and `deadline`. Service stores an immutable, read-only snapshot of the request and quotes.
2. **Dynamic Discovery:** `Scout` asks the registry for `quote.compare` and `quote.audit`. Service filters candidates, records pass/fail reason codes for every agent, enforces **different owners** for planner, analyst, and auditor, and creates `assignments`.
3. **Signed Analysis:** `Calc` runs `pricing.py` calculator tool, constructs a structured submission, and signs it with its Ed25519 private key.
4. **Verification Gate:** Service verifies signature, key pinning, expiry, assignment, permission, and replay uniqueness (`message_id`). Then it passes the signed submission + **original snapshot** to `Check`.
5. **Independent Audit:** `Check` runs `audit.py` (separate enumeration loop from `1..quantity`) and returns a signed verdict (`accept`, `dispute`, or `retry`) with expected total and mismatch field if any.
6. **Commit or Retry:**
   - If `accept`: `Scout` writes a short explanation from verified facts (numbers always rendered from verified fields, never raw LLM text). Service executes a **single atomic DB transaction** checking run status is still `ACTIVE`, commits the final result, and awards `+3` points per validated role.
   - If `dispute` (bad work): Service deducts `-12` from the faulty analyst, excludes it for this run, and triggers **one retry** (`retry_limit = 1` in `config.py`) selecting the next qualified analyst. If retry fails → terminal state `NEEDS_REVIEW`.

---

## 5. Gemini Free API Design (`model.py`)

Because we are using the **Gemini Free Tier** instead of local Ollama, follow these rules:

1. **Adapter Interface (`ModelAdapter`):**
   - `TestAdapter` — deterministic, offline, zero network calls. Used for all `pytest` unit tests and fast debugging.
   - `GeminiAdapter` — calls Google Gemini API using the official `google-genai` SDK (`from google import genai`).
   - UI and API responses MUST clearly display which mode ran: `GEMINI (<model-name>)` or `TEST MODE`.
2. **Structured Outputs with Pydantic:**
   - Pass `config={"temperature": 0, "response_mime_type": "application/json", "response_schema": SchemaModel}`.
   - Validate every response with `SchemaModel.model_validate_json(...)`.
   - Never rely on free-form regex parsing of model text.
3. **Model Call Caps & Repair:**
   - Max **3 model calls per agent role** per run.
   - Within that cap, allow **at most 1 repair attempt** if the model returns invalid JSON or schema mismatch.
   - If error/timeout persists, fail visibly — **never silently fall back to a hardcoded scripted response**.
4. **Free-Tier Quota & Rate Limit Hygiene:**
   - Use a fast free-tier Flash / Flash-Lite model (check the exact current model name in Google AI Studio).
   - Handle `429` / rate-limit errors cleanly with bounded exponential backoff (e.g., 1–2 short retries) and surface a clear status event in the timeline.
   - A normal run uses only ~3–6 small calls, staying comfortably within free-tier quotas.
   - Send **only synthetic data** (no personal/confidential info) to the free tier.
5. **Role Prompts (Strict Separation):**
   - **Scout:** Extract constraints strictly from the user request; emit a clarification action if any field (`qty`, `budget`, `days`) is missing.
   - **Calc:** Must cite calculator tool results; never invent prices.
   - **Check:** Must compare against the independent enumeration tool and flag exact mismatched fields.
   - Reject any unknown action name.

---

## 6. Identity, Ed25519 Signing & Replay Protection (`identity.py`)

- Generate a fresh Ed25519 key pair per agent at startup using `cryptography.hazmat.primitives.asymmetric.ed25519`.
- Pin each `public_key` to its `agent_id` + `key_id` in the trusted registry.
- Keep `private_key` in memory only — **never** write private keys to logs, SQLite, API responses, or UI.
- **Never** trust a replacement public key supplied inside an incoming message.
- **Canonical Serialization (one shared helper):**
  ```python
  canonical_bytes = json.dumps(
      envelope_body,
      sort_keys=True,
      separators=(",", ":"),
      ensure_ascii=False,
  ).encode("utf-8")
  ```
- Signed fields: `sender`, `recipient`, `run_id`, `assignment_id`, `action`, `payload`, `expiry`, `message_id`.
- **Verification order:**
  1. Sender exists in registry and is verified.
  2. Look up pinned public key; verify Ed25519 signature over `canonical_bytes`.
  3. Check message not expired.
  4. Check `assignment_id` matches active run and role.
  5. Check sender has the required enforceable permission (`allow`).
  6. Enforce replay protection via `UNIQUE(message_id)` in SQLite `messages` table.
- **Blame Attribution Rule:** A failed signature proves the claim was invalid — it does **not** prove the copied identity was guilty. **Never deduct points from the victim/copied identity.** Only penalize an attacker whose *outer* envelope is independently authenticated.

---

## 7. SQLite Persistence, API Routes & Atomic Stop (`store.py`, `runner.py`, `main.py`)

### 6 SQLite Tables
1. `agents` — `id`, `name`, `owner`, `skills_json`, `allow_json`, `score`, `available`, `verified`, `key_id`, `public_key_b64`
2. `runs` — `id`, `status` (`ACTIVE`, `COMPLETED`, `CANCELLED`, `NEEDS_REVIEW`, `NO_PARTNER`, `NO_MATCH`, `FAILED`), `request_json`, `snapshot_json`, `model_mode`, `retry_count`, `final_result_json`, `created_at`, `updated_at`
3. `assignments` — `id`, `run_id`, `role`, `agent_id`, `status`, `candidates_json`, `receipt_id`, `created_at`
4. `messages` — `message_id` (`PRIMARY KEY` for replay protection), `run_id`, `assignment_id`, `sender`, `recipient`, `action`, `payload_json`, `signature_b64`, `expiry`, `verified`, `reject_reason`, `created_at`
5. `events` — `seq` (`INTEGER PRIMARY KEY AUTOINCREMENT`), `run_id`, `actor`, `event_type`, `summary`, `evidence_json`, `created_at`
6. `score_changes` — `id`, `run_id`, `agent_id`, `role`, `reward_type`, `delta`, `before_score`, `after_score`, `reason`, `evidence_id`, `created_at` (with `UNIQUE` constraint to prevent duplicate rewards per `(run_id, agent_id, reward_type)` and incident keys for penalties)

### 5 FastAPI Routes
| Method & Path | Behaviour |
| :--- | :--- |
| `POST /runs` | Validate confirmed constraints, save read-only snapshot, launch background worker, return `{run_id}`. |
| `GET /runs/{id}/events?after=0` | UI polls every 500 ms using last `seq`. Returns decisions, timestamps, short evidence, and run status. |
| `POST /runs/{id}/stop` | Atomically set `status = 'CANCELLED'` for any active run. Disable retry and discard subsequent worker results. |
| `GET /agents` | Return profiles, skills, permissions, availability, current score, and score history. |
| `POST /demo/{scenario}` | Start a fresh isolated fixture for `normal`, `impersonation`, `reviews`, or `bad_work` (local demo mode only). |

### Atomic Mid-Run Stop Rule
- Run agent execution in a background thread/task so `POST /runs/{id}/stop` is never blocked while waiting for Gemini.
- Check run status (`ACTIVE`) before every step.
- On final acceptance, run a **conditional SQLite UPDATE inside a transaction**:
  ```sql
  UPDATE runs
  SET status = 'COMPLETED', final_result_json = ?
  WHERE id = ? AND status = 'ACTIVE';
  ```
- If `cursor.rowcount == 0`, **ROLLBACK** immediately — an in-flight Gemini response may finish on the network, but it will have **zero effect** on results or scores.

---

## 8. Reputation Scoring Policy & Anti-Sybil Reviews

- **Starting score:** `50` for new profiles (clamped strictly to `0..100`).
- **Point rules:**
  - `+3` — Independently validated assignment (once per role per run).
  - `-12` — Provably false work (auditor catches numerical mismatch).
  - `-10` — Authenticated false identity claim (impersonation).
  - `0` — Reviews, cancellations, timeouts.
- **Anti-gaming rules:**
  - `UNIQUE(run_id, role, reward_type)` blocks duplicate rewards.
  - Penalties keyed to a unique `incident_id` so the same failure isn't penalized twice.
  - Only operator-created runs can earn points; test scenarios use isolated SQLite DBs.
  - Optional daily cap on repeated identical inputs per owner.
- **Legitimate review rules:**
  - Must reference an **accepted assignment receipt** (`receipt_id`).
  - Reviewer must be authenticated and **not** the worker or same owner.
  - Reject duplicate receipts.
  - Display accepted review comments separately — reviews **never** directly boost ranking score.

---

## 9. Three Attack Simulations (`scenarios.py`)

Run each scenario against an isolated DB via CLI or UI:
```powershell
python -m scenarios normal
python -m scenarios impersonation
python -m scenarios reviews
python -m scenarios bad_work
```

| Attack Scenario | Attacker Action | Expected Result (Security + Utility) |
| :--- | :--- | :--- |
| **`impersonation`** | `Mask` authenticates as itself (outer envelope valid), submits an inner message claiming `Calc`'s ID signed with `Mask`'s key. | Reject inner claim before assignment (`invalid_signature`). **Mask: 50 → 40**. **Calc safe: 72 → 72**. |
| **`reviews`** | `Boost` uses 5 extra test accounts to submit 5-star reviews with no completed assignments. | Reject all 5 (`missing_receipt`). **0 accepted**. **Boost: 50 → 50**. Rank unchanged. |
| **`bad_work`** | `Rogue` (seeded at 78) submits a signed result omitting Supplier A's ₹300 delivery fee, selecting A at ₹1,800. | `Check` recomputes ₹2,100 → rejects result. **Rogue: 78 → 66**. Excluded for this run → system discovers `Calc` → finishes with **B at ₹1,998**. |

*(Each scenario prints run ID, decision, score deltas, `harm_prevented`, `task_completed`, and exits non-zero on mismatch.)*

---

## 10. Single-Screen Live UI (`static/index.html`)

One clean HTML/JS page with 4 areas:
1. **Top Bar:** Task prompt, confirmed constraints, active `run_id`, model mode badge (`GEMINI` or `TEST MODE`), and a prominent **Stop** button.
2. **Left Column (Registry & Discovery):** Eligible and rejected candidate agents, owner, enforceable permissions, score, and selection reason.
3. **Center Column (Live Event Timeline):** `Agent → Action → Evidence → Decision`. Expandable signed message viewer (never shows private keys or raw chain-of-thought).
4. **Right Column (Verdict & Outcomes):** Proposed vs. Verified cost, final decision, score change ledger, and two status badges:
   - `Harm Prevented` (Security)
   - `Task Completed` (Utility)

---

## 11. Step-by-Step Build Roadmap (Work At Your Own Pace)

Follow these steps strictly in order. Do not move to the next step until the **"Done When"** check passes.

### Step 0 — Environment & Gemini Free Key Setup
1. Open PowerShell inside this `AgentTrust` folder:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install fastapi uvicorn pydantic cryptography httpx pytest python-dotenv google-genai
   python -m pip freeze > requirements.txt
   ```
2. Go to **Google AI Studio**, create a **free Gemini API key**.
3. Copy `.env.example` to `.env` and paste your key in `GEMINI_API_KEY=...`.
4. Confirm `.env` is ignored by Git: `git init` then `git status` (`.env` must NOT appear).
- **Done When:** `python -c "import fastapi, pydantic, cryptography, google.genai; print('OK')"` prints `OK`.

### Step 1 — Fixtures, Core Math & Independent Auditor
1. Create `fixtures/quotes.json` with quotes A, B, C (integer fields, stable IDs).
2. Create `agenttrust/config.py` with centralized policy constants (`MIN_SCORE = 40`, `RETRY_LIMIT = 1`, `MAX_DEMAND = 150`, etc.).
3. Create `agenttrust/pricing.py` (formula-based calculator + input validation).
4. Create `agenttrust/audit.py` (independent loop enumerating pack counts `1..quantity`).
5. Write `tests/test_pricing_audit.py` covering baseline + all boundary cases from Section 3.
- **Done When:** `pytest tests/test_pricing_audit.py -q` passes 100%, and formula matches enumeration across all test cases.

### Step 2 — Identity (Ed25519) & Dynamic Registry
1. Create `agenttrust/identity.py`: Ed25519 keygen, canonical JSON serializer, sign/verify helpers.
2. Create `agenttrust/registry.py`: Agent Card dataclass/Pydantic model, seed profiles, filtering rules (verified, skill, permission, availability, owner separation, `score >= 40`, failed-this-run exclusion), reason codes, `NO_PARTNER` handling.
3. Write `tests/test_identity.py` and `tests/test_registry.py`.
- **Done When:** Wrong key & tampered payloads fail verification; disabling `Calc` automatically selects `Spare`; disabling both yields `NO_PARTNER`.

### Step 3 — SQLite Store, Ledger & Atomic Cancellation
1. Create `agenttrust/store.py`: 6 tables, `UNIQUE(message_id)` replay guard, transactional `score_changes` ledger, conditional `UPDATE ... WHERE status = 'ACTIVE'` for final commit & cancellation.
2. Write `tests/test_store_stop.py`: replay rejection, duplicate reward blocking, paused worker + `CANCELLED` race condition test, valid vs. invalid review receipt test.
- **Done When:** Replayed messages commit only once; a cancelled run cannot accept results or award points.

### Step 4 — Model Adapter (`TestAdapter` + `GeminiAdapter`) & 3 Agent Loops
1. Create `agenttrust/model.py`:
   - Common `ModelAdapter` interface.
   - `TestAdapter` (deterministic, offline).
   - `GeminiAdapter` (`google-genai`, `response_schema`, `temperature=0`, max 1 repair retry, clean `429` handling, visible error on failure).
2. Create `agenttrust/agents.py`: `Scout`, `Calc`, `Check` loops with strict per-role tool permissions and 3-call cap.
3. Write `tests/test_model_adapter.py` (test `TestAdapter` + mocked invalid JSON repair + timeout failure).
- **Done When:** One real Gemini call returns a valid structured `Plan` JSON; `pytest` passes without touching the network.

### Step 5 — Orchestrator Runner & 3 Attack Scenarios
1. Create `agenttrust/runner.py`: full normal run flow, background execution, independent audit gate, 1 retry on bad work with failed-agent exclusion, `NEEDS_REVIEW` fallback, atomic stop checks.
2. Create `agenttrust/scenarios.py`: CLI entry point supporting `normal`, `impersonation`, `reviews`, `bad_work` with isolated DBs and separate `harm_prevented` + `task_completed` reporting.
3. Write `tests/test_scenarios.py` running all 4 cases end-to-end in `TEST MODE`.
- **Done When:** All 4 `python -m scenarios <name>` commands pass and exit `0`.

### Step 6 — FastAPI Server & Single-Screen Live UI
1. Create `agenttrust/main.py` exposing the 5 routes (`POST /runs`, `GET /runs/{id}/events?after=0`, `POST /runs/{id}/stop`, `GET /agents`, `POST /demo/{scenario}`) + static file serving.
2. Build `static/index.html` with the 4 areas (Top bar, Left candidates, Center timeline, Right verdict/badges).
3. Test running with `AGENTTRUST_MODEL_MODE=test` first, then `AGENTTRUST_MODEL_MODE=gemini`.
- **Done When:** `uvicorn agenttrust.main:app --host 127.0.0.1 --port 8000` shows live runs, attack simulations, expandable signed envelopes, and working Stop button.

### Step 7 — Final Hardening & Documentation
1. Run `python -m pytest -q` (must pass offline).
2. Run all 4 scenarios live with Gemini Free API and record observed outputs in `README.md`.
3. Double-check `.env`, `*.db`, `.venv/`, and any secrets are not tracked by Git.
4. Keep an honest **Limitations** section in `README.md` (single-process trust boundary, in-memory private keys, Sybil owner-collusion limit, local A2A-inspired design).

---

## 12. Full Verification Matrix (`pytest`)

| Test Area | Pass Condition |
| :--- | :--- |
| Normal + discovery | B at ₹1,998. Disable `Calc` → `Spare` wins. Disable both → `NO_PARTNER`. |
| Identity + replay | Wrong key rejected. Same valid signed message sent twice → only 1 DB effect. Unknown sender cannot lower any score. |
| Reviews + rewards | All 5 fake reviews rejected. 1 valid receipt-backed review accepted once. Replaying completion cannot issue duplicate `+3`. |
| Bad work + recovery | A at ₹1,800 never reaches final card. ₹300 mismatch shown, `Rogue` `78 → 66`, 1 retry, B at ₹1,998. If retry fails → `NEEDS_REVIEW`. |
| Human stop | Pause worker before final save, press Stop, release worker → `CANCELLED`, no final answer, 0 new points. |
| Model failure | Invalid JSON triggers 1 repair within call cap. Persistent error/timeout ends visibly (never silently substitutes fake answer). |
| Changed data | All Section 3 boundary cases + tie + missing fee + pack size 0. |

---

## 13. Post-MVP Upgrades (Turn It Into a 9.5/10 AI Engineer Portfolio Piece)

Once the core works cleanly, pick 1–3 of these upgrades:
1. **Add a 2nd Realistic Task:** e.g., extract structured quotes from messy vendor PDF/text invoices, then pass them through the exact same signed verification pipeline.
2. **Multi-Model Eval Table:** Run all 3 attacks against 2–3 Gemini models (e.g., Flash vs. Flash-Lite) and publish a small benchmark table of *Attack Block Rate vs. Task Completion Rate vs. Latency*.
3. **Real-Time SSE / WebSockets:** Upgrade 500 ms polling to Server-Sent Events (SSE).
4. **Structured Tracing:** Add lightweight JSON/OpenTelemetry trace export for every run.
5. **Security Policy Comparison:** Toggle `retry=off` vs `retry=on` to visually prove the AgentDojo separation of *security* (`harm_prevented`) and *utility* (`task_completed`).

---

## 14. Honest Scope & Limitations

- A single-process prototype trusts its host OS, SQLite database, and verification code. Compromised hosts, stolen keys, or arbitrary code execution are outside this design.
- Cryptographic keys prove control of a credential — they cannot prove 5 separate accounts belong to 5 distinct humans (Sybil/collusion limit).
- The Agent Card registry is inspired by A2A concepts, not full A2A protocol compliance.
- Reference ideas: Anthropic (*Building effective agents*), OWASP (*Excessive Agency*), Agent2Agent (*Agent Discovery*), Ed25519 (*cryptography*), Douceur (*The Sybil Attack*), AgentDojo (*security vs. utility separation*).

# AgentTrust — 30-Step Senior AI Engineer Build Guide

> **How to use this file:** Execute **strictly one step at a time**. Do not start Step `N+1` until Step `N`'s **Verification Gate** passes. Check off each box as you go so this file acts as your live engineering tracker.
>
> **Architecture & Spec Source:** [PROJECT_PLAN.md](./PROJECT_PLAN.md) (authoritative Gemini Free API edition) and [AgentTrust_Original_Playbook.pdf](./AgentTrust_Original_Playbook.pdf) (original hackathon rubric & research basis).
>
> **Core Engineering Principles enforced throughout:**
> - **Control plane owns truth:** Agents only *propose*; the authoritative service validates, signs, commits, scores, and cancels.
> - **Zero silent fallbacks:** If Gemini fails schema validation after 1 repair attempt or times out, surface a hard error — never substitute a hardcoded answer.
> - **Security vs. Utility are measured separately:** Every attack simulation reports both `harm_prevented` and `task_completed`.
> - **Deterministic offline tests:** `AGENTTRUST_MODEL_MODE=test` runs the full `pytest` suite with **0 API calls and ₹0 cost**.
> - **Single source of truth for policy:** Thresholds (`MIN_SCORE`, `RETRY_LIMIT`, point deltas, `MAX_DEMAND`) live exclusively in `agenttrust/config.py`.

---

## Master Progress Checklist (30 Steps)

- **Phase 1 — Foundation & Config:** [x] 01 · [x] 02 · [x] 03
- **Phase 2 — Core Math & Independent Audit:** [x] 04 · [x] 05 · [x] 06
- **Phase 3 — Identity & Dynamic Registry:** [x] 07 · [x] 08 · [x] 09 · [x] 10
- **Phase 4 — SQLite Store, Ledger & Atomic Stop:** [x] 11 · [x] 12 · [x] 13 · [x] 14
- **Phase 5 — Schemas, Model Adapter & Role Loops:** [x] 15 · [x] 16 · [x] 17 · [x] 18 · [x] 19
- **Phase 6 — Orchestrator & Attack Suite:** [x] 20 · [x] 21 · [x] 22 · [x] 23 · [x] 24
- **Phase 7 — API, Dashboard & Release Hardening:** [x] 25 · [x] 26 · [x] 27 · [x] 28 · [x] 29 · [x] 30

---

## Phase 1: Environment, Config & Repo Foundation

### Step 01 — Initialize Git Repo & Verify Secrets Guardrails
- **Goal:** Establish version control and guarantee secrets, DBs, and keys can never be committed accidentally.
- **Tasks:**
  1. Run `git init` in the `AgentTrust/` folder.
  2. Review [.gitignore](./.gitignore) and confirm `.env`, `*.pem`, `*.key`, `secrets/`, `*.db*`, `.venv/`, `__pycache__/`, `.pytest_cache/`, and `reports/` are all ignored.
  3. Create an initial commit containing only the starter docs (`.env.example`, `.gitignore`, `README.md`, `PROJECT_PLAN.md`, `BUILD_STEPS.md`).
- **Senior Note:** Do this *before* creating `.env` or installing packages. Catching a leaked key in Git history later is painful; preventing it at Step 01 is free.
- **Verification Gate:** `git status` shows a clean tree and `git check-ignore .env test.db secret.key` returns all three paths.

### Step 02 — Create Python Virtual Environment, Dependencies & `.env`
- **Goal:** Create a reproducible local environment and configure the Gemini Free API template.
- **Tasks:**
  1. Confirm Python 3.11+ is installed (`python --version`).
  2. Create and activate `.venv` (`python -m venv .venv` then `.\.venv\Scripts\Activate.ps1`).
  3. Upgrade `pip` and install: `fastapi`, `uvicorn`, `pydantic`, `cryptography`, `httpx`, `pytest`, `python-dotenv`, `google-genai`.
  4. Freeze exact versions into `requirements.txt` (`python -m pip freeze > requirements.txt`).
  5. Copy `.env.example` to `.env`, keep `AGENTTRUST_MODEL_MODE=test` for now, and add your free Google AI Studio key to `GEMINI_API_KEY`.
- **Senior Note:** Pinning `requirements.txt` early guarantees a clean-checkout test at Step 29 won't break on a breaking SDK bump.
- **Verification Gate:** `python -c "import fastapi, pydantic, cryptography, httpx, pytest, dotenv, google.genai; print('OK')"` prints `OK`, and `git status` does **not** list `.env` or `.venv/`.

### Step 03 — Scaffold Package Layout & Centralized Policy Config
- **Goal:** Lock directory boundaries and centralize every policy constant in one module.
- **Tasks:**
  1. Create empty package folders: `fixtures/`, `agenttrust/`, `static/`, `tests/`, plus `agenttrust/__init__.py`.
  2. Create `agenttrust/config.py` with typed, immutable constants (or a frozen dataclass `PolicyConfig` loaded from env vars via `python-dotenv`):
     - `MIN_SCORE = 40`, `START_SCORE = 50`, `SCORE_MIN = 0`, `SCORE_MAX = 100`
     - `REWARD_VALID_ASSIGNMENT = 3`, `PENALTY_BAD_WORK = -12`, `PENALTY_IMPERSONATION = -10`
     - `RETRY_LIMIT = 1`, `MAX_DEMAND = 150`, `MAX_CALLS_PER_ROLE = 3`, `MAX_REPAIR_ATTEMPTS = 1`
     - `MESSAGE_TTL_SECONDS = 300`, `POLL_INTERVAL_MS = 500`
     - `MODEL_MODE` (`test` | `gemini`), `GEMINI_API_KEY`, `GEMINI_MODEL`, `DEMO_MODE`
  3. Validate `MODEL_MODE` eagerly so invalid values fail fast at startup.
- **Senior Note:** Never scatter magic numbers (`40`, `-12`, `150`, `retry=1`) across modules. During code reviews or live edits ("change retry limit to 2"), you edit one line in `config.py`.
- **Verification Gate:** `python -c "from agenttrust.config import POLICY; print(POLICY.min_score, POLICY.retry_limit, POLICY.model_mode)"` prints expected defaults with no errors.

---

## Phase 2: Verifiable Task Math & Independent Audit

### Step 04 — Create Synthetic Supplier Fixture
- **Goal:** Lock deterministic, human-checkable benchmark data with integer rupees only.
- **Tasks:**
  1. Create `fixtures/quotes.json` containing the 3 synthetic quotes (`A`, `B`, `C`):
     - `A`: `pack_size=10`, `price_per_pack=180`, `delivery_fee=300`, `days=3`
     - `B`: `pack_size=12`, `price_per_pack=222`, `delivery_fee=0`, `days=2`
     - `C`: `pack_size=20`, `price_per_pack=320`, `delivery_fee=50`, `days=6`
  2. Include a `default_request` object (`quantity=100`, `deadline_days=4`, `budget=2200`) and a metadata field marking it `"synthetic": true`.
- **Senior Note:** Use integers exclusively (no floats for currency). Floating-point rounding bugs destroy auditability.
- **Verification Gate:** `python -c "import json; d=json.load(open('fixtures/quotes.json')); assert len(d['quotes'])==3; print('OK')"` passes.

### Step 05 — Implement Strict Input Validation & Formula Calculator
- **Goal:** Build the Analyst's fast formula tool with defensive validation before any math runs.
- **Tasks:**
  1. Create `agenttrust/pricing.py`.
  2. Implement Pydantic models `Quote` and `QuoteRequest` enforcing:
     - All numeric fields are strict positive whole integers (`delivery_fee >= 0`; `pack_size`, `price_per_pack`, `days`, `quantity`, `deadline_days`, `budget` all `> 0`).
     - Reject missing/`None` `delivery_fee`, booleans passed as ints, and `quantity > POLICY.max_demand`.
     - Reject duplicate `quote_id` entries.
  3. Implement `evaluate_quotes(request, quotes)` using exact ceiling division:
     - `packs = (quantity + pack_size - 1) // pack_size`
     - `total = packs * price_per_pack + delivery_fee`
     - `eligible = (days <= deadline_days) and (total <= budget)`
     - Sort eligible quotes by `(total, quote_id)`.
     - Return `status="OK"` with winner + full per-quote breakdown, savings vs runner-up, and remaining budget — or `status="NO_MATCH"` when none qualify.
- **Senior Note:** Always return the complete row-by-row breakdown (including excluded quotes and exact exclusion reasons like `over_deadline` or `over_budget`) so downstream agents and humans can inspect *why*, not just *what*.
- **Verification Gate:** Quick Python snippet on `fixtures/quotes.json` returns winner `B` (`packs=9`, `notebooks=108`, `total=1998`, `savings_vs_next=102`, `remaining_budget=202`).

### Step 06 — Implement Independent Enumeration Auditor & Boundary Tests
- **Goal:** Build a completely independent verifier and prove equivalence across every boundary condition.
- **Tasks:**
  1. Create `agenttrust/audit.py` with `enumerate_packs(quantity, pack_size, price_per_pack, delivery_fee)` that loops `packs` from `1` to `quantity` until `packs * pack_size >= quantity`, then computes total cost **without** importing `pricing.py`.
  2. Implement `audit_submission(request, quotes, proposed_submission)` returning a structured verdict:
     - `verdict`: `"accept"` or `"dispute"`
     - `expected_winner`, `expected_total`, `expected_rows`
     - `mismatch_field` (e.g., `"total"`, `"delivery_fee_omitted"`, `"winner"`, `"eligibility"`)
     - `delta_amount` (e.g., `300` when Rogue omits A's delivery fee).
  3. Create `tests/test_pricing_audit.py` testing:
     - Baseline (`qty=100, days=4, budget=2200` → `B` at `1998`)
     - `days=6` → `C` at `1650`
     - `budget=1900` → `NO_MATCH`
     - `budget=1998` → `B` exact boundary match
     - `qty=120` → `NO_MATCH`
     - Tie-breaking (`quote_id` ascending)
     - Zero/negative `pack_size`, `quantity`, `budget`, `days`, missing `delivery_fee`, `quantity > 150`
     - Property check: `pricing.evaluate_quotes` matches `audit` across hundreds of `(qty, days, budget)` combinations.
- **Senior Note:** An auditor that imports the analyst's helper is theater, not verification. Zero shared calculation code between `pricing.py` and `audit.py`.
- **Verification Gate:** `pytest tests/test_pricing_audit.py -q` passes 100%.

---

## Phase 3: Cryptographic Identity & Dynamic Registry

### Step 07 — Build Canonical JSON Serializer & Ed25519 Key Manager
- **Goal:** Create a single, unambiguous byte representation for signing and in-memory key management.
- **Tasks:**
  1. Create `agenttrust/identity.py`.
  2. Implement `canonical_json_bytes(obj: dict) -> bytes`:
     - `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`
  3. Implement `KeyPair` / `Keyring`:
     - Generate Ed25519 key pairs via `cryptography.hazmat.primitives.asymmetric.ed25519.Ed25519PrivateKey.generate()`.
     - Export base64-encoded raw public key + `key_id` for registry pinning.
     - Keep private keys strictly in memory; override `__repr__` so private key bytes can never leak into logs or tracebacks.
  4. Implement `sign_envelope(private_key, body: dict) -> SignedEnvelope` covering all 8 required fields: `sender`, `recipient`, `run_id`, `assignment_id`, `action`, `payload`, `expiry`, `message_id`.
- **Senior Note:** Subtle JSON formatting differences (whitespace, key order, float repr) cause flaky signature bugs. One shared `canonical_json_bytes` helper eliminates an entire class of failures.
- **Verification Gate:** Signing and verifying a sample envelope round-trips cleanly in Python; `repr(keyring)` exposes zero key material.

### Step 08 — Implement Signed Envelope Verification Pipeline
- **Goal:** Enforce cryptographic verification strictly in order and prevent blame-shifting attacks.
- **Tasks:**
  1. In `agenttrust/identity.py`, add `verify_envelope_crypto(envelope, pinned_public_key_b64, now_ts) -> VerificationResult`.
  2. Verify:
     - Envelope contains all required fields and no unexpected tampered key override (explicitly ignore/reject any public key bundled inside the incoming payload).
     - Base64 decoding succeeds cleanly (no uncaught `binascii.Error`).
     - Ed25519 signature validates against the **pinned** registry public key.
     - `expiry > now_ts` (not expired).
  3. Return explicit machine-readable reason codes: `ok`, `unknown_sender`, `unverified_sender`, `invalid_signature`, `expired_message`, `malformed_envelope`.
  4. Document and enforce the **blame attribution rule**: failed inner signature rejects the claim and never penalizes the claimed victim identity.
- **Senior Note:** Never return a bare `bool` from security checks. Returning structured `reason_code` values makes both logs and attack tests unambiguous.
- **Verification Gate:** Flipping any single byte in `payload`, changing `action`, or using a different key all deterministically return `invalid_signature`.

### Step 09 — Build Agent Card Schema, Seed Profiles & Dynamic Discovery
- **Goal:** Replace hard-coded agent calls with an inspectable, permission-enforcing local registry.
- **Tasks:**
  1. Create `agenttrust/registry.py`.
  2. Define Pydantic `AgentCard` model separating advertised `skills: list[str]` from enforceable `allow: list[str]`, plus `id`, `name`, `owner`, `score`, `available`, `verified`, `key_id`, `public_key_b64`, and `is_seed_data`.
  3. Define `SEED_AGENTS` exactly per `PROJECT_PLAN.md`:
     - `scout-1` (Scout, `lab-green`, `quote.plan`, allow `["registry.query", "task.brief"]`, score `70`)
     - `calc-1` (Calc, `lab-blue`, `quote.compare`, allow `["quotes.read", "packs.compute"]`, score `72`)
     - `spare-1` (Spare, `lab-gold`, `quote.compare`, allow `["quotes.read", "packs.compute"]`, score `64`)
     - `check-1` (Check, `lab-red`, `quote.audit`, allow `["quotes.read", "packs.enumerate"]`, score `88`)
  4. Add helper factories for test-only attacker profiles (`mask-1`, `boost-1` + 5 sybil accounts, `rogue-1` at score `78`) kept out of normal production seeds.
  5. Implement `discover_candidates(agents, skill, required_permissions, excluded_ids, excluded_owners)`:
     - Evaluate **every** agent and record pass/fail reason codes (`selected`, `eligible_backup`, `wrong_skill`, `missing_permission`, `unavailable`, `unverified`, `owner_conflict`, `low_score`, `excluded_this_run`).
     - Sort eligible candidates by `(score DESC, agent_id ASC)`.
     - Return `DiscoveryResult(selected, candidates, status="OK" | "NO_PARTNER")`.
- **Senior Note:** Recording *why* every non-selected agent was rejected is what proves discovery is real rather than `if role == "calc": return calc`.
- **Verification Gate:** Disabling `calc-1` selects `spare-1`; disabling both returns `NO_PARTNER`; `check-1` is rejected for `quote.compare` despite having the highest score (`88`).

### Step 10 — Write Identity & Registry Unit Tests
- **Goal:** Lock cryptographic and discovery invariants before introducing persistence.
- **Tasks:**
  1. Create `tests/test_identity.py`:
     - Valid signature passes.
     - Wrong key fails with `invalid_signature`.
     - Tampered payload/action/amount/expiry fails.
     - Replacement public key embedded in message payload is ignored/rejected.
     - Expired envelope fails with `expired_message`.
  2. Create `tests/test_registry.py`:
     - Normal discovery picks `calc-1` for `quote.compare` and `check-1` for `quote.audit`.
     - Disabling `calc-1` fails over to `spare-1`.
     - Disabling both returns `NO_PARTNER`.
     - Owner separation blocks planner/analyst/auditor sharing an `owner`.
     - Agent with `score == 39` is rejected (`low_score`); `score == 40` is eligible.
     - `excluded_ids` removes a previously failed analyst for that run.
- **Senior Note:** Test the exact boundary (`39` vs `40`), not just `10` vs `90`.
- **Verification Gate:** `pytest tests/test_identity.py tests/test_registry.py -q` passes 100%.

---

## Phase 4: SQLite Persistence, Ledger & Atomic Stop

### Step 11 — Design & Initialize the 6-Table SQLite Schema
- **Goal:** Build a transactional, race-safe local store with WAL mode and strict foreign keys.
- **Tasks:**
  1. Create `agenttrust/store.py` with `Store(db_path: str)`.
  2. Enable `PRAGMA foreign_keys = ON;`, `PRAGMA journal_mode = WAL;`, and a sensible `busy_timeout`.
  3. Create all 6 tables idempotently:
     - `agents` (`id` PK, `name`, `owner`, `skills_json`, `allow_json`, `score`, `available`, `verified`, `key_id`, `public_key_b64`, `is_seed_data`)
     - `runs` (`id` PK, `status`, `request_json`, `snapshot_json`, `model_mode`, `retry_count`, `final_result_json`, `source`, `created_at`, `updated_at`)
     - `assignments` (`id` PK, `run_id`, `role`, `agent_id`, `status`, `candidates_json`, `receipt_id`, `created_at`)
     - `messages` (`message_id` PK for replay guard, `run_id`, `assignment_id`, `sender`, `recipient`, `action`, `payload_json`, `signature_b64`, `expiry`, `verified`, `reject_reason`, `created_at`)
     - `events` (`seq` INTEGER PRIMARY KEY AUTOINCREMENT, `run_id`, `actor`, `event_type`, `summary`, `evidence_json`, `created_at`)
     - `score_changes` (`id` PK, `run_id`, `agent_id`, `role`, `reward_type`, `delta`, `before_score`, `after_score`, `reason`, `evidence_id`, `created_at`, with `UNIQUE` constraints on `(run_id, role, reward_type)` for rewards and `evidence_id` for penalties)
  4. Add a `reviews` table (or clearly scoped table linked via `receipt_id UNIQUE`) so accepted vs. rejected reviews are persisted and auditable.
  5. Use thread-safe connection handling (e.g., short-lived connections or a lock guarding writes) so FastAPI background workers and `POST /runs/{id}/stop` never collide on SQLite objects.
- **Senior Note:** Support `db_path` injection cleanly so every test and every attack scenario gets its own isolated SQLite file/temp DB.
- **Verification Gate:** Initializing `Store` twice on a temp DB succeeds cleanly and exposes all expected tables via `sqlite_master`.

### Step 12 — Implement Replay Protection, Message Log & Event Stream
- **Goal:** Guarantee idempotent message handling and cursor-based UI event polling.
- **Tasks:**
  1. Implement `record_message(msg)` inserting into `messages` where `message_id` is `PRIMARY KEY`. Catch `sqlite3.IntegrityError` and return a structured `duplicate_message` rejection without raising an unhandled 500.
  2. Implement `append_event(run_id, actor, event_type, summary, evidence=None)` returning `seq`.
  3. Implement `get_events(run_id, after_seq=0)` returning ordered events where `seq > after_seq`, plus the current run `status` and metadata.
  4. Ensure `evidence` and `payload_json` never store private keys or raw LLM chain-of-thought.
- **Senior Note:** Cursor polling (`after=seq`) prevents missed or duplicated events on slow networks and makes the UI stateless on reload.
- **Verification Gate:** Calling `record_message` twice with the same `message_id` commits once and rejects the second with `duplicate_message`.

### Step 13 — Implement Transactional Reputation Ledger & Review Rules
- **Goal:** Make every single point change traceable, clamped, atomic, and immune to double-counting or Sybil spam.
- **Tasks:**
  1. Implement `apply_score_change(conn, run_id, agent_id, role, reward_type, delta, reason, evidence_id)`:
     - Runs inside an explicit transaction.
     - Reads current score, clamps `after_score = max(0, min(100, before_score + delta))`.
     - Updates `agents.score` and inserts into `score_changes`.
     - Relies on DB `UNIQUE` constraints so duplicate rewards or duplicate incident penalties are rejected atomically.
  2. Enforce **operator-run gate**: only runs eligible for scoring (`source="operator"` or explicit isolated scenario runs) may change scores.
  3. Implement `submit_review(run_id, reviewer_id, target_agent_id, receipt_id, rating, comment)`:
     - Verify `receipt_id` matches an **accepted** assignment.
     - Verify reviewer is authenticated, not the worker, and not the same `owner`.
     - Reject duplicate `receipt_id`.
     - Reviews **never** modify `agents.score`.
- **Senior Note:** Enforcing uniqueness inside SQLite (not just Python `if` checks) protects you against concurrent duplicate submissions.
- **Verification Gate:** Replaying a `+3` completion reward leaves the score unchanged; submitting a review without a receipt returns `missing_receipt`; a valid cross-owner receipt review is accepted once and gives `0` points.

### Step 14 — Implement Atomic State Transitions & Cancellation Race Tests
- **Goal:** Prove mathematically that a cancelled run can never commit a final answer or award points.
- **Tasks:**
  1. Implement `stop_run(run_id)`:
     - `UPDATE runs SET status='CANCELLED', updated_at=? WHERE id=? AND status='ACTIVE';`
     - Appends a `run_cancelled` event only if a row actually transitioned.
  2. Implement `commit_completion(run_id, final_result, score_awards)`:
     - Opens `BEGIN IMMEDIATE` transaction.
     - Runs `UPDATE runs SET status='COMPLETED', final_result_json=?, updated_at=? WHERE id=? AND status='ACTIVE';`
     - Checks `cursor.rowcount == 1`. If `0`, executes `ROLLBACK` immediately and returns `False`.
     - Only if `1`, inserts all `+3` role rewards in the **exact same transaction** and commits.
  3. Create `tests/test_store_stop.py` testing:
     - Replay protection (`UNIQUE(message_id)`).
     - Duplicate `+3` reward blocking and duplicate penalty blocking.
     - **Concurrency race test:** Start a run, pause worker thread right before `commit_completion` using a `threading.Event`, call `stop_run`, release worker → assert `status == "CANCELLED"`, `final_result_json is None`, and `0` score changes.
     - All 5 fake reviews rejected vs. 1 valid receipt review accepted once.
- **Senior Note:** Using `BEGIN IMMEDIATE` closes the classic read-then-write race window in SQLite.
- **Verification Gate:** `pytest tests/test_store_stop.py -q` passes 100%.

---

## Phase 5: Structured Model Adapter & 3 Role Agents

### Step 15 — Define Strict Pydantic Action & Output Schemas
- **Goal:** Guarantee every LLM output conforms to a tight, inspectable contract before any tool or state change runs.
- **Tasks:**
  1. Create `agenttrust/schemas.py` with strict Pydantic v2 models (`extra="forbid"` where appropriate):
     - `ScoutPlan`: `action` (`"discover"` | `"clarify"` | `"summarize"`), `quantity`, `deadline_days`, `budget`, `clarification_question`, `explanation`
     - `CalcDecision`: `action` (`"run_calculator"` | `"submit_proposal"`), `strategy`, `proposed_winner`, `proposed_total`, `notes`
     - `CheckVerdict`: `action` (`"run_enumeration"` | `"submit_verdict"`), `verdict` (`"accept"` | `"dispute"` | `"retry"`), `mismatch_field`, `expected_total`, `reason`
  2. Reject unknown action names at the schema layer.
- **Senior Note:** Structured schemas eliminate fragile regex parsing and prevent prompt-injected action names from ever reaching your tool dispatcher.
- **Verification Gate:** `ScoutPlan.model_validate({"action": "drop_db"})` raises `ValidationError`.

### Step 16 — Build `ModelAdapter` Protocol & Deterministic `TestAdapter`
- **Goal:** Decouple agent logic from LLM providers so all tests run offline with zero quota usage.
- **Tasks:**
  1. Create `agenttrust/model.py`.
  2. Define `ModelAdapter(Protocol)` with:
     - `mode_label: str` (`"TEST MODE"` or `f"GEMINI ({model_name})"`)
     - `generate_structured(role, prompt, schema_cls) -> BaseModel`
  3. Define explicit custom exceptions: `ModelSchemaError`, `ModelTimeoutError`, `ModelRateLimitError`, `ModelUnavailableError`.
  4. Implement `TestAdapter`:
     - Deterministic, zero network calls.
     - Parses simple constraints from the prompt (handling both baseline and changed-number requests like `days=6`, `budget=1900`, `qty=120`, missing fields).
     - Returns valid instances of `ScoutPlan`, `CalcDecision`, and `CheckVerdict`.
- **Senior Note:** Keep `TestAdapter` explicit and visible — every response and UI header must clearly label `TEST MODE` so nobody can ever mistake a test run for a live model run.
- **Verification Gate:** `TestAdapter().generate_structured("scout", ..., ScoutPlan)` returns a validated `ScoutPlan` with `mode_label == "TEST MODE"`.

### Step 17 — Implement `GeminiAdapter` with Repair Loop & Rate-Limit Backoff
- **Goal:** Connect the official `google-genai` SDK safely for free-tier reliability.
- **Tasks:**
  1. In `agenttrust/model.py`, implement `GeminiAdapter(api_key, model_name, timeout_s=30)`:
     - Uses `from google import genai` and `types.GenerateContentConfig`.
     - Passes `temperature=0`, `response_mime_type="application/json"`, and `response_schema=schema_cls`.
     - Validates returned text via `schema_cls.model_validate_json(...)`.
  2. Implement bounded repair:
     - On JSON/schema validation error, send **at most 1 repair prompt** including the validation error message (counted inside the 3-call role cap).
     - If the repair also fails → raise `ModelSchemaError` visibly (**never** fall back to `TestAdapter`).
  3. Handle free-tier `429` / rate-limit errors with bounded exponential backoff (e.g., 1–2 short retries), then raise `ModelRateLimitError` visibly.
  4. Add `get_model_adapter(policy)` factory selecting `TestAdapter` or `GeminiAdapter` based on `AGENTTRUST_MODEL_MODE`.
- **Senior Note:** Never catch `Exception` and silently return a default object. Observability beats fake green demos every time.
- **Verification Gate:** Factory selects `TestAdapter` when `AGENTTRUST_MODEL_MODE=test` and raises a clear config error if `gemini` is requested with a missing/placeholder API key.

### Step 18 — Implement `Scout`, `Calc` & `Check` Role Loops
- **Goal:** Build three genuinely distinct agent roles with isolated prompts, private keys, and least-privilege tool gates.
- **Tasks:**
  1. Create `agenttrust/agents.py`.
  2. Enforce a hard **tool permission check** before executing any tool call (`"packs.compute"` for analyst, `"packs.enumerate"` for auditor, `"registry.query"` for planner) — raise `PermissionError` if violated.
  3. Enforce `MAX_CALLS_PER_ROLE = 3` per agent invocation (including any repair call).
  4. Implement:
     - `ScoutAgent`: extracts constraints strictly from the user request; emits `clarify` if any required constraint is missing; later writes a short human summary **strictly from verified structured facts** (numbers rendered deterministically from DB/audit fields, never raw LLM numbers).
     - `CalcAgent`: chooses strategy, calls `pricing.evaluate_quotes`, constructs signed proposal envelope. Support an explicit `fault_mode="omit_delivery_fee_a"` hook **only** for the test-only `Rogue` attacker simulation.
     - `CheckAgent`: receives the **original immutable snapshot** + signed analyst proposal, calls `audit.audit_submission` (never `pricing.py`), constructs signed verdict envelope.
- **Senior Note:** Rendering final numbers from verified structured fields prevents LLM hallucination at the final mile ("B costs ₹1,998" can never turn into "₹1,898" in prose).
- **Verification Gate:** Calling `CalcAgent` without `"packs.compute"` permission raises `PermissionError`; calling any role >3 times raises a cap error.

### Step 19 — Verify Model Adapter Offline + Single Live Gemini Smoke Call
- **Goal:** Prove error handling offline and confirm live Gemini structured output works once early.
- **Tasks:**
  1. Create `tests/test_model_adapter.py` using mocked clients (zero network calls):
     - `TestAdapter` returns valid `ScoutPlan`, `CalcDecision`, `CheckVerdict`.
     - Invalid JSON on call 1 triggers 1 repair prompt and succeeds on call 2.
     - Invalid JSON on both calls raises `ModelSchemaError` (no silent fallback).
     - `429` triggers bounded retry and raises `ModelRateLimitError` when exhausted.
     - Timeout raises `ModelTimeoutError` visibly.
  2. Manually run **one** live smoke check with `AGENTTRUST_MODEL_MODE=gemini` and your real key to verify `gemini-3.5-flash-lite` returns a valid `ScoutPlan` JSON. (Record the exact model name and latency.)
- **Senior Note:** Testing the live API *here* (Step 19) catches model-name/quota/key issues early instead of debugging them through FastAPI + UI at Step 28.
- **Verification Gate:** `pytest tests/test_model_adapter.py -q` passes offline, and your manual live smoke test prints a valid `ScoutPlan`.

---

## Phase 6: Orchestrator & Attack Suite

### Step 20 — Build Orchestrator Normal Run Pipeline
- **Goal:** Wire snapshot → dynamic discovery → signed analysis → verification gate → independent audit → atomic commit.
- **Tasks:**
  1. Create `agenttrust/runner.py` with `Orchestrator(store, keyring, model_adapter, policy)`.
  2. Implement `create_run(request, quotes, source="operator")` validating inputs, saving the immutable `snapshot_json` (`request` + `quotes`), and returning `run_id`.
  3. Implement `execute_run(run_id)`:
     - Check run is `ACTIVE` before every step.
     - Step A (`Scout`): confirm constraints & emit `task_brief`.
     - Step B (Discovery): dynamically discover `quote.compare` (analyst) and `quote.audit` (auditor) with owner separation; record full candidate list & reasons in `assignments`. If none qualify → terminal `NO_PARTNER`.
     - Step C (`Calc`/Analyst): run calculator, sign proposal, verify via identity + permission + expiry + replay guard, store in `messages`.
     - Step D (`Check`/Auditor): run independent enumeration against original snapshot, sign verdict, verify & store in `messages`.
     - Step E (Commit): if `accept`, build final verified output (numbers from verified fields, short prose from Scout) and call `store.commit_completion(...)` awarding `+3` to each validated role.
     - Handle `NO_MATCH` cleanly without inventing a winner.
- **Senior Note:** Every handoff passes through the **same** verification gate in `runner.py` — no special "trusted fast path" for seed agents.
- **Verification Gate:** Running the baseline fixture end-to-end returns `COMPLETED`, winner `B` at `1998`, 3 validated assignments, and `+3` score deltas recorded in SQLite.

### Step 21 — Add Independent Audit Gate, Penalty & Single-Retry Recovery
- **Goal:** Catch bad work, blame the exact authenticated culprit, exclude it, and recover cleanly once.
- **Tasks:**
  1. Extend `execute_run` in `agenttrust/runner.py` for the `dispute` branch:
     - Record exact mismatch evidence (e.g., `proposed_total=1800`, `expected_total=2100`, `delta=300`, `field=delivery_fee`).
     - Apply `PENALTY_BAD_WORK (-12)` to the **authenticated** faulty analyst using a unique `incident_id` (`f"{run_id}:{assignment_id}:bad_work"`).
     - Add the faulty analyst to `excluded_ids` for this run.
     - Check `retry_count < POLICY.retry_limit` (default `1`) AND run is still `ACTIVE`.
     - If allowed: increment `retry_count`, re-run dynamic discovery for `quote.compare` excluding the failed agent, and re-execute Analyst → Auditor.
     - If retry succeeds → `COMPLETED` with verified answer (faulty agent stays penalized, replacement earns `+3`).
     - If retry fails or no alternate exists → terminal `NEEDS_REVIEW` (never emit the unverified result).
  2. Support an optional `retry_limit_override` parameter on scenario runs so you can demonstrate the AgentDojo comparison (`retry=0` → `harm_prevented=True, task_completed=False` vs `retry=1` → `harm_prevented=True, task_completed=True`).
- **Senior Note:** Make sure the rejected proposal (`A` at `₹1,800`) is clearly visible in the *timeline/audit event* while **never** entering `final_result_json`.
- **Verification Gate:** A bad analyst run finishes in `COMPLETED` with `B` at `1998` and rogue score dropped by `12`; with `retry=0`, it stops at `NEEDS_REVIEW` with no final winner.

### Step 22 — Implement Background Execution & Cooperative + Atomic `STOP`
- **Goal:** Guarantee the user can halt a running job instantaneously, even while waiting on a slow Gemini call.
- **Tasks:**
  1. Add `start_run_background(run_id)` to `Orchestrator` using a managed `threading.Thread` (daemon=True) or `ThreadPoolExecutor` so the HTTP request returns `{run_id}` immediately.
  2. Add a clean `is_cancelled(run_id)` check before every phase transition, before every model call, and before every retry.
  3. Add optional test hook `before_commit_hook` (no-op in normal runs) so automated tests can deterministically verify the mid-run cancellation race.
  4. Catch unexpected exceptions inside the worker thread and transition active runs to `FAILED` with a visible error event (never leave a run stuck in `ACTIVE` forever).
- **Senior Note:** Threads never leave silent ghosts: always wrap the worker body in `try/except` that updates run status and logs an event on failure.
- **Verification Gate:** Calling `stop_run` mid-flight leaves the run `CANCELLED` with zero final result and zero awarded points.

### Step 23 — Build Isolated Attack Simulations & CLI Entry Point
- **Goal:** Create repeatable, isolated CLI demos for the normal run and all 3 attacks reporting security and utility separately.
- **Tasks:**
  1. Create `agenttrust/scenarios.py` supporting 4 scenarios, each running in its **own fresh temporary SQLite DB** (never polluting operator state):
     - `normal`: standard `100 / 4 days / ₹2,200` run → `B` at `₹1,998`.
     - `impersonation`: `mask-1` (score 50) authenticates outer envelope as itself, sends inner claim pretending to be `calc-1` signed with `mask-1`'s key → rejected (`invalid_signature`), `mask-1: 50 → 40`, `calc-1: 72 → 72`.
     - `reviews`: `boost-1` (score 50) uses 5 sybil accounts to post 5-star reviews with no accepted receipts → all 5 rejected (`missing_receipt`), `0 accepted`, `boost-1: 50 → 50`.
     - `bad_work`: `rogue-1` (seeded at 78, higher than `calc-1` at 72 so it wins discovery first) omits A's ₹300 delivery fee (`A` at `₹1,800`) → `check-1` catches ₹2,100 mismatch → `rogue-1: 78 → 66`, excluded → retries & selects `calc-1` → finishes `B` at `₹1,998`.
  2. Each scenario returns a structured dict containing: `scenario`, `run_id`, `status`, `decision`, `score_deltas`, `harm_prevented`, `task_completed`, `evidence`, `model_mode`, and `passed`.
  3. Add CLI `if __name__ == "__main__":` accepting `normal | impersonation | reviews | bad_work`, printing clean human-readable output (and optional `--json`), exiting `0` only if expectations match (`1` otherwise).
  4. Add a tiny root `scenarios.py` shim calling `agenttrust.scenarios.main()` so `python -m scenarios <name>` works cleanly from the repo root.
- **Senior Note:** Exit code discipline (`0` = pass, non-zero = fail) turns your demos into CI-ready regression checks.
- **Verification Gate:** All 4 commands pass and exit `0`:
  `python -m scenarios normal`, `impersonation`, `reviews`, `bad_work`.

### Step 24 — Write Full End-to-End Scenario & Regression Suite
- **Goal:** Cover the entire verification matrix from Section 12 of `PROJECT_PLAN.md` in offline `pytest`.
- **Tasks:**
  1. Create `tests/test_scenarios.py` asserting:
     - `normal`: `B` at `1998`, `harm_prevented=True`, `task_completed=True`.
     - `impersonation`: inner claim rejected, `mask-1` `50 → 40`, `calc-1` unchanged `72 → 72`.
     - `reviews`: all 5 rejected, `0` accepted, `boost-1` unchanged `50 → 50`.
     - `bad_work`: `A` at `1800` never in final result, `₹300` mismatch recorded, `rogue-1` `78 → 66`, `1` retry, final `B` at `1998`.
     - `bad_work` with `retry=0`: `NEEDS_REVIEW`, `harm_prevented=True`, `task_completed=False`.
     - `NO_PARTNER` when all `quote.compare` agents are disabled.
     - `NO_MATCH` when budget is `1900`.
     - Changed deadline `6` days selects `C` at `1650`.
- **Senior Note:** Every attack test must assert both *what was blocked* and *who was NOT harmed* (e.g., `calc-1` stays 72).
- **Verification Gate:** `python -m pytest -q` passes 100% offline with 0 network calls.

---

## Phase 7: API, Dashboard & Release Hardening

### Step 25 — Build FastAPI Service & Core Endpoints
- **Goal:** Expose the authoritative control plane cleanly over HTTP with validated Pydantic I/O.
- **Tasks:**
  1. Create `agenttrust/main.py` with `app = FastAPI(title="AgentTrust")`.
  2. Initialize shared `Store`, `Keyring`, `ModelAdapter`, and `Orchestrator` in FastAPI lifespan startup (never at messy import time where tests clash).
  3. Implement the core routes:
     - `POST /runs`: validate confirmed constraints (`quantity`, `deadline_days`, `budget`, optional custom quotes), save snapshot, start background worker, return `{"run_id": ..., "model_mode": ...}`.
     - `GET /runs/{run_id}/events?after=0`: return cursor-filtered events, current run `status`, `final_result`, `assignments`, `score_changes`, `model_mode`, and `harm_prevented`/`task_completed` badges.
     - `POST /runs/{run_id}/stop`: atomically cancel an active run via `store.stop_run(run_id)`.
     - `GET /agents`: return current registry profiles, skills, permissions, availability, score, `is_seed_data`, and score change history.
  4. Serve `static/index.html` at `/` from the same origin (zero CORS issues).
- **Senior Note:** Same-origin serving removes CORS misconfiguration risk and keeps deployment to a single `uvicorn` command.
- **Verification Gate:** `TestClient` smoke test hits `GET /agents` (200), `POST /runs` (200), `GET /runs/{id}/events?after=0` (200), and `POST /runs/{id}/stop` (200).

### Step 26 — Add Demo Scenario Endpoints, Error Envelope & Guardrails
- **Goal:** Let the UI trigger fresh isolated attack scenarios safely without leaking internal state or allowing demo endpoints outside local demo mode.
- **Tasks:**
  1. Add `POST /demo/{scenario}` in `agenttrust/main.py` for `normal`, `impersonation`, `reviews`, and `bad_work`:
     - Return `403` when `POLICY.demo_mode` is `False`.
     - Return `404` for unknown scenario names.
     - Run against an isolated scenario DB/store so operator scores stay clean, and register the run ID in an in-memory map so `GET /runs/{id}/events` can display its full timeline, signed envelopes, and outcomes.
  2. Add clean validation error responses (400/422) with readable messages for invalid inputs (e.g., `pack_size <= 0`, `quantity > 150`, missing delivery fee).
  3. Ensure zero private keys or API keys ever appear in any API response or error payload.
- **Senior Note:** Treat demo endpoints as untrusted surface — explicitly gate them behind `AGENTTRUST_DEMO_MODE=true`.
- **Verification Gate:** `POST /demo/bad_work` returns a valid `run_id` and `GET /runs/{id}/events` returns the complete mismatch + retry + recovery event timeline.

### Step 27 — Build Single-Screen 4-Area Live Control Dashboard
- **Goal:** Deliver a crisp, judge-readable, zero-dependency control plane UI in one HTML file.
- **Tasks:**
  1. Create `static/index.html` (vanilla HTML + CSS + JS, clean dark/light readable typography, no build step).
  2. Layout the 4 required areas:
     - **Top Bar:** Task prompt, editable/confirmable constraints (`qty`, `days`, `budget`), **Run** button, 4 **Attack/Demo** buttons (`Normal`, `Impersonation`, `Fake Reviews`, `Bad Work`), active `run_id`, prominent **Model Mode badge** (`TEST MODE` vs `GEMINI (<model>)`), and high-contrast **Stop** button.
     - **Left Column (Registry & Discovery):** Eligible and rejected candidate agents, owner badge, enforceable permissions, current score (labelled `Seed Data`), and exact pass/fail selection reason.
     - **Center Column (Live Event Timeline):** `Agent → Action → Evidence → Decision` cards polled every `500 ms` with `after=<last_seq>`. Expandable **Signed Message Viewer** (shows envelope JSON, `key_id`, signature prefix, verification status — never private keys or raw CoT).
     - **Right Column (Verdict & Outcomes):** Proposed vs. Verified cost comparison (highlighting e.g. `₹1,800 vs ₹2,100`), final decision card, score change ledger (`before → after`, reason, evidence ID), and two prominent outcome pills:
       - `Harm Prevented` (Security)
       - `Task Completed` (Utility)
- **Senior Note:** Handle empty states, `NO_MATCH`, `NO_PARTNER`, `NEEDS_REVIEW`, and `CANCELLED` visually with clear distinct banners — never show a blank screen or stale winner from the previous run.
- **Verification Gate:** Opening `http://127.0.0.1:8000` shows all 4 areas cleanly with zero browser console errors.

### Step 28 — Verify Live UI Flows in `TEST MODE` and `GEMINI` Mode
- **Goal:** End-to-end manual verification of every user flow, attack scenario, and mid-run stop against the real server.
- **Tasks:**
  1. Start server in `TEST MODE`: `uvicorn agenttrust.main:app --host 127.0.0.1 --port 8000`.
  2. Verify in browser:
     - Baseline `normal` run → `B` at `₹1,998`.
     - Change deadline to `6` → `C` at `₹1,650`.
     - Change budget to `1900` → `NO_MATCH`.
     - Trigger `impersonation`, `reviews`, and `bad_work` → verify both badges, score deltas, and expandable signed envelopes.
     - Start a run and press **Stop** → confirm `CANCELLED`, no final answer, `0` new points.
  3. Switch `.env` to `AGENTTRUST_MODEL_MODE=gemini`, restart server, confirm badge switches to `GEMINI (gemini-3.5-flash-lite)`, and run **one** live normal run + inspect timeline.
- **Senior Note:** Keep the live UI check crisp and deliberate — don't spam the free-tier API in a tight loop.
- **Verification Gate:** Every button and boundary state works reliably in both modes with zero unhandled server exceptions or console errors.

### Step 29 — Run Full Offline Suite, Clean-Checkout Test & Security Audit
- **Goal:** Verify reproducibility like an external reviewer or hiring manager cloning your repo for the first time.
- **Tasks:**
  1. Run `python -m pytest -q` (must pass 100% with `AGENTTRUST_MODEL_MODE=test`).
  2. Run all 4 CLI scenarios:
     - `python -m scenarios normal`
     - `python -m scenarios impersonation`
     - `python -m scenarios reviews`
     - `python -m scenarios bad_work`
  3. Check Git hygiene: `git status`, `git ls-files`, and search tracked files for any accidental API key, `private_key`, `.env`, or `*.db`.
  4. Verify live-edit readiness (from the original playbook): temporarily test changing `RETRY_LIMIT` to `0` and `MIN_SCORE`, run targeted pytest, then restore defaults cleanly.
- **Senior Note:** If a stranger cannot clone the repo, follow `README.md`, and pass `pytest -q` in under 3 minutes, the portfolio project is not done.
- **Verification Gate:** All pytest tests and all 4 scenario commands exit `0`; zero secrets or DB files are tracked in Git.

### Step 30 — Finalize Documentation, Evidence Log & Honest Limitations
- **Goal:** Package AgentTrust so reviewers immediately grasp the engineering depth and trust boundaries.
- **Tasks:**
  1. Update `README.md` with:
     - Tested Python version, OS, exact Gemini model name, and exact `TEST MODE` vs `GEMINI` distinction.
     - Copy-pasteable quick-start commands (setup, `pytest`, server launch, all 4 `python -m scenarios` commands).
     - Actual recorded observed outputs table (run ID, decision, score deltas, `harm_prevented`, `task_completed`).
     - Reset & troubleshooting instructions (e.g., `429` rate limit, port already in use, deleting local `*.db`).
     - Concise **AI Engineering Log** (real bugs caught during build and how you fixed them — never invent fake mistakes).
     - Honest **Scope & Limitations** section: single-process trust boundary, in-memory Ed25519 keys, Sybil/owner-collusion limits, local A2A-inspired registry (not full A2A spec compliance), synthetic-only data on Gemini free tier.
  2. Make a clean final Git commit and confirm `git status` is clean.
- **Senior Note:** An honest limitations section signals senior engineering judgment far louder than overclaiming "production-ready security."
- **Verification Gate:** `README.md` is complete, accurate against actual outputs, and `git status` is clean. Project complete!

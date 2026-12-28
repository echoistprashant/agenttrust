# Deploying AgentTrust on Render (`TEST MODE` Showcase)

This deployment configuration runs AgentTrust as a **deterministic, zero-secret public showcase** on Render's free tier so judges can click the dashboard and run every attack simulation directly.

- **Mode:** `AGENTTRUST_MODEL_MODE=test` (offline deterministic adapter, **no Gemini key**, **no live LLM calls**).
- **Data:** Synthetic notebook supplier quotes only.

## Environment Variables (Blueprint: `render.yaml`)

| Variable | Value | Purpose |
| :--- | :--- | :--- |
| `AGENTTRUST_MODEL_MODE` | `test` | Forces deterministic offline adapter (never calls Gemini) |
| `AGENTTRUST_DEMO_MODE` | `true` | Enables isolated `/demo/{scenario}` buttons |
| `PYTHON_VERSION` | `3.12.6` | Matches locally verified Python version |

> **Never add `GEMINI_API_KEY`, `GEMINI_MODEL`, or `GEMINI_MODELS` to this public deployment.**

## Render Dashboard Setup (One-Time Manual Steps)
1. Go to https://dashboard.render.com and sign in with GitHub.
2. Click **New +** → **Blueprint**.
3. Select the **`echoistprashant/agenttrust`** repository (branch `main`).
4. Render automatically detects **`render.yaml`** (`agenttrust-demo`, Python, `free` plan, health check `/health`).
5. Click **Apply** and wait for the build + health check to turn **Live**.

## Redeploy & Take Down
- **Redeploy:** Push to `main` (auto-deploy) or open the service in Render → **Manual Deploy** → **Deploy latest commit**.
- **Take Down:** Open the service in Render → **Settings** → **Suspend Service** (pause) or **Delete Web Service** (remove completely).

## Honest Limitations
- **Ephemeral SQLite:** Render's free filesystem resets on restarts/deploys, so agent scores and run history return to seed defaults whenever the container restarts.
- **Cold starts:** Free-tier services sleep after ~15 minutes of inactivity; the first request can take 30–60 seconds to wake up.
- **No authentication or rate limiting:** Intended purely for short-lived hackathon/portfolio showcase use with synthetic data and zero secrets.
- **Single-process in-memory Ed25519 keys:** Keys regenerate fresh on each process restart.

## Public URL Post-Deploy Checklist
Once Render gives you your `https://<service>.onrender.com` URL:
1. Open `https://<service>.onrender.com/health` → confirm `{"status":"ok","model_mode":"TEST MODE",...}` (note cold-start time if it slept).
2. Open `https://<service>.onrender.com/` → confirm the Light Editorial UI loads and the badge says **`TEST MODE`**.
3. Click **Run task** (`100 / 4 / 2200`) → confirm **Supplier B — ₹1,998** (`Harm Prevented: YES`, `Task Completed: YES`).
4. Click **Demo: Bad Work** → confirm **Rogue** (`78 → 66`, `-12`), isolated demo registry shows `Rogue`, and recovery finishes with **Supplier B — ₹1,998**.

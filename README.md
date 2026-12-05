<div align="center">

# 🧭 JobPilot AI

### Autonomous Job Discovery & Eligibility Engine

An AI-assisted job-search system that discovers roles, filters them with hard rules, scores them against a verified profile, and **keeps a human in control of every application.**

[**Live Demo**](https://jobpilot-ai-liart.vercel.app/) · [API Docs (local)](http://127.0.0.1:8000/docs) · [Report a Bug](../../issues)

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Supabase-4169E1?logo=postgresql&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Gemini%20%2B%20OpenRouter-8E75B2)

</div>

---

## 📑 Table of Contents

- [Overview](#-overview)
- [Screenshots](#-screenshots)
- [Key Features](#-key-features)
- [How It Works](#-how-it-works)
- [Tech Stack](#-tech-stack)
- [Project Structure](#-project-structure)
- [Local Development](#-local-development)
- [Configuration Reference](#-configuration-reference)
- [Deployment Guide](#-deployment-guide)
- [Security & Privacy](#-security--privacy)
- [Known Limitations](#-known-limitations)

---

## 🔎 Overview

Applying to jobs manually means checking many boards, re-reading the same requirements, and tailoring documents over and over. **JobPilot AI** automates the repetitive parts and leaves the decisions to you:

1. It **discovers** roles from configured job boards and email alerts.
2. It **removes** unsuitable roles with deterministic rules before any AI is involved.
3. It **scores** the rest against a verified master profile using structured LLM output.
4. It **prepares** a tailored resume PDF and cover letter for shortlisted roles.
5. It **never submits for you.** An application is marked as applied only after an admin submits it externally and records a confirmation reference.

The public portfolio page (`/`) displays **aggregate system metrics only**. Candidate data and admin workflows sit behind JWT authentication.

---

## 📸 Screenshots

### Public portfolio

![Hero and decision pipeline](docs/screenshots/hero.png)

| Live aggregate metrics | Human-gated application funnel |
| --- | --- |
| ![Public telemetry](docs/screenshots/metrics.png) | ![Application funnel](docs/screenshots/funnel.png) |

### Private workspace

| Approval queue | HR outreach |
| --- | --- |
| ![Approval queue](docs/screenshots/approval-queue.png) | ![HR outreach](docs/screenshots/hr-outreach.png) |

![Master profile](docs/screenshots/master-profile.png)

> Personal contact details are redacted in the Master profile screenshot.

---

## ✨ Key Features

| Feature | Details |
| --- | --- |
| **Multi-source discovery** | Greenhouse, Lever, RemoteOK, We Work Remotely, and labeled Gmail job alerts, normalized and deduplicated |
| **Deterministic pre-filter** | Experience, work mode, location and other hard constraints applied *before* AI scoring, which saves tokens and avoids bad matches |
| **Structured LLM matching** | Score, tier, eligibility, matched/missing skills and reasoning grounded in the active profile |
| **Resilient LLM routing** | Gemini 2.5 Flash as primary, OpenRouter as automatic fallback |
| **Document generation** | Tailored resume PDF and cover letter per shortlisted role |
| **Human-in-the-loop gate** | Nothing is marked "applied" without admin confirmation and a reference |
| **Optional HR outreach** | Requires a verified public source, explicit approval per email, and a 15-email rolling 24-hour cap |
| **Public telemetry** | `/api/v1/public/stats` exposes aggregate counts and distributions only |
| **Scheduled automation** | GitHub Actions runs discovery and analysis every six hours |

---

## ⚙️ How It Works

```mermaid
flowchart LR
    A[Job boards<br/>+ Gmail alerts] --> B[Normalize &<br/>deduplicate]
    B --> C[Deterministic<br/>pre-filter]
    C --> D[LLM scoring<br/>Gemini → OpenRouter]
    D --> E[Shortlist]
    E --> F[Tailored resume PDF<br/>+ cover letter]
    F --> G{Admin review}
    G -->|Submits externally<br/>+ confirmation ref| H[Marked as applied]
    G -.->|Optional, approved| I[HR outreach via Gmail]
```

### Pipeline stages

1. **Discovery.** Roles from Greenhouse, Lever, RemoteOK, We Work Remotely and labeled Gmail alerts are normalized and deduplicated.
2. **Deterministic pre-filter.** Hard constraints remove unsuitable roles before AI scoring.
3. **Structured matching.** Gemini 2.5 Flash is primary and OpenRouter is the configured fallback. Each result includes score, tier, eligibility, matched and missing skills, and reasoning grounded in the active profile.
4. **Human-in-the-loop application gate.** Shortlisted applications can be prepared into a tailored resume PDF and cover letter. The application is marked as applied only after an admin submits it externally and provides a confirmation reference.
5. **Optional HR outreach.** A verified public source is required to draft outreach. Gmail sends require explicit approval and are subject to a 15-email rolling 24-hour limit.
6. **Public telemetry.** `/api/v1/public/stats` exposes aggregate counts and distributions, never profile or contact data.

---

## 🛠 Tech Stack

| Layer | Technology |
| --- | --- |
| **Frontend** | Vite, React, TypeScript, Tailwind CSS (SPA) |
| **Backend** | Python 3.11+, FastAPI (async), `asyncpg` |
| **Database** | PostgreSQL on Supabase (SQLite for local development) |
| **AI** | Google Gemini 2.5 Flash, OpenRouter (fallback) |
| **Integrations** | Gmail API (OAuth2), Greenhouse, Lever, RemoteOK, We Work Remotely |
| **Auth** | JWT (admin), shared secret for cron endpoints |
| **Hosting** | Vercel (frontend), Render (API), GitHub Actions (scheduler) |

---

## 📂 Project Structure

```text
.
├── backend/                  # FastAPI application
│   ├── app/main.py           # API entry point
│   ├── data/master.md        # Seed master profile
│   ├── generated_resumes/    # Generated PDFs (ephemeral on free hosting)
│   ├── requirements.txt
│   └── .env.example
├── frontend/                 # Vite + React + TypeScript SPA
│   └── vercel.json           # SPA rewrite rules
├── .github/workflows/
│   └── daily_jobpilot.yml    # Scheduled discovery + analysis
└── render.yaml               # Render Blueprint (jobpilot-api)
```

---

## 💻 Local Development

### Prerequisites

- Python 3.11+ and Git
- Node.js and npm

### Backend

From the repository root:

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In `backend/.env`, set a **non-default** `ADMIN_USERNAME`, `ADMIN_PASSWORD` and `JWT_SECRET_KEY`. Add `GEMINI_API_KEY` and, for provider fallback, `OPENROUTER_API_KEY`.

- The default database is local SQLite. Configure `DATABASE_URL` for PostgreSQL when deploying.
- On startup the API creates its tables and seeds an active profile from `backend/data/master.md` if none is active.

| Check | URL |
| --- | --- |
| Health | <http://127.0.0.1:8000/health> |
| API docs | <http://127.0.0.1:8000/docs> |

### Frontend

In a second terminal from the repository root:

```powershell
cd frontend
npm install
$env:VITE_API_BASE_URL = "http://localhost:8000"
npm run dev
```

Open the Vite URL (normally <http://localhost:5173>). To build and lint:

```powershell
npm run build
npm run lint
```

> `VITE_API_BASE_URL` defaults to `http://localhost:8000` if unset.

---

## 🔧 Configuration Reference

| Variable | Where | Purpose |
| --- | --- | --- |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | Backend | Admin login. Use non-default values. |
| `JWT_SECRET_KEY` | Backend | Signs admin JWTs. Use a long random value. |
| `ENCRYPTION_KEY` | Backend | Encrypts stored values. Keep it stable after deployment. |
| `CRON_SECRET` | Backend + GitHub | Authenticates scheduled batch calls via `X-Cron-Secret`. |
| `DATABASE_URL` | Backend | PostgreSQL URL for deployment (defaults to local SQLite). |
| `GEMINI_API_KEY` | Backend | Primary LLM provider. |
| `OPENROUTER_API_KEY` | Backend | Fallback LLM provider. |
| `OPENROUTER_MODEL` | Backend | Fallback model (default `qwen/qwen3-coder:free`). |
| `GMAIL_TOKEN_JSON` | Backend | Gmail OAuth token JSON (alternative to `backend/token.json`). |
| `GMAIL_QUERY` | Backend | Alert query (default `label:JobPilot-Alerts is:unread`). |
| `FRONTEND_ORIGIN` | Backend | Allowed CORS origin(s), comma-separated. |
| `VITE_API_BASE_URL` | Frontend | API origin, with no `/api/v1` suffix. |
| `BACKEND_URL` | GitHub secret | Render API origin for the scheduled workflow. |

---

## 🚀 Deployment Guide

Deploy in this order: **Supabase → API keys → (optional) Gmail → Render → Vercel → GitHub Actions.**

### 1. Supabase PostgreSQL

1. Create a Supabase project and set a strong database password.
2. In **Project Settings → Database**, select a connection string supported by your Render region and network. The session pooler helps when direct IPv6 connectivity is unavailable.
3. Set Render's `DATABASE_URL` to the PostgreSQL URL, URL-encoding special characters in the password.
   - The backend converts `postgresql://` URLs to the async `asyncpg` driver.
   - If the copied URL has `sslmode=require`, use the driver's `ssl=require` query parameter instead.
4. Keep the database password private. Render's local filesystem is ephemeral, so use PostgreSQL rather than SQLite for deployed data.

### 2. Google AI Studio and OpenRouter

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) and set `GEMINI_API_KEY`.
2. Create a key at [OpenRouter](https://openrouter.ai/keys) and set `OPENROUTER_API_KEY` for fallback. Change the model with `OPENROUTER_MODEL` if needed.
3. Never commit keys to `.env`, workflow files, or this repository.

### 3. Gmail OAuth2 and `JobPilot-Alerts` (optional)

Gmail powers job-alert ingestion and outreach sending. Without credentials, Gmail features are disabled gracefully.

1. In [Google Cloud Console](https://console.cloud.google.com/), create or select a project and enable the **Gmail API**.
2. Configure the OAuth consent screen, add your account as a test user if the app is in testing, and create an OAuth client. Grant the scopes you need:
   - `https://www.googleapis.com/auth/gmail.modify` to read and mark alerts
   - `https://www.googleapis.com/auth/gmail.send` for outreach
3. Complete an offline OAuth authorization and obtain a refresh token. Create `backend/token.json` with at least `client_id`, `client_secret`, `refresh_token` and `token_uri` (normally `https://oauth2.googleapis.com/token`). Alternatively, set `GMAIL_TOKEN_JSON` to the JSON object in the deployment environment. The backend reads the local file when `GMAIL_TOKEN_JSON` is unset.
4. In Gmail, create a label named **JobPilot-Alerts** and add a filter for the job-alert senders you want. Apply the label and **do not mark messages as read**. Override the default query with `GMAIL_QUERY` if needed.

> ⚠️ Never commit `token.json` or its contents.

### 4. Render API

1. Push the repository to GitHub and create a Render Blueprint from it. Render reads [`render.yaml`](./render.yaml) and provisions the `jobpilot-api` Python web service on the free plan.
2. Provide the Blueprint's environment values: `DATABASE_URL`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `CRON_SECRET`, `FRONTEND_ORIGIN` and, if using Gmail, `GMAIL_TOKEN_JSON`.
3. Use unique, long random values for the admin password, JWT secret and cron secret. Keep `ENCRYPTION_KEY` stable, since encrypted values may depend on it.
4. Set `FRONTEND_ORIGIN` to the deployed Vercel origin, e.g. `https://your-app.vercel.app`. Separate multiple origins with commas. `http://localhost:5173` and `http://127.0.0.1:5173` are included automatically.
5. Confirm the deployment is healthy at `https://<service>.onrender.com/health`. Free services sleep when idle, and the scheduled workflow retries requests to tolerate cold starts.

### 5. Vercel frontend

1. Import the GitHub repository into Vercel and set the **Root Directory** to `frontend`.
2. Use `npm run build` as the build command and `dist` as the output directory. The checked-in [`frontend/vercel.json`](./frontend/vercel.json) rewrites SPA paths to `index.html`.
3. Set `VITE_API_BASE_URL` to the Render service origin, e.g. `https://jobpilot-api.onrender.com` (no `/api/v1` suffix).
4. After the first deployment, add the exact Vercel origin to Render's `FRONTEND_ORIGIN` and redeploy the API.

### 6. GitHub Actions scheduled automation

[`daily_jobpilot.yml`](./.github/workflows/daily_jobpilot.yml) runs discovery and analysis **every six hours** and supports manual dispatch.

Add these under **GitHub → Settings → Secrets and variables → Actions**:

| Secret | Value |
| --- | --- |
| `BACKEND_URL` | Render API origin, e.g. `https://jobpilot-api.onrender.com` |
| `CRON_SECRET` | The exact same secret configured on Render |

The workflow sends `X-Cron-Secret`, retries each request up to three times with a 15-second delay, and analyzes up to 25 pending jobs per run. Scheduled workflows run from the repository's default branch.

---

## 🔐 Security & Privacy

- **Secrets stay out of Git.** Keep credentials, `token.json` and database URLs in local `backend/.env` or your host's secret settings.
- **Protected by default.** Admin endpoints require a JWT. The discovery and analysis batch endpoints also accept the configured cron secret.
- **Public data is aggregate-only.** The portfolio and `/api/v1/public/stats` never expose profile or contact information.
- **No silent submissions.** Preparing documents does not submit an application. Submission is intentionally not automated.
- **Outreach is rate-limited.** Gmail sends need explicit approval and are capped at 15 per rolling 24 hours.

---

## ⚠️ Known Limitations

- **Cold starts.** Free hosting tiers sleep when idle and have usage limits.
- **Ephemeral storage.** Generated PDFs live under `backend/generated_resumes/` and are **not durable** across Render redeploys. Persistent document storage needs an external object-storage integration.
- **Database.** Use an external PostgreSQL database for deployed data. Do not rely on SQLite in production.

# JobPilot AI

**JobPilot AI — Autonomous Job Discovery & Eligibility Engine** is an AI-assisted job-search system and public portfolio showcase. It discovers roles from configured job boards and email alerts, applies deterministic eligibility filters, scores remaining opportunities against a verified master profile, and requires a human to approve every application.

The public portfolio (`/`) displays aggregate system metrics only. Candidate information and admin workflows are protected behind JWT authentication.

## Architecture

1. **Discovery** — Greenhouse, Lever, RemoteOK, We Work Remotely, and labeled Gmail job alerts are normalized and deduplicated.
2. **Deterministic pre-filter** — Experience, work mode, location, and other hard constraints remove unsuitable roles before AI scoring.
3. **Structured matching** — Gemini 2.5 Flash is primary; OpenRouter is the configured fallback. Results include score, tier, eligibility, matched/missing skills, and reasoning grounded in the active profile.
4. **Human-in-the-loop application gate** — Shortlisted applications can be prepared into a tailored resume PDF and cover letter. The application is marked as applied only after an admin submits it externally and provides a confirmation reference.
5. **Optional HR outreach** — A verified public source is required to draft outreach. Gmail sends require an explicit approval and are subject to a 15-email rolling 24-hour limit.
6. **Public telemetry** — `/api/v1/public/stats` exposes aggregate counts and distributions, not profile or contact data.

The UI is a Vite + React + TypeScript + Tailwind SPA in `frontend/`; the API is FastAPI in `backend/`.

## Local development

### Backend

Requirements: Python 3.11+ and Git. From the repository root:

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In `backend/.env`, set a non-default `ADMIN_USERNAME`, `ADMIN_PASSWORD`, and `JWT_SECRET_KEY`. Add `GEMINI_API_KEY` and, for provider fallback, `OPENROUTER_API_KEY`. The default database is local SQLite; configure `DATABASE_URL` for PostgreSQL when deploying. On startup the API initializes its tables and seeds an active profile from `backend/data/master.md` if one is not active.

Health check: <http://127.0.0.1:8000/health>  
API docs: <http://127.0.0.1:8000/docs>

### Frontend

In a second terminal from the repository root:

```powershell
cd frontend
npm install
$env:VITE_API_BASE_URL = "http://localhost:8000"
npm run dev
```

Open the Vite URL (normally <http://localhost:5173>). Production build and lint:

```powershell
npm run build
npm run lint
```

The frontend reads `VITE_API_BASE_URL`; it defaults to `http://localhost:8000`.

## Service setup

### 1. Supabase PostgreSQL

1. Create a Supabase project and set a strong database password.
2. In **Project Settings → Database**, select a connection string supported by your Render region/network (the session pooler is useful when direct IPv6 connectivity is unavailable).
3. Set Render's `DATABASE_URL` to the PostgreSQL URL, URL-encoding special characters in the password. The backend converts `postgresql://` URLs to the async `asyncpg` driver. If the copied URL has `sslmode=require`, use the driver's `ssl=require` query parameter instead.
4. Keep the database password private. Render's local filesystem is ephemeral; use PostgreSQL rather than SQLite for deployed data.

### 2. Google AI Studio and OpenRouter

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) and set `GEMINI_API_KEY`.
2. Create an OpenRouter API key at [OpenRouter](https://openrouter.ai/keys) and set `OPENROUTER_API_KEY` for fallback. The default fallback model is `qwen/qwen3-coder:free`; it can be changed with `OPENROUTER_MODEL`.
3. Do not commit keys to `.env`, workflow files, or this repository.

### 3. Gmail OAuth2 and `JobPilot-Alerts`

Gmail is optional. For job-alert ingestion and outreach sending:

1. In [Google Cloud Console](https://console.cloud.google.com/), create/select a project and enable the **Gmail API**.
2. Configure the OAuth consent screen, add your account as a test user if the app is in testing, and create an OAuth client. Grant the scopes required by the enabled features: `https://www.googleapis.com/auth/gmail.modify` for reading/marking alerts and `https://www.googleapis.com/auth/gmail.send` for outreach.
3. Complete an offline OAuth authorization for the Gmail account and obtain a refresh token. Create `backend/token.json` with at least `client_id`, `client_secret`, `refresh_token`, and `token_uri` (normally `https://oauth2.googleapis.com/token`). The backend reads this local file when `GMAIL_TOKEN_JSON` is unset. Alternatively, set `GMAIL_TOKEN_JSON` to the JSON object itself in the deployment environment. Never commit the token file or its contents.
4. In Gmail, create a label named **JobPilot-Alerts**. Add a filter matching the job-alert senders you want to ingest and apply that label; do not mark matching messages as read. The default query is `label:JobPilot-Alerts is:unread` (`GMAIL_QUERY` can override it).
5. The same OAuth token can create/send outreach drafts. Gmail sending is disabled gracefully when credentials are not configured.

### 4. Render API

1. Push the repository to GitHub and create a Render Blueprint from the repository. Render reads the root [`render.yaml`](./render.yaml) and provisions the `jobpilot-api` Python web service on the free plan.
2. Provide the Blueprint's environment values: `DATABASE_URL`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `CRON_SECRET`, `FRONTEND_ORIGIN`, and (if using Gmail) `GMAIL_TOKEN_JSON`.
3. Use unique, long random values for admin password, JWT secret, and cron secret. Keep `ENCRYPTION_KEY` stable after deployment because encrypted values may depend on it.
4. Set `FRONTEND_ORIGIN` to the deployed Vercel origin, for example `https://your-app.vercel.app`. Multiple allowed origins can be comma-separated. Local development origins `http://localhost:5173` and `http://127.0.0.1:5173` are included automatically.
5. Confirm the deployment reports healthy at `https://<service>.onrender.com/health`. Free services can sleep when idle; the scheduled workflow retries requests to tolerate cold starts.

Render's free web-service disk is ephemeral. Generated PDFs currently live under `backend/generated_resumes/`, so they are not durable across redeploys; persistent document storage requires an external object-storage integration.

### 5. Vercel frontend

1. Import the GitHub repository into Vercel and set the project **Root Directory** to `frontend`.
2. Use `npm run build` as the build command and `dist` as the output directory. The checked-in [`frontend/vercel.json`](./frontend/vercel.json) rewrites SPA paths to `index.html`.
3. Set `VITE_API_BASE_URL` to the Render service origin, e.g. `https://jobpilot-api.onrender.com` (no `/api/v1` suffix).
4. After the first Vercel deployment, add its exact origin to Render's `FRONTEND_ORIGIN`, separated by commas if there are multiple deploy domains, then redeploy the API.

### 6. GitHub Actions scheduled automation

The workflow [daily_jobpilot.yml](./.github/workflows/daily_jobpilot.yml) runs discovery and analysis every six hours and also supports manual dispatch.

In **GitHub → Settings → Secrets and variables → Actions**, add:

| Secret | Value |
| --- | --- |
| `BACKEND_URL` | Render API origin, e.g. `https://jobpilot-api.onrender.com` |
| `CRON_SECRET` | The exact same secret configured on Render |

The workflow sends `X-Cron-Secret`, retries each request up to three times with a 15-second delay, and analyzes up to 25 pending jobs. Scheduled workflows run from the repository's default branch.

## Important deployment notes

- Keep all API secrets in local `backend/.env` or the hosting provider's secret environment settings. Never commit credentials, `token.json`, or database URLs.
- Public metrics are aggregate-only. Admin endpoints require a JWT; the discovery and analysis batch endpoints also accept the configured cron secret.
- Application submission is intentionally not automated: preparing documents does not submit an application.
- Free hosting tiers have cold starts, usage limits, and ephemeral local filesystems. Use an external PostgreSQL database and durable object storage if persistent resume files are required.

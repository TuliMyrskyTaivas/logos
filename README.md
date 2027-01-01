# Logos

A toolkit for fundamental analysis of Russian stock market companies. It imports IFRS financial statements from Excel spreadsheets, computes a suite of financial ratios (including the Beneish M-Score for earnings manipulation detection), and runs what-if scenario modeling with breakeven analysis to forecast company performance.

The repository also hosts independent services: **Mímir** (HTTP gateway to the financial data), **Gûldvegt** (precious metals quotes) and **Eign** (private investment portfolio management).

Architecture, database schemas and HTTP API specifications are documented in [ARCHITECTURE.md](ARCHITECTURE.md).

## Features

- **IFRS Import** — Parse income statement, balance sheet, and cash flow statement sheets from Excel files with bilingual (Russian/English) indicator matching.
- **Ratio Calculation** — Automatically compute 13+ financial ratios: ICR, leverage, current ratio, ROFA, FAT, DSRI, GMI, AQI, SGAI, DEPI, LVGI, TATA, SGI, and the Beneish M-Score.
- **Scenario Modeling** — Forecast future financials using linear trend extrapolation, then apply what-if scenarios (multiply, add, set, scale-to-revenue) with breakeven, safety margin, and critical-drop analysis.

## Project Structure

```
logos/
├── models.py, database.py, crud.py, ratios.py   # financial analytics core
├── import_ifrs_from_excel.py                    # CLI: import IFRS statements from Excel
├── performance_modeling.py                      # CLI: scenario forecasting and breakeven analysis
├── mimir_client.py                              # HTTP client for the Mímir service
├── alembic/                                     # database migrations
├── docker-compose.yml                           # PostgreSQL 18 + Mímir services
├── logos.erm.json                               # entity-relationship model (ERD)
├── mímir/                                       # FastAPI gateway to the database
├── gûldvegt/                                    # Go HTTP service for precious metals quotes
└── eign/                                        # private portfolio service (FastAPI + Next.js)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full repository layout.

## Getting Started

### Prerequisites

- Python 3.14+
- uv
- Docker and Docker Compose
- PostgreSQL client (optional, for direct DB access)
- Node.js 20.9+ (for the Eign frontend)

### Setup

1. **Clone the repository:**

   ```bash
   git clone https://github.com/TuliMyrskyTaivas/logos.git
   cd logos
   ```

2. **Create a `.env` file** with PostgreSQL credentials:

   ```env
   POSTGRES_DB=financial_db
   POSTGRES_USER=postgres
   POSTGRES_PASSWORD=postgres
   ```

3. **Start PostgreSQL and Mímir:**

   ```bash
   docker compose up -d
   ```

4. **Install Python dependencies:**

   ```bash
   uv sync --all-packages --all-groups
   ```

5. **Run database migrations:**

   ```bash
   uv run alembic upgrade head
   ```

### Usage

#### Import IFRS Data from Excel

```bash
uv run python import_ifrs_from_excel.py reports.xlsx \
  --company "ACME Corp" \
  --ticker ACME \
  --industry "Oil & Gas" \
  --verbose
```

The script parses all sheets in the Excel file, auto-detects income statement, balance sheet, and cash flow statement sheets by keyword matching (supports both Russian and English), extracts key indicators, computes ratios, and uploads the results to the Mímir service. Point it at the service with `--mimir-url` (or the `MIMIR_URL` environment variable).

#### Run Scenario Modeling

```bash
# Basic forecast for the next year after the last historical data point
uv run python performance_modeling.py "ACME Corp"

# Forecast a specific year
uv run python performance_modeling.py --year 2027 "ACME Corp"

# Verbose output with debug logging
uv run python performance_modeling.py --verbose "ACME Corp"

# Dry run (does not save results)
uv run python performance_modeling.py --dry-run "ACME Corp"
```

The modeler loads historical data, extrapolates each metric linearly, applies all active scenarios, and outputs a comparison table including revenue, profit, margins, cash flow, breakeven revenue, safety margin, critical revenue drop, and required price increase for each scenario. Results are saved through the Mímir service (`--mimir-url` / `MIMIR_URL`), unless `--dry-run` is passed.

## Services

### Gûldvegt

The Go service in `gûldvegt/` serves precious metals bullion and investment coin quotes over HTTP on port `9080`. It requires `BEARER_KEY` and `METRICS_URL` to be set; see `gûldvegt/AGENTS.md` for details and [ARCHITECTURE.md](ARCHITECTURE.md#gûldvegt) for the API.

```bash
cd gûldvegt
go run ./cmd/api
```

### Mímir

Mímir is the FastAPI gateway to the Logos database, used by the CLI tools and other services. It listens on `0.0.0.0:8443` by default (`MIMIR_HOST`/`MIMIR_PORT`) and serves HTTPS with mTLS when `MIMIR_SERVER_CERT_FILE`, `MIMIR_SERVER_KEY_FILE` and `MIMIR_CLIENT_CA_FILE` are set. See `mímir/AGENTS.md` for the full list of `MIMIR_*` environment variables and [ARCHITECTURE.md](ARCHITECTURE.md#mímir) for the endpoints.

```bash
# run once from the repository root
uv sync --all-packages --all-groups

cd mímir
uv run python -m app.main
```

### Eign

Eign manages a private investment portfolio: current valuation, asset allocation, performance and risk metrics, trade history, trade and income planning, income plan/fact and portfolio goals. Requirements are in [`eign/spec.md`](eign/spec.md), the design is in [`eign/architecture.md`](eign/architecture.md), architectural details are in [ARCHITECTURE.md](ARCHITECTURE.md#eign).

#### Run locally

Prerequisites: PostgreSQL 18 on `localhost:5432` (see [Getting Started](#getting-started)), Python 3.14+ with uv, and Node.js 20.9+ for the frontend. Commands are PowerShell; on bash/macOS replace `$env:NAME = "value"` with `export NAME=value`.

##### Backend

```powershell
# From the repository root, install the workspace environment once:
uv sync --all-packages --all-groups

cd eign

# One-off: migrations run as the database superuser because they create the
# `eign` schema and the eign_frontend/eign_backend roles. Credentials come from
# the repository `.env` (POSTGRES_*, EIGN_FRONTEND_PASSWORD,
# EIGN_BACKEND_PASSWORD); variables already present in the environment win, so
# export them only to override the file.
uv run alembic upgrade head

# The API itself connects with the technical roles created above; their
# passwords are the EIGN_FRONTEND_PASSWORD / EIGN_BACKEND_PASSWORD values.
$env:EIGN_DB_USER = "eign_frontend"
$env:EIGN_DB_PASSWORD = "<EIGN_FRONTEND_PASSWORD>"
$env:EIGN_DB_BACKEND_USER = "eign_backend"
$env:EIGN_DB_BACKEND_PASSWORD = "<EIGN_BACKEND_PASSWORD>"
uv run python -m app.main
```

`alembic/env.py` loads the repository `.env` with `override=False`: real
environment variables win over the file, and a partly exported `POSTGRES_*`
set no longer gets mixed with the defaults (an unset `POSTGRES_USER` used to
fall back to `postgres`, which fails authentication against a database owned by
another user).

The migration creates `eign_frontend`/`eign_backend` only when they are absent;
if the roles already exist their current passwords are kept. In that case use
those passwords in `EIGN_DB_PASSWORD`/`EIGN_DB_BACKEND_PASSWORD`, or rotate them
with `ALTER ROLE`.

The API listens on `0.0.0.0:8080` (`EIGN_HOST`/`EIGN_PORT`); the liveness probe
is `GET /health`. TLS and client certificate verification are expected to be
terminated by nginx in front of it; the container and nginx setup is described
in `eign/architecture.md` (§12).

##### Logs

Both loggers write to **stderr**: uvicorn (`INFO: 127.0.0.1:... "GET /path"
200 OK`, tracebacks of unhandled errors) and `eign.access` (the identity
headers of every request). A background process that discards its output
therefore shows nothing, so keep the log:

```powershell
# one terminal, log on screen and in the file
uv run python -m app.main *>&1 | Tee-Object -FilePath eign-backend.log

# or fully detached, then follow the file
Start-Process -FilePath "uv" -ArgumentList "run","python","-m","app.main" `
  -RedirectStandardOutput eign-backend.log -RedirectStandardError eign-backend.err
Get-Content eign-backend.log, eign-backend.err -Wait -Tail 50
```

`EIGN_LOG_LEVEL` sets the verbosity of both (default `INFO`, use `debug` for
more detail). To call the API without nginx, pass the identity headers
yourself:

```powershell
$h = @{ "X-Client-CN" = "admin"; "X-SSL-Client-Verify" = "SUCCESS" }
Invoke-RestMethod http://localhost:8080/auth/me -Headers $h      # 200, 401 or 403
Invoke-RestMethod http://localhost:8080/portfolio/summary -Headers $h
```

`401` means the headers are missing or `X-SSL-Client-Verify` is not `SUCCESS`;
`403` means the login is not registered (the users table is non-empty and the
login was never created) or the user is deactivated.

Other settings: `EIGN_DB_HOST`/`EIGN_DB_PORT`/`EIGN_DB_NAME`, `EIGN_TZ`,
`EIGN_GULDVEGT_URL`, `EIGN_GULDVEGT_SECRET`, `EIGN_MOEX_URL`, `EIGN_CBR_URL`,
`EIGN_MARKETDATA_TIMEOUT`, `EIGN_RISK_FREE_RATE` (the default Sharpe/Sortino
rate; each user can override it on the Settings page).

##### Frontend

Run the backend first: the pages are rendered on the server and call the API
directly. In a second terminal:

```powershell
cd eign/web
npm install
npm run api:types
$env:EIGN_API_URL = "http://localhost:8080"   # default
$env:EIGN_DEV_LOGIN = "admin"                 # stand-in for the certificate CN
npm run dev                                  # http://localhost:3000
```

`EIGN_DEV_LOGIN` is only for local work: it replaces the missing mTLS headers,
so the page shows a `dev identity` badge. The login must be one the API knows
about — the very first request creates it as the administrator. Omit the
variable to see the "Client certificate required" screen instead.

Next dev prints the reason of every 500 (stack trace, failing file, line) in the
terminal that runs `npm run dev`, so keep that output as well:

```powershell
npm run dev *>&1 | Tee-Object -FilePath eign-web.log
```

If the backend log shows no `/auth/me` request at all, the frontend never
reached the API: check `EIGN_API_URL` and that the backend is still listening
(`Invoke-RestMethod http://localhost:8080/health`).

`npm run typecheck` and `npm run build` are the production checks. See
[`eign/web/README.md`](eign/web/README.md) for the full script list and the
`web/` layout.

#### Importing VTB and Alfa-Bank broker reports

Two scripts import trades and income from broker Excel reports through the Eign
API:

| Script | Broker | Notes |
|---|---|---|
| `eign/import_vtb_broker_report.py` | VTB | Imports securities and `GLDRUB_TOM` gold trades; dividends, coupons and ZPIF payouts |
| `eign/import_alpha_broker_report.py` | Alfa-Bank | Positions are created under custodian `Альфа-Банк` and matched only within it, so the same ISIN held at another broker stays a separate position; promotional cash payments are skipped |

Both are idempotent, restore opening balances, accept consecutive yearly reports
and skip duplicates. They share the same options: `--input` is required;
`--api-url`, `--dry-run` and the authentication options below are optional
(`--help` prints the full usage).

**Production (HTTPS through nginx).** Authenticate with a client certificate.
Pass a PEM certificate and private key together, or a PKCS#12/PFX container
holding both. The PFX password is read from `EIGN_PFX_PASSWORD`; when the
variable is not set, the script prompts for it interactively:

```powershell
cd eign
uv run python import_vtb_broker_report.py `
  --input ..\2025.xlsx --api-url https://host/eign/api `
  --cert client.crt --key client.key

$env:EIGN_PFX_PASSWORD = "..."
uv run python import_alpha_broker_report.py `
  --input ..\alpha-2025.xlsx --api-url https://host/eign/api --pfx client.pfx
```

`--key` and `--cert` must be specified together and cannot be combined with
`--pfx`. PFX authentication needs the optional `pfx` extra of Eign
(`uv sync --package eign --extra pfx`) unless the dev environment is installed.

**Local development.** Without certificate options the scripts use `--dev-login`
(default identity: `EIGN_DEV_LOGIN`, then `EIGN_CLIENT_CN`, then `admin`) and
send `X-Client-CN`/`X-SSL-Client-Verify` as before; it cannot be combined with
certificate authentication. The default `--api-url` is `http://127.0.0.1:8080`:

```powershell
uv run python import_vtb_broker_report.py --input ..\2025.xlsx --dry-run
uv run python import_alpha_broker_report.py --input ..\alpha-2025.xlsx --dry-run
```

#### Tests

```bash
cd eign
uv run pytest
```

Each run recreates a dedicated `<POSTGRES_DB>_eign_test` database, applies the
Eign migrations to it, and rolls every test back through a savepoint.

## License

See [LICENSE](LICENSE).

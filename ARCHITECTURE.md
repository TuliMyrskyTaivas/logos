# Architecture

Architectural specification of Logos and its services: database schemas,
HTTP APIs, authentication, market data and background processing.

For installation and local run instructions see [README.md](README.md).

## Project Structure

```
logos/
├── models.py                  # SQLAlchemy ORM models (schema `logos`)
├── database.py                # Database connection and session factory
├── crud.py                    # CRUD helpers for importing financial data
├── ratios.py                  # Financial ratio calculations (incl. Beneish M-Score)
├── import_ifrs_from_excel.py  # CLI: import IFRS statements from Excel
├── performance_modeling.py    # CLI: scenario forecasting and breakeven analysis
├── mimir_client.py            # HTTP client for the Mímir service
├── alembic/                   # Database migrations (Alembic)
├── alembic.ini                # Alembic configuration
├── docker-compose.yml         # PostgreSQL 18 + Mímir services
├── pyproject.toml             # uv workspace and Python dependencies
├── uv.lock                    # locked Python dependencies
├── logos.erm.json             # Entity-relationship model (ERD)
├── README.md
├── mímir/                     # Python (FastAPI) gateway to the database
│   ├── api/openapi.yaml       # OpenAPI 3.2 spec (source of truth)
│   ├── app/                   # FastAPI application (routers, schemas)
│   ├── certs/                 # mTLS certificates (never commit)
│   ├── Dockerfile             # multi-stage Docker build
│   └── pyproject.toml
├── gûldvegt/                  # Go HTTP service for precious metals quotes
│   ├── api/openapi.yaml       # OpenAPI 3.2 specification
│   ├── cmd/api/main.go        # echo server entry point
│   ├── internal/api/          # service implementation
│   └── internal/generated/    # oapi-codegen generated code
└── eign/                      # Python (FastAPI) private portfolio service
    ├── spec.md                # requirements draft
    ├── architecture.md        # architecture document
    ├── app/                   # FastAPI app: routers, valuation, performance, jobs
    │   ├── routers/           # API endpoints
    │   ├── jobs/              # APScheduler: price refresh, valuation snapshot
    │   └── marketdata/        # MOEX ISS, CBR and gûldvegt providers
    ├── api/openapi.yaml       # OpenAPI 3.2, exported from FastAPI
    ├── scripts/               # export_openapi.py (spec generation)
    ├── web/                   # Next.js App Router frontend
    ├── alembic/               # own migration chain (schema `eign`)
    ├── tests/                 # pytest suite
    ├── alembic.ini
    └── pyproject.toml
```

## Database Schema

The shared database contains two application schemas: `logos` for the
financial analytics models and `eign` for the private portfolio service.

### `logos` schema

All tables live in the `logos` schema and are defined in root `models.py`:

| Table | Purpose |
|---|---|
| `industries` | Hierarchical industry classification (self-referencing via `parent_id`) |
| `companies` | Companies with ticker, name, INN, linked to an industry |
| `fiscal_periods` | Reporting periods (annual, Q1, H1, etc.) |
| `metrics` | Financial metric catalog (code, name, category — P&L / BS / CF) |
| `raw_financials` | Actual financial values: company × period × metric |
| `ratios` | Ratio definitions (code, name, formula) |
| `ratio_financials` | Calculated ratio values: company × period × ratio |
| `scenarios` | What-if scenarios for forecasting |
| `scenario_variables` | Individual adjustments (operator + value) within a scenario |
| `forecasts` | Forecasted metric values: company × scenario × year × metric |

### `eign` schema

All Eign tables live in the `eign` schema and are defined in
`eign/app/models.py` (separate Alembic chain, version table
`alembic_version_eign`):

| Table | Purpose |
|---|---|
| `users` | Portfolio owners: login (mTLS CN), role, activity, base currency, risk-free rate, income tax rate, last login |
| `asset_classes` | Asset class dictionary (`EQUITY`, `BOND`, `REIT`, `CASH`, `METAL`) |
| `assets` | Portfolio positions: owner, class, ticker/ISIN, metal form/weight, currency, quantity, average/current price, custodian |
| `trades` | Buy/sell transactions and technical records. Technical fields: `trade_role` (`TRADE`, `OPENING_BALANCE`, `REDEMPTION`, `TRANSFER`, `CONVERSION`, `SPLIT_CREDIT`, `TAX_REBALANCE`), `affects_quantity`, `affects_cash_flow`, `corporate_action_id` |
| `corporate_actions` | Splits/consolidations/conversions: `asset_id`, `action_type`, `effective_date`, `ratio_from`, `ratio_to`, `note`; split credits are not counted as cash flows |
| `goals` | One portfolio goal per user: target value, currency (fiat or metal), target annual return |
| `goal_allocations` | Target weights of asset classes inside a goal |
| `valuations` | Monthly portfolio valuation snapshots: owner, date (last MOEX trading day), total value in base currency, `created_by` (`backend`/`backfill`) |
| `valuation_items` | Per-asset-class value inside a valuation snapshot |
| `trade_plan` | Planned buys/sells by month for an asset class or position; execution is derived from the month's trades |
| `income_plan` | Planned income per unit of a position for a month, with its own tax rate and derived gross/net values |
| `income_plan_fact` | Manual plan/fact income rows per position, month and income type; actual amounts are net of tax |
| `prices` | Market price and currency-rate cache: instrument (ticker/ISIN/metal/currency), type, source (`moex`/`cbr`/`guldvegt`/`manual`), date, price, currency |

Eign uses two technical database roles: `eign_frontend` for API requests
(positions, trades, plans, income, goals, manual quotes; read-only valuations)
and `eign_backend` for background jobs and backfill (`prices`, `valuations`,
`valuation_items`; no writes to positions/trades).

See `logos.erm.json` for the full entity-relationship diagram (compatible with
ERD tools like [ermaster](https://github.com/nickgak/ER-Master)).

## Gûldvegt

The `gûldvegt/` folder contains a small Go service exposing precious metals
bullion and investment coin quotes over HTTP:

- **Echo v5 server** in `cmd/api/main.go` serves the endpoints from
  `api/openapi.yaml` (OpenAPI 3.2): `GET /quotes/bullions` and
  `GET /quotes/coins`.
- **Generated code** in `internal/generated/openapi/` is produced with
  [oapi-codegen](https://github.com/oapi-codegen/oapi-codegen) from the spec
  (`codegen.yaml` for models, `codegen-server.yaml` for the echo server).
- **Service implementation** in `internal/api/` aggregates quotes from
  upstream providers (Sberbank, VTB, Zolotoy Zapas, Zoloto MD).

The service requires `BEARER_KEY` (HMAC signing key) and `METRICS_URL`
(Prometheus metrics address/path) to be set; see `gûldvegt/AGENTS.md`.

### Public API

The service listens on port `9080` (`http://localhost:9080` locally and in the
Docker Compose setup). The contract-first OpenAPI 3.2 description lives in
`gûldvegt/api/openapi.yaml`.

#### Authentication

All quote endpoints require a bearer token:

```http
Authorization: Bearer <token>
```

The token is a JWT signed with HMAC-SHA256 using the shared `BEARER_KEY`
(`GULDVEGT_BEARER_KEY` in `.env`). Required claims:

| Claim | Type   | Description                                        |
| ----- | ------ | -------------------------------------------------- |
| `name`| string | Client name (logged for audit)                     |
| `role`| string | Must be `reader`                                   |
| `exp` | number | Expiration timestamp; tokens without it are denied |

Missing or invalid tokens return `401 Unauthorized`; a valid token with a
non-`reader` role returns `403 Forbidden`. The `GET /health` endpoint is
public and does not require a token.

#### Endpoints

| Method | Path                | Auth   | Description                              |
| ------ | ------------------- | ------ | ---------------------------------------- |
| GET    | `/health`           | none   | Liveness probe: `{"status":"ok"}`        |
| GET    | `/quotes/bullions`  | Bearer | Gold/silver bullion quotes               |
| GET    | `/quotes/coins`     | Bearer | Investment gold coin quotes              |

#### `GET /quotes/bullions`

Returns a JSON array of bullion quotes. Providers are queried concurrently; a
failed provider does not fail the request while at least one other provider
returns quotes. The result is sorted by `vendor` and then by `weight` (grams).

Example response:

```json
[
  {
    "date": "2026-08-22",
    "vendor": "Sberbank",
    "metal": "gold",
    "weight": 100,
    "buyPrice": 650000,
    "sellPrice": 660000,
    "spread": 1.52,
    "currency": "RUB"
  }
]
```

| Field       | Type   | Description                                              |
| ----------- | ------ | -------------------------------------------------------- |
| `date`      | string | Quote date in `YYYY-MM-DD` format                        |
| `vendor`    | string | Bullion vendor name                                      |
| `metal`     | string | Metal: `gold` or `silver`                                |
| `weight`    | number | Bullion weight in grams                                  |
| `buyPrice`  | number | Buy price                                                |
| `sellPrice` | number | Sell price                                               |
| `spread`    | number | Spread between sell and buy prices in percent            |
| `currency`  | string | Price currency: `RUB` or `USD`                           |

The spread is computed as `(sellPrice - buyPrice) / sellPrice * 100`.

#### `GET /quotes/coins`

Returns a JSON array of investment coin quotes from all active dealers. The
result is sorted by `dealer`, `name` and then `weight` (grams).

Example response:

```json
[
  {
    "name": "Георгий Победоносец",
    "date": "2026-08-22",
    "dealer": "Sberbank",
    "weight": 7.78,
    "buyPrice": 50000,
    "sellPrice": 52000,
    "spread": 3.85,
    "currency": "RUB"
  }
]
```

| Field       | Type   | Description                                              |
| ----------- | ------ | -------------------------------------------------------- |
| `name`      | string | Coin name                                                |
| `date`      | string | Quote date in `YYYY-MM-DD` format                        |
| `dealer`    | string | Coin dealer name                                         |
| `weight`    | number | Pure metal weight of one coin in grams                   |
| `buyPrice`  | number | Buy price                                                |
| `sellPrice` | number | Sell price                                               |
| `spread`    | number | Spread between sell and buy prices in percent            |
| `currency`  | string | Price currency: `RUB` or `USD`                           |

#### Errors

| Status | Meaning                                                                 |
| ------ | ----------------------------------------------------------------------- |
| `401`  | Missing or invalid bearer token                                         |
| `403`  | Token role is not `reader`                                              |
| `503`  | None of the upstream providers returned any quote                       |

On `503` the body has the shape `{"error": "<reason>"}`. If only some
providers fail, the response is still `200 OK` and contains quotes from the
providers that succeeded.

## Mímir

Mímir is a Python (FastAPI) gateway to the Logos PostgreSQL database. It
exposes financial analytics (IFRS statements, ratios, Beneish M-Score) and
modeling results over an HTTP REST API. The API is specified contract-first in
`mímir/api/openapi.yaml` (OpenAPI 3.2), and authentication is performed with
mutual TLS (mTLS) using client X.509 certificates.

Endpoints:

| Method | Path                        | Description                               |
| ------ | --------------------------- | ----------------------------------------- |
| POST   | `/financials`               | Upload IFRS financial data (upsert)       |
| GET    | `/companies`                | List companies (`?name=`, `?industryId=`) |
| POST   | `/companies`                | Create a company                          |
| PATCH  | `/companies/{id}`           | Update a company                          |
| DELETE | `/companies/{id}`           | Delete a company and its financial data   |
| GET    | `/companies/{id}/financials`| Get historical metrics and ratios         |
| PUT    | `/companies/{id}/forecasts` | Save forecast results (upsert)            |
| GET    | `/industries`               | List industries                           |
| POST   | `/industries`               | Create an industry                        |
| PATCH  | `/industries/{id}`          | Update an industry                        |
| DELETE | `/industries/{id}`          | Delete an industry                        |
| GET    | `/scenarios`                | List scenarios (`?isActive=`)             |
| GET    | `/scenarios/{id}/variables` | List scenario variables                   |

The CLI tools `import_ifrs_from_excel.py` and `performance_modeling.py` talk to
Mímir over HTTP through the shared `mimir_client.py` instead of writing to the
database directly.

The service listens on `0.0.0.0:8443` by default (`MIMIR_HOST`/`MIMIR_PORT`).
When `MIMIR_SERVER_CERT_FILE`, `MIMIR_SERVER_KEY_FILE` and
`MIMIR_CLIENT_CA_FILE` are set, it serves HTTPS with mutual TLS. See
`mímir/AGENTS.md` for the full list of `MIMIR_*` environment variables.

## Eign

Eign (Old Norse *eign* — "property, holding, asset") manages a private
investment portfolio: current valuation, asset allocation, performance and risk
metrics, trade history, trade and income planning (income is planned per unit
with a tax rate), income plan/fact and portfolio goals. Requirements are in
[`eign/spec.md`](eign/spec.md), the design is in
[`eign/architecture.md`](eign/architecture.md).

### How it is built

- **FastAPI** service (Python 3.14+): SQLAlchemy 2.0, pydantic v2, Alembic,
  APScheduler.
- **Own schema `eign`** in the shared Logos database with a **separate
  migration chain** (version table `alembic_version_eign`), so it never
  interferes with the `logos` schema migrations.
- **Two database roles with separated privileges**:
  - `eign_frontend` — API requests: positions, trades, plans, income, goals,
    manual quotes; read-only access to valuation snapshots;
  - `eign_backend` — background jobs: market prices and valuation snapshots;
    no write access to positions or trades.
- **Authentication via mTLS**: nginx verifies the client certificate and
  forwards `X-SSL-Client-Verify` / `X-Client-CN`; the first user automatically
  becomes an administrator who creates the others.

### Market data

Prices are cached in the `prices` table and refreshed by a background job:

| Source | Used for |
|---|---|
| MOEX ISS | shares, bonds (price is converted from percent of face value), funds by ticker or ISIN, paper metal by ticker (e.g. `GLDRUB_TOM`) |
| CBR RF | currency rates (stored as `currency` rows in `prices`) |
| gûldvegt | precious metals bullion and gold coins: maximum `buyPrice` for the bullion/coin weight (bullion is stored per gram, coins per coin) |
| manual | entered via API; takes precedence over a fetched quote of the same day |

A position is valued by the newest quote of its instrument; if none exists the
manually maintained `currentPrice` is used, otherwise the position is reported
as unpriced instead of silently valued at zero. Metal positions record the
metal (`metalCode`) and how it is held (`metalForm`: `BULLION`, `COIN` or
`PAPER`); coins also record the weight of one coin in grams (`coinWeight`)
because coin quotes vary by weight. Bullion positions are valued by the open
bar weights from trades: each trade `quantity` is the weight of a concrete bar,
and the cached quote is `maximum buyPrice / weight` for that bar weight. Coin
positions use the maximum `buyPrice` among quotes of the coin weight.

Gûldvegt requires a Bearer JWT (`Authorization: Bearer <token>`); Eign signs a
short-lived reader token with the shared secret `EIGN_GULDVEGT_SECRET` (same
value as gûldvegt's `GULDVEGT_BEARER_KEY`).

### Main endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/auth/me` | current user and portfolio settings (created as admin on the very first request) |
| PATCH | `/auth/me` | own settings: base currency, risk-free rate and income tax rate (null resets the rate to 13 %) |
| GET/POST | `/users`, PATCH/DELETE `/users/{id}` | user management (admin only) |
| GET | `/asset-classes` | asset class dictionary |
| GET/POST | `/assets`, GET/PATCH/DELETE `/assets/{id}` | positions; the list supports filters, sorting and optional pagination |
| GET/POST | `/trades`, PATCH/DELETE `/trades/{id}` | trades; the position is recalculated (weighted average cost); the list supports filters, sorting and optional pagination |
| GET/POST | `/trade-plan`, PATCH/DELETE `/trade-plan/{id}` | planned trades with cumulative execution against the month's trades |
| GET/POST | `/income-plan`, PATCH/DELETE `/income-plan/{planId}` | planned income per position and month: per-unit amount, tax rate, derived gross/net and progress from actual income |
| GET/POST | `/income`, PATCH/DELETE `/income/{id}` | income plan/fact per position and month; `plannedAmountNet` is shown after the user's income tax; the list supports filters, search, sorting and optional pagination |
| GET | `/income/summary` | plan/fact per month of a year in the base currency; planned totals are net of income tax and include active income plans |
| GET | `/income/years` | years with income rows or active income plans, newest first |
| POST | `/prices` | manual quote for an instrument |
| GET | `/portfolio/summary` | current value, allocation by class, unpriced positions, income and planned income YTD (planned after tax) |
| GET | `/portfolio/performance` | TWR, XIRR, annualised volatility, max drawdown, Sharpe/Sortino |
| GET/PUT | `/goals` | target value (fiat or metal), target allocation, target return |
| GET | `/goals/progress` | progress against value, allocation and return targets |
| GET | `/valuations` | stored monthly valuation snapshots |
| GET | `/valuations/latest` | latest snapshot |
| GET | `/health` | liveness probe |

List endpoints `/assets`, `/trades` and `/income` support server-side filtering,
sorting and optional pagination: with `limit` (1..1000) they return
`{items, total, limit, offset}`, without `limit` they keep returning a plain
array.

### Database Schema

All Eign tables live in the `eign` schema (see the detailed
[`eign` schema description](#eign-schema) above): `users` (with
`base_currency`, `risk_free_rate`, `income_tax_rate`), `asset_classes`,
`assets`, `trades` (including technical fields `trade_role`,
`affects_quantity`, `affects_cash_flow`, `corporate_action_id`),
`corporate_actions` (splits/consolidations), `trade_plan`, `income_plan`,
`income_plan_fact`, `goals`, `goal_allocations`, `valuations` (one snapshot per
month on the last MOEX trading day), `valuation_items`, `prices`.

### Background jobs

APScheduler runs inside the API process (`EIGN_SCHEDULER_ENABLED=false`
disables it):

- `EIGN_PRICES_CRON` (default `30 18 * * 1-5`) — refresh quotes for every
  instrument used by positions and CBR rates for the currencies in use;
- `EIGN_VALUATION_CRON` (default `0 3 1 * *`) — store a valuation snapshot per
  active user; repeated runs for the same date update the snapshot instead of
  duplicating it.

### Frontend

The Next.js (App Router) application in [`eign/web`](eign/web) renders the
portfolio screens: `/portfolio/summary` (valuation, allocation, performance and
risk metrics; zero-quantity positions are hidden), `/assets` (positions with
create/edit/delete; zero-quantity positions are hidden by default and can be
shown with the “Show zero-size positions” checkbox while their history stays
in the database), `/trades` (trade history, registration and corrections
with position recalculation), `/plan` (monthly financial plan: trade plans and
income plans with per-unit amount, tax rate and progress from actual income),
`/income` (income plan/fact per year with execution to date, a comparison
chart of actual income by selected years, and planned amounts net of income
tax including active income plans) and `/goals`
(target value in a currency or grams of metal, target return and target
allocation). Positions, trades and income tables use server-side pagination
(10/25/50/100 rows, default 50; the selected page size is stored per page in
`localStorage`), with filters and sorting kept in the URL. Administrators
additionally get `/users` to create accounts and manage roles, and everyone gets
`/settings` for the base currency, risk-free rate and income tax rate of their
own portfolio. The root `/` redirects to the summary.

- Server components call the API at `EIGN_API_URL` and forward the identity
  headers set by nginx (`X-Client-CN` / `X-SSL-Client-Verify`). Mutations and
  other browser calls go through the same-origin `/api/*` proxy, which nginx
  serves directly in production and `next dev` serves through a route handler.
  Outside nginx the login falls back to `EIGN_DEV_LOGIN` and the header shows a
  `dev identity` badge; with neither the app renders "Client certificate
  required" instead of portfolio data.
- Types are generated from the committed OpenAPI document
  (`eign/api/openapi.yaml`, produced by `eign/scripts/export_openapi.py`) into
  `eign/web/lib/api-types.ts`; regenerate them with `npm run api:types`.

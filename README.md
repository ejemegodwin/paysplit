# PaySplit API

FastAPI backend for salary split rules, wallet accounting, and identity verification. Amounts are stored as integer kobo. Generated API reference: `/docs`; OpenAPI JSON: `/openapi.json`.

## Run locally

Requires Python 3.11+.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:JWT_SECRET_KEY = "replace-with-a-long-random-secret"
alembic upgrade head
uvicorn app.main:app --reload
```

SQLite is used by default. Set `DATABASE_URL` for PostgreSQL. Copy `.env.example` to `.env` for local configuration. Do not commit `.env` or provider credentials.

## Implemented flows

- Register, login, and inspect the authenticated profile (`/api/v1/auth`). Passwords are hashed and protected routes require a bearer token.
- Start Dojah KYC and receive signed Dojah webhook results (`/api/v1/kyc`, `/api/v1/webhooks/dojah/kyc`). Configure Dojah sandbox credentials and webhook secret to enable it.
- Provision and retrieve a HePaid test collection account (`POST/GET /api/v1/payments/collection-account`). It uses synthetic test customer details and requires a provider-approved synthetic BVN or NIN in `HEPAID_TEST_IDENTITY_TYPE` and `HEPAID_TEST_IDENTITY_NUMBER`; do not enter real identity data. Configure a HePaid webhook at `/api/v1/webhooks/hepaid` if console access is available.
- Manage owned beneficiaries and fixed/percentage rules (`/api/v1/beneficiaries`, `/api/v1/rules`). Fixed values use kobo; percentages use basis points (10000 = 100%). Savings allocations move into a separately tracked savings balance.
- Execute an idempotent pay cycle via `/api/v1/cycles/execute`, inspect wallet at `/api/v1/wallets/me`, view ledger rows at `/api/v1/transactions`, and retrieve an owned cycle receipt at `/api/v1/cycles/{cycle_id}/receipt`.

`/api/v1/cycles/execute` remains a development/manual accounting trigger; it does **not** prove a payment was received and never submits provider payouts. Only verified HePaid `virtual_account.credited` callbacks enter the provider-backed cycle flow. Do not use this deployment to move real money.

## Required integrations and remaining assessment work

The HePaid test secret is configured and was confirmed as a Test-mode secret key. The separate HePaid webhook signing secret is still required to accept incoming events. Transactional email, a durable job worker, password reset/session revocation, and live deployment still need configuration and implementation.

Set the following environment values for Dojah KYC and HePaid sandbox payments:

```text
DOJAH_APP_ID=
DOJAH_PUBLIC_KEY=
DOJAH_PRIVATE_KEY=
DOJAH_WIDGET_ID=
DOJAH_FLOW_URL=
DOJAH_WEBHOOK_SECRET=
HEPAID_SECRET_KEY=
HEPAID_BASE_URL=https://hepaid-be-dev-14573850302.europe-west1.run.app/v1
HEPAID_WEBHOOK_SECRET=
```

`DOJAH_FLOW_URL` should be the published EasyOnboard flow link copied from Dojah's dashboard integration page. `/api/v1/kyc/start` adds its generated `reference_id` to that link for webhook correlation.

HePaid's test secret key is created under **Products → API keys** in the HePaid test console. The webhook signing secret is a separate value generated when adding an endpoint under **Products → Webhooks**.

If the HePaid console is unavailable, the API key can still be used for provider-authoritative polling. Run `python -m app.workers.hepaid_reconciler` as a separate worker process; it polls virtual-account credits and transfer statuses every 60 seconds and deduplicates provider records. This worker is required for the polling fallback to run.

`JWT_SECRET_KEY` must be a unique random secret in every non-local environment. Configure secrets in the host's secret manager, never in source control.

## Curl smoke flow

```sh
curl -X POST http://localhost:8000/api/v1/auth/register -H 'Content-Type: application/json' -d '{"email":"you@example.com","password":"change-this-password"}'
curl -X POST http://localhost:8000/api/v1/auth/login -H 'Content-Type: application/json' -d '{"email":"you@example.com","password":"change-this-password"}'
curl http://localhost:8000/api/v1/wallets/me -H 'Authorization: Bearer TOKEN'
```

## Design notes

The ledger records amounts in integer kobo; percentage splits round down to the nearest kobo so rounding cannot create value. Any unallocated remainder stays in the wallet. A unique `(user_id, cycle_key)` constraint prevents a cycle from being credited twice. Outbound transfers remain pending until a real provider adapter and callback flow are implemented. A production payment flow should also use a dedicated collection account, provider idempotency keys, durable job processing, and reconciliation.

## Deployment / demo

Deployment and a 3–5 minute end-to-end payment demo are not included because this checkout has no configured host or usable sandbox credentials. Once configured, run database migrations before serving `uvicorn app.main:app --host 0.0.0.0 --port $PORT`, then demo registration, KYC sandbox verification, beneficiary/rule setup, a confirmed sandbox pay-in, ledger/balance reconciliation, and provider transfer callback. The current code supports only the API portions explicitly listed as implemented above.

## Tool choices

- Python and FastAPI: typed HTTP API and generated OpenAPI documentation.
- SQLAlchemy and Alembic: relational persistence and versioned schema changes.
- SQLite for local development; PostgreSQL through `DATABASE_URL` for deployment.
- Dojah integration points for Nigerian NIN/BVN identity checks. The integration remains disabled until real sandbox credentials are configured.
- HePaid was named in the brief as a payment option, but no working test key was supplied; payment calls are intentionally not represented as completed.

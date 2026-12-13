# PaySplit API

FastAPI backend for salary split rules, wallet accounting, and identity verification. Amounts are stored as integer kobo. Liveness is available at `/health`; readiness at `/ready` checks database connectivity and returns `503` if unavailable. Generated API reference: `/docs`; OpenAPI JSON: `/openapi.json`. The checked-in OpenAPI export is `openapi.json`; a runnable Postman collection is in `postman/PaySplit.postman_collection.json`.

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
Set `CORS_ORIGINS` to a comma-separated allowlist of deployed web origins. Docker Compose overrides `APP_ENV=production` and requires a strong `JWT_SECRET_KEY`; local simulations remain disabled by the container configuration.

## Run API with PostgreSQL and workers

Docker Compose runs the API with PostgreSQL and applies migrations before serving traffic. Copy `.env.example` to `.env`, set a random `JWT_SECRET_KEY` and an alphanumeric `POSTGRES_PASSWORD`, and fill the provider/SMTP secrets you intend to use:

```sh
docker compose up --build -d
docker compose ps
```

The API is available at `http://localhost:8000`; `/health` checks process liveness and `/ready` checks database readiness. To also run the HePaid polling reconciler and transactional email outbox worker, configure their credentials and start the `workers` profile:

```sh
docker compose --profile workers up --build -d
```

Create an admin after startup with `docker compose exec api python -m app.cli create-admin`. Use `docker compose down` to stop services; the PostgreSQL volume is retained. Use a host secret manager and managed persistent database for a cloud deployment.

## Implemented flows

- Register with name/email/password, log in, verify or change email, request a password reset, and update country, E.164 phone number and expected monthly salary day (`/api/v1/auth`). `GET /api/v1/auth/salary-schedule` computes the next expected salary/split dates as estimates; expected dates never trigger transfers. One-time action tokens are stored hashed; verification/reset emails use SMTP. Profile and financial-configuration writes require a verified email.
- Customer and admin sign-in failures are throttled after five attempts per email/client address in a 15-minute window. The limiter stores an HMAC digest rather than the email or IP address.
- Start Dojah KYC and receive signed Dojah webhook results (`/api/v1/kyc`, `/api/v1/webhooks/dojah/kyc`). Configure Dojah sandbox credentials and webhook secret to enable it.
- Provision and retrieve a HePaid test collection account (`POST/GET /api/v1/payments/collection-account`). It uses synthetic test customer details and requires a provider-approved synthetic BVN or NIN in `HEPAID_TEST_IDENTITY_TYPE` and `HEPAID_TEST_IDENTITY_NUMBER`; do not enter real identity data. Configure a HePaid webhook at `/api/v1/webhooks/hepaid` if console access is available.
- Manage purpose Wallets at `/api/v1/wallets/savings` (create/list), `/api/v1/wallets/savings/{id}` (view/update/archive), plus categorized beneficiaries and fixed/percentage rules (`/api/v1/beneficiaries`, `/api/v1/rules`). `/api/v1/beneficiaries/lookup` uses the HePaid sandbox bank-resolution operation to return an account name before the client confirms and saves details. Wallets support descriptions and optional kobo targets; balances and target progress are derived from ledger postings. Each Wallet or Beneficiary can have one split rule. Legacy savings rules map to the user's default Savings Wallet.
- Beneficiary detail is available at `GET /api/v1/beneficiaries/{id}` with a masked account number, linked rule, and recent transfers. Pause/resume uses `PATCH /api/v1/rules/{id}/status`; deletion of a Beneficiary with a linked rule is rejected until that rule is removed.
- Execute a development-only local simulation via `/api/v1/cycles/execute`; confirmed HePaid credits enter through the provider webhook or polling worker. Inspect wallet at `/api/v1/wallets/me`, view ledger rows at `/api/v1/transactions`, and retrieve a cycle receipt at `/api/v1/cycles/{cycle_id}/receipt`. Unaffordable allocations are recorded as skipped with requested/available amounts and a reason.
- Preview a Run Now split with `GET /api/v1/cycles/preview`, then execute it with `POST /api/v1/cycles/run-now` and an idempotency `cycle_key`. Run Now uses only the ledger-derived unallocated salary balance and does not create an income transaction; KYC is required.
- Search/filter transaction history with `limit`, `offset`, `direction`, `status`, `cycle_id`, `from_date`, `to_date` and `q`. Pagination totals are returned in `X-Total-Count`, `X-Limit` and `X-Offset`. User-scoped detail and completed-transaction CSV/PDF receipts are available at `/api/v1/transactions/{id}`, `/api/v1/transactions/{id}/receipt.csv` and `/api/v1/transactions/{id}/receipt.pdf`; CSV/PDF statements use `/api/v1/statements.csv` and `/api/v1/statements.pdf` with `start_date` and `end_date`.
- `GET /api/v1/dashboard/me` returns current salary balance, current-month salary and successful allocations, aggregate and per-Wallet balances, expected-date estimates, recent split/transaction activity, and onboarding actions. Internal Wallet allocations are not included as salary income.
- Record salary receipts, savings allocations, pending payouts, settlements and refunds as balanced debit/credit journal postings. Salary and purpose Wallet balances are read from the journal; existing activity is backfilled by migration. Each purpose Wallet has its own ledger account. Archiving requires a zero balance and no active split rule; history is retained.
- Sensitive events are recorded in `audit_events`; users can inspect their paginated audit history at `GET /api/v1/audit/me`. Audit details exclude passwords, identity payloads, bank account numbers and provider secrets.
- Authenticated users can download a JSON copy of their own profile, verification statuses, salary account, Wallets, Beneficiaries, rules, cycles and transaction records at `GET /api/v1/auth/export`. The export excludes credentials and provider webhook payloads and is audit-logged.
- Verification, salary, split, transfer, expected-payday and monthly-summary emails are queued in `notification_outbox`, deduplicated by event key, and retried by `python -m app.workers.notification_sender`. Run that worker as a separate process; expected-date reminders never initiate a split. SMTP errors are stored as generic error codes and never logged with credentials or message contents.
- `GET /api/v1/reconciliation/me` checks that the user's journal events balance and lists pending provider transfers with age/overdue indicators. Pending is shown as awaiting provider confirmation; the report does not claim external-provider reconciliation until an authoritative callback or poll result arrives.
- Admin access is isolated from customer tokens. Create an operator after migrations with `python -m app.cli create-admin`, then use `/api/v1/admin/auth/login`, `/api/v1/admin/auth/password-reset/request`, `/api/v1/admin/auth/password-reset/confirm`, `/api/v1/admin/overview`, `/api/v1/admin/users`, `/api/v1/admin/users/{id}`, filtered `/api/v1/admin/salary-transactions`, and `/api/v1/admin/audit-events`. Admin list/detail responses mask account numbers; profile/password management, reset, and logout revoke sessions.
- `POST /api/v1/admin/simulated-payins` is a local-only development/test tool requiring a KYC-approved user with a provisioned collection account. Its results are explicitly marked `simulation` and excluded from confirmed-salary totals. A provider-originated HePaid pay-in operation is not available in the current adapter.

`/api/v1/cycles/execute` does **not** prove a payment was received and is disabled outside development/test. Only confirmed HePaid virtual-account credits enter the provider-backed cycle flow. This is an assessment sandbox, not a production money-movement system.

## Required integrations and remaining assessment work

The HePaid API credential supplied with the assessment was validated against its test environment. The separate HePaid webhook signing secret is still required to accept webhook events; the polling worker is the available fallback. SMTP credentials must be configured for verification/reset emails. Workers can run as separate Docker Compose processes. Session revocation is implemented for password changes, password resets, and logout. A live hosted deployment and a provider-confirmed incoming credit demo remain outstanding.

Set the following environment values for Dojah KYC and HePaid sandbox payments:

```text
DOJAH_APP_ID=
DOJAH_PUBLIC_KEY=
DOJAH_PRIVATE_KEY=
DOJAH_WIDGET_ID=
DOJAH_FLOW_URL=
DOJAH_WEBHOOK_SECRET=
SMTP_HOST=smtp.zeptomail.com
SMTP_PORT=465
SMTP_USERNAME=emailapikey
SMTP_PASSWORD=
SMTP_FROM_EMAIL=no-reply@talentnation.ai
SMTP_USE_SSL=true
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

## Frontend handoff flow

Use the bearer token returned by customer login for every authenticated request. After registration:

1. Resend or verify email with `/api/v1/auth/resend-verification` and `/api/v1/auth/verify-email`.
2. Update the profile and expected salary day with `/api/v1/auth/profile` and read `/api/v1/auth/salary-schedule`.
3. Start KYC with `/api/v1/kyc/start` and open the returned `verification_url`. The frontend must not mark KYC complete until the API or webhook reports `verified`.
4. Use `/api/v1/payments/collection-account` to provision and retrieve the user's HePaid test collection account.
5. Use `/api/v1/beneficiaries/lookup` to resolve an account name, then create the beneficiary.
6. Create purpose wallets and fixed or percentage split rules. `POST /api/v1/rules` and `PUT /api/v1/rules/{id}` accept rule targets and priorities.
7. Preview funds with `GET /api/v1/cycles/preview`. Run a manual split with `POST /api/v1/cycles/run-now` and a unique `cycle_key`.
8. Poll or refresh `/api/v1/transactions`, `/api/v1/cycles/{cycle_id}/receipt`, `/api/v1/dashboard/me`, and `/api/v1/reconciliation/me` for status.

Provider-backed salary credits arrive only through signed HePaid webhooks or the reconciler. The development-only `/api/v1/cycles/execute` endpoint and admin pay-in simulation create local test records and must not be presented as confirmed pay-ins.

## Design notes

Amounts are integer kobo; percentage allocations use the original cycle amount and round down. Rules execute by priority, and an unaffordable allocation is skipped while later rules are checked against remaining funds. Database uniqueness guards prevent concurrent duplicate active rules per Wallet/Beneficiary and duplicate cycle creation. Journal events post equal debit and credit amounts, and journal event keys are idempotent. This remains an assessment implementation and needs independent accounting/reconciliation review before production.

## Deployment / demo

The repository includes a Dockerfile for a container host. Configure `DATABASE_URL` with a persistent PostgreSQL database, plus `JWT_SECRET_KEY` and provider/SMTP secrets in the host secret manager. PostgreSQL URLs are normalized to the installed psycopg 3 driver. Container startup applies Alembic migrations before launching Uvicorn. Run `python -m app.cli create-admin` after the first deployment/migration to create an administrator interactively.

No live deployment or provider-confirmed end-to-end pay-in/payout demo has been completed. The local cycle and admin pay-in simulations must be labelled as simulated. A real sandbox credit, resulting transfer reconciliation, and live deployment still need to be demonstrated.

## Tool choices

- Python and FastAPI: typed HTTP API and generated OpenAPI documentation.
- SQLAlchemy and Alembic: relational persistence and versioned schema changes.
- SQLite for local development; PostgreSQL through `DATABASE_URL` for deployment.
- Dojah integration for Nigerian identity verification. The full provider-approved identity and liveness flow still needs end-to-end confirmation.
- HePaid: sandbox integration for virtual accounts, transfers and reconciliation. The webhook secret is unavailable; polling is supported as a fallback.

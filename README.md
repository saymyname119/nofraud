# NoFraud · AegisPay

A single-merchant fraud screening prototype for authorized INR payments. It scores a signed Razorpay event, applies review rules, records the decision before any gateway call and streams the outcome to a React dashboard. The default gateway is a mock. The interface uses the AegisPay name.

**Try it in two minutes.** Open **Demo**, expand a transaction and inspect the reason codes and audit records. In **Try a payment**, choose ₹499, card, Visa, debit, Android and `example.com`. Compare histories. With the shipped model, the estimated risk is about **12.82%** with no history, **10.43%** with steady activity and **22.20%** during the recent burst. In **Payments**, submit a signed sample event to see the persistent ledger and SSE refresh. [Dashboard guide](dashboard/README.md)

## Run with Docker

From a clean checkout with Python and Docker Compose, generate private local settings once. The generator preserves an existing `.env`. For an existing installation, fill any missing values from [.env.example](.env.example), including distinct random secrets.

```sh
python scripts/init_env.py
docker compose up --build
```

Open [the dashboard](http://127.0.0.1:8000/) with username `merchant` and the generated `DASHBOARD_PASSWORD` from `.env`. [Interactive API](http://127.0.0.1:8000/docs) · [Health](http://127.0.0.1:8000/healthz)

SQLite uses a persistent Docker volume. A separate PostgreSQL 18 and Redis stack is available with the following command. Stop the first stack before reusing port 8000. The two database volumes have independent histories.

```sh
docker compose -f docker-compose.yml -f compose.postgres.yaml up --build
```

## Run from source

Use Python 3.11 and Node.js 22.12+ with a virtual environment. Activate it using `.venv\Scripts\Activate.ps1` on Windows or `source .venv/bin/activate` on macOS/Linux.

```sh
python -m venv .venv
# Activate the virtual environment here.
python -m pip install -r requirements.txt
python scripts/init_env.py
npm --prefix dashboard ci
npm --prefix dashboard run build
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run the initialization command once per checkout. The server mounts the compiled app on startup. For frontend development, `npm --prefix dashboard run dev` proxies API requests to port 8000. Keep the dashboard and event stream on the same origin. The supported deployment uses **one ASGI worker**. The breaker, subscriptions and demo snapshot are process-local.

### Send signed samples to a disposable mock installation

```sh
python scripts/seed_demo.py --url http://127.0.0.1:8000
```

This stores five authorizations in the Payments ledger and signs the exact HTTP bytes with `RAZORPAY_WEBHOOK_SECRET`. The **Demo** tab uses an independent in-memory SQLite database, a separate breaker and a simulated action handler. Its ₹285,499 total is the sum of ₹499, ₹45,000 and three ₹80,000 samples. Both modes support read-only scoring with up to 50 earlier payments. The browser converts local times to zoned timestamps. An empty history defaults to counts of zero and an amount ratio of one.

## Payment lifecycle

```mermaid
flowchart TD
  A["Signed payment.authorized"] --> B["Validate signature, payment ID, amount and INR"]
  B --> C["Lock ledger and check prior decision"]
  C -->|Known ID| D["Replay transaction ID and latest outcome"]
  C -->|New ID| E["Read committed card and email history"]
  E --> F["Lists, breaker, XGBoost, review rule"]
  F --> G["Commit DECIDED, history and replay key"]
  G --> H["Release lock and dispatch permitted action"]
  H --> I["Lock and append ACTION_RESULT"]
  I --> J["Commit and publish SSE"]
  J --> K["React refreshes dashboard snapshot"]
  G -->|Uncertain completion| L["Reconcile by provider lookup"]
```

1. **Intake.** The webhook checks the raw-body HMAC, rejects duplicate JSON fields, caps the request at 1 MiB and accepts positive integer paise. It rejects non-INR, contradictory card IDs, captured payments and future event times. Gateway mode requires explicit authorized status and currency. Unsupported event types are acknowledged and ignored. [Handler](app/api/webhooks.py) · [Provider webhook guidance](https://razorpay.com/docs/webhooks/validate-test/)
2. **Serialization.** SQLite takes a write reservation with `BEGIN IMMEDIATE`. PostgreSQL serializes audit writers with `SHARE ROW EXCLUSIVE`. A short payload cache handles exact retries. The durable payment-ID lookup also catches delayed and enriched retries. A changed amount under an existing ID gives HTTP 409. One merchant account owns each ledger. A single chain is a throughput bottleneck. [Processor](app/payments.py) · [Persistence](app/database.py)
3. **History.** The model uses previous events with the same card identifier and currency. Each window includes its lower boundary and excludes the candidate timestamp. Redis sorted sets use keyed names and transaction IDs. Members are published after SQL commit. SQL supplies the 24-hour average and checks all three counts in the same query. Redis failure or any mismatch uses the SQL counts. This prioritizes correctness and adds work to the read path. There is no measured speedup. Email velocity uses keyed digests and can still read earlier plaintext rows. Changing the history secret affects matching. [Velocity](app/velocity.py) · [Redis](app/redis_history.py)
4. **Decision.** Configured keyword and blocklist rules can hold a payment before scoring. Email allowlisting is restricted to the mock configuration. A breaker bypass routes to review. A bypassed model has a null score. Otherwise the calibrated classifier recommends CAPTURE, VERIFY or HOLD. In mock mode, five earlier customer or same-card events in five minutes can elevate CAPTURE to VERIFY. This rule includes previously committed authorizations with the same timestamp. The model still excludes ties. Gateway use requires explicit `velocity_review.enable_gateway: true` after merchant validation. See [the measured review cost](RESULTS.md). [Policy code](app/decision/engine.py) · [Settings](config.yaml)
5. **Actions.** Shadow mode records the proposed action and skips every gateway call. HOLD leaves the payment uncaptured by this service. VERIFY records `REVIEW_REQUIRED` for manual handling and leaves capture pending. CAPTURE submits the authorized ID and exact INR amount through the configured adapter. A payment link would create a separate collection request. Merchant capture settings and downstream handling determine the ultimate status of an authorization. [Execution](app/action/action_handler.py) · [Capture API](https://razorpay.com/docs/api/payments/capture/) · [Payment Links](https://razorpay.com/docs/payments/payment-links/)
6. **Crash recovery.** The first commit is an at-most-once dispatch reservation. A crash between commits can leave a PENDING row even if the provider accepted the action. A timeout produces UNKNOWN. The second transaction appends a sanitized outcome. Replays return the original ID and most recent status. An HTTP 200 acknowledges processing, with the outcome reported in `action_status`. Operator reconciliation covers ambiguous captures. The service has no distributed transaction with the provider. [Recovery](scripts/reconcile.py)
7. **Dashboard.** The Payments snapshot reads the ledger list, audit window and totals in one database snapshot. The process-local breaker is sampled separately. The SSE payload carries the transaction ID, score, reasons, decision and outcome. Each client has a bounded queue. The browser reloads the snapshot on connection, payment events and a 30-second timer. Under load a slow subscriber can miss individual updates and recover the latest state from the ledger. Displayed hold volume measures decisions in the reporting window. Financial impact requires later outcome data. [Events](app/sse.py) · [Dashboard API](app/api/dashboard.py)

### Model and screening evidence

On **88,581** later IEEE-CIS rows, the history-aware XGBoost bundle reached **0.760270 ROC-AUC**, **0.118666 average precision** and **0.031906 Brier score**. The shared-fields baseline scored 0.736346 ROC-AUC. The online service has nine inputs. The payment amount influences the model through its ratio to prior spending. Amount alone cannot distinguish two otherwise identical first payments. Offline card groups use a proxy constructed from anonymous attributes. Online grouping uses the provider's opaque card ID. Validation on local merchant outcomes and non-card traffic is still needed.

The default policy pools all amounts into one band. It approximates a **5%** review budget and **1%** hold budget from calibration scores. The score-only holdout replay flagged **4,446** payments, including **785** of **3,083** positives. That is **17.66% precision** and **25.46% recall**. It missed **2,298** positives. Tied calibrated scores can move the workload away from the target. Tuning was motivated by a prior evaluation on the same period. A fresh period would provide a stronger prospective test. The cost calculations are illustrative. Projected savings require actual losses, recovery rates and intervention outcomes. [Full results, limitations and reproducible commands](RESULTS.md)

The model loader verifies the artifact digest and feature contract before serving. Load trusted bundles only. TreeSHAP explanations group positive contributions on the raw classifier margin before calibration. A policy escalation appears separately. [Model](app/scoring/model.py) · [Explanation mapping](app/scoring/reason_codes.py)

### Circuit breaker and shadow comparison

The default breaker opens after **120 committed requests reaching the scoring branch in 60 seconds**, or when the five-minute hold rate exceeds **5%** over at least **20** model decisions. It routes the ML branch to manual review while open. Bypassed requests still count toward volume, while only scored decisions contribute to the hold fraction. Earlier list rules still run. It closes when both trigger conditions clear and at least 60 seconds have elapsed since opening. Shadow evaluations stay out of the live window. A restart resets the process-local counters. [Implementation](app/decision/circuit_breaker.py)

```sh
python scripts/shadow_compare.py
```

This replays the same 18 synthetic events through the history model and the shared-fields model in an isolated ledger. Six proposed actions differ with the shipped bundles. Every effective action is `PASS (shadow)`. The comparison measures behavior on examples. The labeled holdout above measures offline ranking and screening. Live model rollout and production savings have yet to be evaluated.

## API and operational checks

| Route | Purpose |
| --- | --- |
| `GET /healthz` | Database probe after startup model validation |
| `POST /api/v1/webhooks/razorpay` | Signed authorization intake |
| `POST /api/v1/predictions` | Score a single preview |
| `POST /api/v1/predictions/compare` | Compare three sample histories |
| `POST /api/v1/predictions/compare/custom` | Compare one card payment with and without supplied history |
| `GET /api/v1/dashboard/snapshot`, `/demo` | Operational or isolated simulated view under the dashboard prefix |
| `GET /api/v1/dashboard/payments`, `/audit`, `/stats`, `/breaker` | Individual read models under the same prefix |
| `GET /api/v1/dashboard/events` | Server-Sent Events |

**Access.** The generated dashboard password protects the UI, previews, docs and SSE using HTTP Basic. Use HTTPS outside localhost. The health probe is public and the webhook uses a separate signature. Production and gateway configurations reject missing or placeholder secrets at startup. Local development can run preview-only without a configured webhook secret. The app represents a single merchant. Role-based reviewer queues, rotated credentials and remote monitoring would be separate deployment work.

**Audit.** The dashboard verifies the recent window against its preceding record. PostgreSQL and SQLite triggers reject ordinary updates and deletes. Each entry covers its content and the previous hash. Use the full verifier below to check older entries. Retain a head hash independently and supply it later to detect removal of that checkpoint. A database owner capable of rewriting the chain can also alter local evidence. [Verifier](scripts/verify_audit.py)

```sh
python -m scripts.verify_audit
python -m scripts.verify_audit --checkpoint SAVED_HEAD_HASH
python -m scripts.reconcile
python -m scripts.reconcile --tx-id INTERNAL_TRANSACTION_ID
```

Run these commands in the same environment and database as the API. For Compose, prefix the command with `docker compose exec aegispay`. Reconciliation first lists outstanding CAPTURE intents. With a transaction ID and the matching Razorpay configuration, it reads the provider record, checks the payment ID, currency and amount, and appends a terminal result only when confirmed. It never issues another capture. Manual review and an authorization that remains pending require operator attention.

## Tests

```sh
python -m pytest -q
npm --prefix dashboard run lint
npm --prefix dashboard run build
```

To include the real backend integration test, set `NOFRAUD_TEST_POSTGRES` to a dedicated `postgresql+asyncpg://` test URL and `NOFRAUD_TEST_REDIS` to a dedicated `redis://` test URL. The test creates and removes its own PostgreSQL schema. It exercises concurrent duplicate webhooks, Redis counts, SQL fallback, dashboard totals, hash verification and database write guards. Mocked HTTP outcomes cover timeout recovery. Real Razorpay authorizations and charge outcomes are outside this test suite. [Integration test](tests/test_backends.py) · [Payment failure cases](tests/test_payment_safety.py)

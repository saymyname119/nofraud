# AegisPay — Autonomous Real-Time Payment Fraud Defense on Razorpay

AegisPay scores authorized Razorpay payments and applies a capture, verification, or hold policy within the authorization window.

---

## 💡 How It Works

```text
Customer Pays → Razorpay Authorizes (Funds reserved, NOT captured)
                          │
                          ▼ Webhook: payment.authorized
                    AegisPay Scoring API
                          │
        ┌─────────────────┼─────────────────┐
     LOW risk          MEDIUM risk       HIGH risk
     CAPTURE             VERIFY            HOLD
  (Settle funds)    (Step-up link sent)  (Do not capture → auto-refunds)
```

1. **Reversible Hold**: Orders use Razorpay's delayed capture (`payment_capture = 0`). The money is reserved, but not settled.
2. **Explainable scoring**: The model uses card details, email domain, device type, and recent card payment history. Calibrated XGBoost scores include **SHAP reason codes**. A configurable recent-activity rule can require verification independently.
3. **Amount-Aware Thresholds**: A ₹100 payment needs near-certainty to pause; a ₹50,000 payment faces stricter scrutiny.
4. **Tamper-Evident Audit Trail**: Every decision is logged into an append-only SHA-256 hash chain.
5. **Live Merchant Dashboard**: Real-time event streaming (SSE) showing transactions, reason breakdowns, and audit integrity.

---

## 🚀 Quickstart

### Prerequisites
- Python 3.11+
- Node.js 20.19+ or 22.12+ (for frontend dashboard)
- Docker (optional, for containerized run)

### Option 1: Docker (Recommended)

Run both the API and dashboard with a single command:

```bash
# Clone the repository
git clone https://github.com/saymyname119/nofraud.git
cd nofraud

# Run with Docker Compose
docker compose up --build
```
- API & Swagger docs: `http://localhost:8000/docs`
- Live Dashboard: `http://localhost:8000`

Compose stores SQLite data on the `aegispay-data` volume. If upgrading an existing Compose deployment that used `/app/aegispay.db`, stop the old container and back up that database before replacing the container. Restore the backup as `aegispay.db` in the volume.

---

### Option 2: Local Development

#### 1. Setup Backend
```bash
# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate       # On Linux/macOS
# or: .\.venv\Scripts\activate  # On Windows

# Install dependencies
pip install -r requirements.txt

# Create .env from template
cp .env.example .env

# Run FastAPI backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

#### 2. Setup Dashboard
In a separate terminal:
```bash
cd dashboard
npm ci
npm run dev
```
Open `http://localhost:5173` in your browser.

---

## 🧪 Testing the Live Simulation

Select **Demo** in the dashboard header to see five sample payments scored by the bundled model, their suggested actions, and a verified sample audit chain. The demo runs in a temporary in-memory ledger and simulates gateway responses.

Select **Payments** to see the server's saved payment and audit records. New signed authorizations update this view via Server-Sent Events. The banner indicates whether the server uses Razorpay or the mock gateway. Use **Try a payment** in either view to preview a score with sample or custom history.

To test webhook intake and live updates in the **Payments** view, run the seed script against a separate test database with `razorpay.mock_mode: true`:

```bash
python scripts/seed_demo.py
```

The script submits a ₹499 purchase, a ₹45,000 purchase, and three rapid ₹80,000 purchases. These signed webhook events are saved to the database configured for the target server.

Set `RAZORPAY_WEBHOOK_SECRET` in the environment or `.env` to match the server. Use `--secret` to override it. The demo exits with an error if any payment is rejected.

Watch the dashboard at `http://localhost:8000` with Docker or `http://localhost:5173` with Vite.

Open **Try a payment** in the dashboard to enter an amount and payment method, along with optional card, device, and email-domain details. The preview shows the model's estimated fraud probability, reason codes, and suggested action. It runs in memory with the current time and an empty payment history.

Select **Compare sample histories** to score the same payment at one instant with no history, a steady customer history, and a recent payment burst. The three profiles use synthetic transactions and run in memory.

---

## ⚙️ Configuration

Key tunables live in [`config.yaml`](config.yaml):

| Key | Description | Default |
|---|---|---|
| `razorpay.mock_mode` | Simulate Razorpay API responses without real keys | `true` |
| `shadow_mode` | Score and log decisions without executing adverse actions | `false` |
| `thresholds.amount_buckets` | Amount-tiered risk cutoffs | Configured |
| `thresholds.verify_threshold_ratio` | Multiplier applied to each HOLD cutoff to determine when VERIFY starts | `0.6` |
| `circuit_breaker.hold_rate_threshold` | Max hold percentage before fail-open safety trips | `0.05` (5%) |
| `model.artifact_path`, `model.version_path` | Model and manifest paths, relative to the repository root or absolute | `ml/artifact/history/model.pkl`, `ml/artifact/history/version.json` |
| `velocity_review.prior_payments_5min` | Prior payments by the same customer that can send a capture decision to verification | `5` |

The default model uses counts over the previous 5 minutes, 1 hour, and 24 hours, plus the current amount relative to the previous 24-hour mean. For card authorizations, the server links earlier records by Razorpay card ID and currency. History starts accumulating as authorizations arrive with a card ID. The review policy separately uses a five-minute window of prior customer payments. See [evaluation results](RESULTS.md) for the training data and held-out metrics.

In **Try a payment**, select **Card** and **Use my own history** to compare the same payment with and without up to 50 earlier payments. Enter an amount and local date and time for each payment on the same card. The preview does not save the entered payments or call Razorpay. **Compare sample histories** is also available. Other payment methods currently use the model's no-card-history defaults.

---

## 🔗 Razorpay Webhook Setup (Live Test Mode)

To connect live Razorpay test-mode payments:

1. Expose your local port:
   ```bash
   ngrok http 8000
   ```
2. In **Razorpay Dashboard → Settings → Webhooks**:
   - **Webhook URL:** `https://<your-ngrok-domain>/api/v1/webhooks/razorpay`
   - **Secret:** Enter matching `RAZORPAY_WEBHOOK_SECRET` from `.env`.
   - **Active Events:** Select `payment.authorized`.
3. In `config.yaml`, set `razorpay.mock_mode: false` and set your keys in `.env`.

---

## 📁 Repository Structure

```text
nofraud/
├── app/
│   ├── action/          # Razorpay API client & action routing (Capture/Verify/Hold)
│   ├── api/             # Webhook listeners & dashboard REST/SSE endpoints
│   ├── audit/           # Tamper-evident SHA-256 hash-chain ledger
│   ├── decision/        # Policy layers, circuit breaker & cost matrix engine
│   ├── scoring/         # ML feature builder, model inference & SHAP reason mapping
│   ├── config.py        # Settings loader
│   ├── database.py      # SQLite / PostgreSQL async session manager
│   └── main.py          # FastAPI application factory
├── dashboard/           # React + Vite live merchant dashboard
├── ml/
│   ├── train.py         # Offline training pipeline (XGBoost + Isolation Forest)
│   ├── evaluate.py      # Cost matrix sweep & threshold evaluation
│   └── artifact/        # Pretrained model weights & SHAP baseline
├── scripts/
│   └── seed_demo.py     # Staged demo transaction generator
├── tests/               # Automated test suite (pytest)
├── Dockerfile           # Multi-stage production container build
├── docker-compose.yml   # Production compose service
└── config.yaml          # System thresholds & operational config
```

---

## 🛡️ Running Automated Tests

```bash
pytest tests/
```
The integration and unit tests cover:
- Webhook signature security and idempotency replay.
- Policy and circuit breaker fail-safe behaviors.
- SHA-256 hash-chain verification and tamper detection.

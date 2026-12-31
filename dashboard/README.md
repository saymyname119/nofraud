# AegisPay dashboard

This React dashboard reads payment decisions from the [NoFraud FastAPI service](../README.md). The browser never needs a Razorpay key or a webhook signing secret.

## Run locally

Start the API on port 8000 using the [repository instructions](../README.md). From this directory, run the following commands.

```sh
npm ci
npm run dev
```

Open the address Vite prints. In development Vite proxies `/api` to the local API. To exercise the same-origin app and its optional merchant password challenge, run `npm run build`, restart the API, and open the API root. Use the configured merchant credentials when prompted.

## Reading the dashboard

- **Payments** loads `/api/v1/dashboard/snapshot` from the configured ledger. The gateway badge identifies the current server configuration. The dashboard refreshes on payment events, reconnection and every 30 seconds. If a refresh fails, the previous snapshot stays visible with its last update time.
- **Demo** loads `/api/v1/dashboard/demo`. The server processes sample payments in a separate in-memory ledger and caches that run. Its volume, audit records and breaker statistics belong to that sample.
- **Try a payment** calls the preview endpoints in either view. Enter times in the browser’s local time zone. The card model uses the most recent 24 hours of supplied history. The displayed average covers every entered payment. The recent-activity rule can recommend manual review independently of the model estimate.
- **Recent transactions** lists a policy decision and execution result for each authorization. Expand a row to inspect the estimated risk, rule outcomes, shadow intent and transaction ID. A policy bypass appears as unscored. The hold total sums the amounts of hold decisions. Actual losses prevented would require later outcome labels.
- **Audit hash chain** displays the latest records, newest first. Expand a record to compare its previous hash with the record below it. The backend verifies the returned window. Use the transaction ID to correlate decisions and outcomes.

## Verify a change

Run `npm run lint` and `npm run build`. In a local mock session, switch between Payments and Demo and refresh each view. Use a signed test payment to confirm that Payments refreshes while the demo run stays isolated. Compare a sample history and an equivalent custom history at the same amount. Check that changing an input clears the previous result and a future timestamp produces a validation error.

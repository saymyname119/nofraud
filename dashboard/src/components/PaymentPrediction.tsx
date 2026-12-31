import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ChevronDown, Plus, X } from 'lucide-react';
import { compareCustomPaymentHistory, comparePaymentHistories, predictPayment } from '../api';
import type { HistoryPrediction, PredictionResult } from '../api';
import { formatRisk, reasonLabel } from '../paymentDisplay';

const actionStyles = { CAPTURE: 'success', VERIFY: 'info', HOLD: 'warning' };
const MAX_HISTORY_PAYMENTS = 50;

function optionalValue(fields: FormData, name: string) {
  return String(fields.get(name) ?? '').trim() || undefined;
}

function priorTime(value: string, index: number) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime()) || date.getFullYear() > 9999 || date.getTime() >= Date.now()) {
    throw new Error(`Previous payment ${index + 1} needs a valid date and time in the past.`);
  }
  // A daylight saving gap can silently roll a local time forward by an hour.
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  if (local.toISOString().slice(0, 16) !== value.slice(0, 16)) {
    throw new Error(`Check the local time for previous payment ${index + 1}.`);
  }
  return date.toISOString();
}

function PredictionDetails({ prediction }: { prediction: PredictionResult }) {
  return (
    <div className="prediction-details">
      <div>
        <span className="text-muted text-sm">Estimated fraud probability</span>
        <div className="text-2xl font-semibold">
          {formatRisk(prediction.p_fraud)}
        </div>
      </div>
      <div className="flex items-center gap-2">
        <span className="text-muted text-sm">Suggested action</span>
        <span className={`badge ${actionStyles[prediction.suggested_action]}`}>
          {prediction.suggested_action === 'VERIFY' ? 'Manual review' : prediction.suggested_action}
        </span>
      </div>
      {prediction.velocity_review_applied && (
        <p className="text-sm">The recent activity rule triggered manual review.</p>
      )}
      <ul aria-label="Model reason codes" className="prediction-reasons">
        {prediction.reasons.map((reason) => (
          <li className="badge neutral" key={reason} title={reason}>{reasonLabel(reason)}</li>
        ))}
      </ul>
    </div>
  );
}

type Preview =
  | { mode: 'single'; prediction: PredictionResult }
  | { mode: 'compare' | 'custom'; histories: HistoryPrediction[] };

export function PaymentPrediction() {
  const [method, setMethod] = useState('card');
  const [result, setResult] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<Preview['mode'] | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyRows, setHistoryRows] = useState([0]);
  const nextHistoryRow = useRef(1);
  const showCustomHistory = method === 'card' && historyOpen;

  function clearResult() {
    setResult(null);
    setError('');
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const submitter = (event.nativeEvent as SubmitEvent).submitter;
    const mode = showCustomHistory ? 'custom' : submitter?.getAttribute('value') === 'compare' ? 'compare' : 'single';
    setPending(mode);
    clearResult();
    try {
      const payment = {
        amount_inr: String(fields.get('amount_inr')),
        method,
        card_network: optionalValue(fields, 'card_network'),
        card_type: optionalValue(fields, 'card_type'),
        email_domain: optionalValue(fields, 'email_domain'),
        device: optionalValue(fields, 'device'),
      };
      if (mode === 'custom') {
        const history = historyRows.map((row, index) => ({
          amount_inr: String(fields.get(`history_amount_${row}`)),
          paid_at: priorTime(String(fields.get(`history_time_${row}`)), index),
        }));
        setResult({ mode, histories: await compareCustomPaymentHistory(payment, history) });
      } else if (mode === 'compare') {
        setResult({ mode: 'compare', histories: await comparePaymentHistories(payment) });
      } else {
        setResult({ mode: 'single', prediction: await predictPayment(payment) });
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'TimeoutError') {
        setError('Scoring took too long. Try again.');
      } else if (err instanceof Error && !(err instanceof TypeError || err instanceof SyntaxError)) {
        setError(err.message);
      } else {
        setError('Could not reach the model. Try again.');
      }
    } finally {
      setPending(null);
    }
  }

  return (
    <details className="glass-panel prediction-panel" id="try-payment">
      <summary className="prediction-summary">
        <span>Try a payment</span>
        <ChevronDown size={18} aria-hidden />
      </summary>
      <div className="prediction-content">
        <p id="prediction-help">
          This preview runs without saving or charging a payment.{' '}
          {method === 'card'
            ? 'Compare the same amount with different histories on one card.'
            : 'Sample history can affect the suggested action for this method. Select Card to compare scores with your own history.'}
        </p>
        <form className={`prediction-form${showCustomHistory ? ' prediction-form-custom' : ''}`}
          onSubmit={submit} aria-describedby="prediction-help" onChange={clearResult}>
          <div className="prediction-payment">
            <fieldset className="prediction-fields" disabled={pending !== null}>
              <label>
                Amount (₹)
                <input name="amount_inr" type="number" inputMode="decimal" step="0.01" min="0.01"
                  max="9999999999.99" required placeholder="499.00" />
              </label>
              <label>
                Payment method
                <select value={method} onChange={(event) => setMethod(event.target.value)}>
                  <option value="card">Card</option>
                  <option value="upi">UPI</option>
                  <option value="netbanking">Net banking</option>
                  <option value="wallet">Wallet</option>
                  <option value="emi">EMI</option>
                </select>
              </label>
              {method === 'card' && (
                <>
                  <label>
                    Card network
                    <select name="card_network">
                      <option value="">Unknown</option>
                      <option value="visa">Visa</option>
                      <option value="mastercard">Mastercard</option>
                      <option value="american express">American Express</option>
                      <option value="discover">Discover</option>
                    </select>
                  </label>
                  <label>
                    Card type
                    <select name="card_type">
                      <option value="">Unknown</option>
                      <option value="debit">Debit</option>
                      <option value="credit">Credit</option>
                      <option value="charge card">Charge card</option>
                    </select>
                  </label>
                </>
              )}
              <label>
                Email domain <span className="text-muted">(optional)</span>
                <input name="email_domain" type="text" inputMode="url" autoComplete="off" maxLength={253} placeholder="example.com" />
              </label>
              <label>
                Device
                <select name="device">
                  <option value="">Unknown</option>
                  <option value="Windows">Windows</option>
                  <option value="Macintosh">Mac</option>
                  <option value="Linux">Linux</option>
                  <option value="Android">Android</option>
                  <option value="iOS">iPhone</option>
                  <option value="iPad">iPad</option>
                </select>
              </label>
            </fieldset>
            <div className="prediction-actions">
              {!showCustomHistory && (
                <>
                  <button className="prediction-submit" type="submit" disabled={pending !== null}>
                    {pending === 'single' ? 'Scoring payment…' : 'Check prediction'}
                  </button>
                  <button className="prediction-submit prediction-submit-secondary" type="submit"
                    value="compare" disabled={pending !== null}>
                    {pending === 'compare' ? 'Comparing…' : 'Compare sample histories'}
                  </button>
                </>
              )}
              {method === 'card' && (
                <button
                  className="prediction-submit prediction-submit-secondary"
                  type="button" aria-expanded={showCustomHistory} aria-controls="prediction-custom-history"
                  disabled={pending !== null} onClick={() => {
                    setHistoryOpen(!historyOpen);
                    clearResult();
                  }}
                >
                  {showCustomHistory ? 'Back to sample options' : 'Use my own history'}
                </button>
              )}
            </div>
          </div>
          <div id="prediction-custom-history" hidden={!showCustomHistory}>
            <fieldset className="prediction-history-editor" disabled={!showCustomHistory || pending !== null}
              aria-describedby="prediction-history-help">
              <legend className="font-semibold">Previous payments</legend>
              <p id="prediction-history-help" className="text-muted text-sm">
                Enter payments on the same card in your local time. The score uses the last 24 hours.
              </p>
              {historyRows.map((row, index) => (
                <div key={row} className="prediction-history-row">
                  <label>
                    Amount (₹)
                    <input name={`history_amount_${row}`} type="number" inputMode="decimal"
                      aria-label={`Previous payment ${index + 1} amount (₹)`}
                      step="0.01" min="0.01" max="9999999999.99" required />
                  </label>
                  <label className="prediction-history-time">
                    Date and time
                    <input name={`history_time_${row}`} type="datetime-local"
                      aria-label={`Previous payment ${index + 1} date and time`} required />
                  </label>
                  {historyRows.length > 1 && (
                    <button className="prediction-submit prediction-submit-secondary prediction-remove" type="button"
                      aria-label={`Remove previous payment ${index + 1}`} title="Remove previous payment"
                      onClick={() => {
                        setHistoryRows(historyRows.filter((id) => id !== row));
                        clearResult();
                      }}>
                      <X size={17} aria-hidden />
                    </button>
                  )}
                </div>
              ))}
              <div className="prediction-actions">
                <button className="prediction-submit prediction-submit-secondary" type="button"
                  disabled={historyRows.length >= MAX_HISTORY_PAYMENTS}
                  onClick={() => {
                    setHistoryRows([...historyRows, nextHistoryRow.current++]);
                    clearResult();
                  }}>
                  <Plus size={16} aria-hidden /> Add previous payment
                </button>
                <button className="prediction-submit" type="submit" disabled={pending !== null}>
                  {pending === 'custom' ? 'Comparing…' : 'Compare with my history'}
                </button>
              </div>
            </fieldset>
          </div>
        </form>
        {error && <p className="prediction-error" role="alert">{error}</p>}
        <div role="status">
          {result?.mode === 'single' && (
            <div className="prediction-result">
              <PredictionDetails prediction={result.prediction} />
              <p className="text-xs text-muted">Model {result.prediction.model_version} · Factors can include missing or default values.</p>
            </div>
          )}
          {result && result.mode !== 'single' && (
            <div className="prediction-result">
              <h2 className="text-lg font-semibold">
                {result.mode === 'custom' ? 'Your history comparison' : 'Sample history comparison'}
              </h2>
              <div className="prediction-comparison">
                {result.histories.map((history) => (
                  <article className="prediction-history" key={history.name}>
                    <h3 className="font-semibold">{history.name}</h3>
                    <PredictionDetails prediction={history.prediction} />
                    <p className="text-muted text-sm">
                      {history.past_payments} prior {history.past_payments === 1 ? 'payment' : 'payments'} · {history.payments_last_five_minutes} in the last 5 minutes
                    </p>
                    {history.average_payment_inr !== null && (
                      <p className="text-muted text-sm">
                        Average of all entries {history.average_payment_inr.toLocaleString('en-IN', {
                          style: 'currency', currency: 'INR',
                        })}
                      </p>
                    )}
                  </article>
                ))}
              </div>
              <p className="text-xs text-muted">Model {result.histories[0]?.prediction.model_version} · Factors can include missing or default values.</p>
            </div>
          )}
        </div>
      </div>
    </details>
  );
}

import { useState } from 'react';
import type { FormEvent } from 'react';
import { ChevronDown } from 'lucide-react';
import { comparePaymentHistories, predictPayment } from '../api';
import type { HistoryPrediction, PredictionResult } from '../api';

const reasonLabels: Record<string, string> = {
  VELOCITY_HIGH: 'Recent payment activity',
  AMOUNT_ANOMALY: 'Transaction amount',
  NEW_DEVICE: 'Device information',
  NEW_EMAIL_DOMAIN: 'Email domain',
  RAPID_REPEAT: 'Payment timing',
  NOVEL_PATTERN: 'Transaction pattern',
};

const actionStyles = { CAPTURE: 'success', VERIFY: 'info', HOLD: 'warning' };

function optionalValue(fields: FormData, name: string) {
  return String(fields.get(name) ?? '').trim() || undefined;
}

function PredictionDetails({ prediction }: { prediction: PredictionResult }) {
  return (
    <div className="prediction-details">
      <div>
        <span className="text-muted text-sm">Estimated fraud probability</span>
        <div className="text-2xl font-semibold">
          {prediction.p_fraud.toLocaleString(undefined, { style: 'percent', maximumFractionDigits: 2 })}
        </div>
      </div>
      <div className="flex items-center gap-2">
        <span className="text-muted text-sm">Suggested action</span>
        <span className={`badge ${actionStyles[prediction.suggested_action]}`}>{prediction.suggested_action}</span>
      </div>
      {prediction.velocity_review_applied && (
        <p className="text-sm">Recent payment activity triggered verification.</p>
      )}
      <ul aria-label="Model reason codes" className="prediction-reasons">
        {prediction.reasons.map((reason) => (
          <li className="badge neutral" key={reason} title={reason}>{reasonLabels[reason] ?? reason}</li>
        ))}
      </ul>
    </div>
  );
}

type Preview =
  | { mode: 'single'; prediction: PredictionResult }
  | { mode: 'compare'; histories: HistoryPrediction[] };

export function PaymentPrediction() {
  const [method, setMethod] = useState('card');
  const [result, setResult] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState<Preview['mode'] | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const compare = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'compare';
    setPending(compare ? 'compare' : 'single');
    setResult(null);
    setError('');
    try {
      const payment = {
        amount_inr: String(fields.get('amount_inr')),
        method,
        card_network: optionalValue(fields, 'card_network'),
        card_type: optionalValue(fields, 'card_type'),
        email_domain: optionalValue(fields, 'email_domain'),
        device: optionalValue(fields, 'device'),
      };
      if (compare) {
        setResult({ mode: 'compare', histories: await comparePaymentHistories(payment) });
      } else {
        setResult({ mode: 'single', prediction: await predictPayment(payment) });
      }
    } catch (err) {
      const message = err instanceof Error && !(err instanceof TypeError)
        ? err.message
        : 'Could not reach the model. Try again.';
      setError(message);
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
          {method === 'card'
            ? 'Compare the same card payment across three sample histories. Recent card activity can change the fraud score.'
            : 'Sample history can affect the suggested action for this method. Select Card to see how history affects the fraud score.'}
        </p>
        <form onSubmit={submit} aria-describedby="prediction-help" onChange={() => {
          setResult(null);
          setError('');
        }}>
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
            <button className="prediction-submit" type="submit" disabled={pending !== null}>
              {pending === 'single' ? 'Scoring payment…' : 'Check prediction'}
            </button>
            <button className="prediction-submit prediction-submit-secondary" type="submit"
              value="compare" disabled={pending !== null}>
              {pending === 'compare' ? 'Comparing…' : 'Compare sample histories'}
            </button>
          </div>
        </form>
        {error && <p className="prediction-error" role="alert">{error}</p>}
        <div role="status">
          {result?.mode === 'single' && (
            <div className="prediction-result">
              <PredictionDetails prediction={result.prediction} />
              <p className="text-xs text-muted">Model {result.prediction.model_version}</p>
            </div>
          )}
          {result?.mode === 'compare' && (
            <div className="prediction-result">
              <h2 className="text-lg font-semibold">Sample history comparison</h2>
              <div className="prediction-comparison">
                {result.histories.map((history) => (
                  <article className="prediction-history" key={history.name}>
                    <h3 className="font-semibold">{history.name}</h3>
                    <p className="text-muted text-sm">
                      {history.past_payments} prior payments · {history.payments_last_five_minutes} in the last 5 minutes
                    </p>
                    {history.average_payment_inr !== null && (
                      <p className="text-muted text-sm">
                        Average payment {history.average_payment_inr.toLocaleString('en-IN', {
                          style: 'currency', currency: 'INR',
                        })}
                      </p>
                    )}
                    <PredictionDetails prediction={history.prediction} />
                  </article>
                ))}
              </div>
              <p className="text-xs text-muted">Model {result.histories[0]?.prediction.model_version}</p>
            </div>
          )}
        </div>
      </div>
    </details>
  );
}

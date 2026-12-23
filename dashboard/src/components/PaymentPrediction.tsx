import { useState } from 'react';
import type { FormEvent } from 'react';
import { ChevronDown } from 'lucide-react';
import { predictPayment } from '../api';
import type { PredictionResult } from '../api';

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

export function PaymentPrediction() {
  const [method, setMethod] = useState('card');
  const [result, setResult] = useState<PredictionResult | null>(null);
  const [error, setError] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setIsSubmitting(true);
    setResult(null);
    setError('');
    try {
      setResult(await predictPayment({
        amount_inr: String(fields.get('amount_inr')),
        method,
        card_network: optionalValue(fields, 'card_network'),
        card_type: optionalValue(fields, 'card_type'),
        email_domain: optionalValue(fields, 'email_domain'),
        device: optionalValue(fields, 'device'),
      }));
    } catch (err) {
      const message = err instanceof Error && !(err instanceof TypeError)
        ? err.message
        : 'Could not reach the model. Try again.';
      setError(message);
    } finally {
      setIsSubmitting(false);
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
          Enter payment details to see a model estimate. Each preview runs in memory with an empty payment history.
        </p>
        <form onSubmit={submit} aria-describedby="prediction-help" onChange={() => {
          setResult(null);
          setError('');
        }}>
          <fieldset className="prediction-fields" disabled={isSubmitting}>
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
          <button className="prediction-submit" type="submit" disabled={isSubmitting}>
            {isSubmitting ? 'Scoring payment…' : 'Check prediction'}
          </button>
        </form>
        {error && <p className="prediction-error" role="alert">{error}</p>}
        <div role="status">
          {result && (
            <div className="prediction-result">
              <div>
                <span className="text-muted text-sm">Estimated fraud probability</span>
                <div className="text-2xl font-semibold">
                  {result.p_fraud.toLocaleString(undefined, { style: 'percent', maximumFractionDigits: 2 })}
                </div>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-muted text-sm">Suggested action</span>
                <span className={`badge ${actionStyles[result.suggested_action]}`}>{result.suggested_action}</span>
              </div>
              <ul aria-label="Model reason codes" className="prediction-reasons">
                {result.reasons.map((reason) => (
                  <li className="badge neutral" key={reason} title={reason}>{reasonLabels[reason] ?? reason}</li>
                ))}
              </ul>
              <p className="text-xs text-muted">Model {result.model_version}</p>
            </div>
          )}
        </div>
      </div>
    </details>
  );
}

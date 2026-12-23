import { useEffect, useState } from 'react';

export interface PaymentDecision {
  id: number;
  tx_id: string;
  payment_id: string | null;
  timestamp: string;
  amount: number | null;
  action: 'CAPTURE' | 'VERIFY' | 'HOLD' | 'PASS (shadow)' | string;
  p_fraud: number | null;
  reasons: string[];
  shadow_mode: boolean;
  layer_verdicts: Record<string, string>;
}

export interface AuditRecord {
  id: number;
  record_type: string;
  tx_id: string;
  timestamp: string;
  previous_log_hash: string;
  record_hash: string;
  hash_valid: boolean;
}

export interface CostStats {
  period: string;
  total_volume: number;
  held_volume: number;
  total_decisions: number;
  action_breakdown: Record<'CAPTURE' | 'VERIFY' | 'HOLD' | 'PASS (shadow)', number>;
}

export interface BreakerStatus {
  state: 'OPEN' | 'CLOSED';
  hold_rate: number;
  opened_at: number | null;
}

const API_BASE = '/api/v1/dashboard';

export interface PredictionInput {
  amount_inr: string;
  method: string;
  card_network?: string;
  card_type?: string;
  email_domain?: string;
  device?: string;
}

export interface PredictionResult {
  p_fraud: number;
  reasons: string[];
  model_version: string;
  suggested_action: 'CAPTURE' | 'VERIFY' | 'HOLD';
  velocity_review_applied: boolean;
}

export interface HistoryPrediction {
  name: string;
  past_payments: number;
  payments_last_five_minutes: number;
  average_payment_inr: number | null;
  prediction: PredictionResult;
}

export interface PriorPaymentInput {
  amount_inr: string;
  paid_at: string;
}

async function requestPrediction<T>(
  path: string,
  input: PredictionInput | { payment: PredictionInput; history: PriorPaymentInput[] },
  validationMessage = 'Check the amount and use an email domain such as example.com.',
): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (response.status === 422) {
    const result: { detail?: unknown } | null = await response.json().catch(() => null);
    throw new Error(typeof result?.detail === 'string' ? result.detail : validationMessage);
  }
  if (!response.ok) {
    throw new Error('The model could not score this payment. Try again.');
  }
  return response.json();
}

export function predictPayment(input: PredictionInput): Promise<PredictionResult> {
  return requestPrediction('/api/v1/predictions', input);
}

export function comparePaymentHistories(input: PredictionInput): Promise<HistoryPrediction[]> {
  return requestPrediction('/api/v1/predictions/compare', input);
}

export function compareCustomPaymentHistory(payment: PredictionInput, history: PriorPaymentInput[]): Promise<HistoryPrediction[]> {
  return requestPrediction(
    '/api/v1/predictions/compare/custom',
    { payment, history },
    'Check the current payment details and enter an amount and an earlier date and time for each previous payment.',
  );
}

export async function fetchPayments(signal?: AbortSignal): Promise<PaymentDecision[]> {
  const res = await fetch(`${API_BASE}/payments`, { signal });
  if (!res.ok) throw new Error('Failed to fetch payments');
  const data = await res.json();
  return data.payments;
}

export async function fetchAuditLog(signal?: AbortSignal): Promise<AuditRecord[]> {
  const res = await fetch(`${API_BASE}/audit`, { signal });
  if (!res.ok) throw new Error('Failed to fetch audit log');
  const data = await res.json();
  return data.logs;
}

export async function fetchStats(signal?: AbortSignal): Promise<CostStats> {
  const res = await fetch(`${API_BASE}/stats`, { signal });
  if (!res.ok) throw new Error('Failed to fetch stats');
  return await res.json();
}

export async function fetchBreakerStatus(): Promise<BreakerStatus> {
  const res = await fetch(`${API_BASE}/breaker`);
  if (!res.ok) throw new Error('Failed to fetch breaker status');
  return await res.json();
}

/**
 * Custom hook to listen to the SSE stream.
 * Uses addEventListener for named events (the backend sends "event: new_payment").
 * Automatically reconnects on drop.
 */
export function useSSE(endpoint: string = `${API_BASE}/events`) {
  const [lastEventId, setLastEventId] = useState<string | null>(null);

  useEffect(() => {
    let eventSource: EventSource;
    let retryTimeout: ReturnType<typeof setTimeout>;

    const connect = () => {
      eventSource = new EventSource(endpoint);
      eventSource.onopen = () => setLastEventId('connected-' + Date.now());
      
      // The backend broadcasts named events: "event: new_payment\ndata: ...\n\n"
      // EventSource.onmessage only fires for UNNAMED events.
      // Named events require addEventListener with the event name.
      eventSource.addEventListener("new_payment", (e: MessageEvent) => {
        try {
          const data = JSON.parse(e.data);
          if (data.tx_id) {
            setLastEventId(data.tx_id + '-' + Date.now());
          }
        } catch (err) {
          console.error("Failed to parse SSE message", err);
        }
      });

      eventSource.onerror = () => {
        eventSource.close();
        retryTimeout = setTimeout(connect, 3000);
      };
    };

    connect();

    return () => {
      clearTimeout(retryTimeout);
      if (eventSource) eventSource.close();
    };
  }, [endpoint]);

  return lastEventId;
}

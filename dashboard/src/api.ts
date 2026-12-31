export interface PaymentDecision {
  id: number;
  tx_id: string;
  payment_id: string | null;
  timestamp: string;
  amount: number | null;
  action: string;
  action_status: 'SUCCESS' | 'FAILED' | 'SKIPPED' | 'PENDING' | 'UNKNOWN' | 'REVIEW_REQUIRED' | null;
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
  window_size: number;
  window_seconds: number;
  minimum_sample: number;
  hold_rate_threshold: number;
  reason?: string;
  decisions_last_minute: number;
  max_decisions_per_minute: number | null;
}

export type DashboardMode = 'payments' | 'demo';

export interface DashboardSnapshot {
  payments: PaymentDecision[];
  logs: AuditRecord[];
  stats: CostStats;
  breaker: BreakerStatus;
  gateway: 'simulation' | 'mock' | 'razorpay';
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
    signal: AbortSignal.timeout(20_000),
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (response.status === 401) throw new Error('Sign in again to check this payment.');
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

export async function fetchDashboard(mode: DashboardMode, signal: AbortSignal): Promise<DashboardSnapshot> {
  const route = mode === 'demo' ? 'demo' : 'snapshot';
  const res = await fetch(`${API_BASE}/${route}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(20_000)]),
    cache: 'no-store',
  });
  if (!res.ok) throw new Error('Failed to fetch dashboard');
  return res.json();
}

export function subscribeToPayments(refresh: () => void, onConnection: (live: boolean) => void) {
  const events = new EventSource(`${API_BASE}/events`);
  events.onopen = () => {
    onConnection(true);
    // Refetch missed events on every reconnect.
    refresh();
  };
  events.addEventListener('new_payment', refresh);
  events.onerror = () => onConnection(false);
  return () => events.close();
}

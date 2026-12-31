import { useEffect, useState } from 'react';
import './App.css';
import { fetchDashboard, subscribeToPayments } from './api';
import type { DashboardMode, DashboardSnapshot } from './api';
import { CostCounter } from './components/CostCounter';
import { PaymentTable } from './components/PaymentTable';
import { AuditLog } from './components/AuditLog';
import { CircuitBreakerPanel } from './components/CircuitBreakerPanel';
import { PaymentPrediction } from './components/PaymentPrediction';
import { Shield } from 'lucide-react';

function DashboardActivity({ mode }: { mode: DashboardMode }) {
  const [snapshot, setSnapshot] = useState<DashboardSnapshot | null>(null);
  const [error, setError] = useState(false);
  const [connected, setConnected] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let inFlight = false;
    let queued = false;

    // Coalesce bursts without repeatedly aborting the request that is about to finish.
    async function refresh() {
      if (controller.signal.aborted) return;
      if (inFlight) {
        queued = true;
        return;
      }
      inFlight = true;
      try {
        const data = await fetchDashboard(mode, controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot(data);
        setUpdatedAt(new Date());
        setError(false);
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        inFlight = false;
        if (queued) {
          queued = false;
          void refresh();
        }
      }
    }

    void refresh();
    if (mode === 'demo') return () => controller.abort();

    // Time-based statistics expire even when no payment arrives.
    const timer = window.setInterval(refresh, 30_000);
    window.addEventListener('online', refresh);
    const unsubscribe = typeof EventSource === 'undefined'
      ? undefined
      : subscribeToPayments(refresh, setConnected);
    return () => {
      controller.abort();
      unsubscribe?.();
      window.clearInterval(timer);
      window.removeEventListener('online', refresh);
    };
  }, [mode, attempt]);

  const retry = error && (
    <div className="dashboard-retry" role="alert">
      {snapshot ? 'Refresh failed. Showing the last saved view.' : 'Could not load payment activity.'}
      <button type="button" className="prediction-submit prediction-submit-secondary"
        onClick={() => { setError(false); setAttempt(value => value + 1); }}>
        Retry
      </button>
    </div>
  );

  if (!snapshot) {
    return retry || <p className="dashboard-message" role="status">Loading payment activity…</p>;
  }

  const { gateway, stats, breaker, payments, logs } = snapshot;
  return (
    <>
      <div className="dashboard-mode-note">
        {gateway === 'simulation' && (
          <><span className="badge info">Demo data</span> Example payments in an isolated ledger.</>
        )}
        {gateway === 'mock' && (
          <><span className="badge warning">Mock gateway</span> Payment records received by this server.</>
        )}
        {gateway === 'razorpay' && (
          <><span className="badge success">Razorpay gateway</span> Payment records received by this server.</>
        )}
        {mode === 'payments' && (
          <span className="dashboard-sync text-xs">
            {connected && !error ? 'Live updates' : 'Polling every 30s'} · Updated {updatedAt?.toLocaleTimeString()}
          </span>
        )}
      </div>
      {retry}
      <section className="stats-row">
        <CostCounter stats={stats} demo={mode === 'demo'} />
        <CircuitBreakerPanel status={breaker} />
      </section>
      <section className="main-grid">
        <PaymentTable payments={payments} />
        <AuditLog logs={logs} />
      </section>
    </>
  );
}

function App() {
  const [mode, setMode] = useState<DashboardMode>(
    () => new URLSearchParams(window.location.search).get('mode') === 'demo' ? 'demo' : 'payments',
  );

  function selectMode(nextMode: DashboardMode) {
    const url = new URL(window.location.href);
    if (nextMode === 'demo') {
      url.searchParams.set('mode', 'demo');
    } else {
      url.searchParams.delete('mode');
    }
    window.history.replaceState(null, '', url);
    setMode(nextMode);
  }

  return (
    <>
      <header className="app-header">
        <div className="app-header-inner">
          <div className="app-brand">
            <span className="app-brand-icon"><Shield size={22} aria-hidden /></span>
            <div>
              <h1>AegisPay</h1>
              <p>Payment risk dashboard</p>
            </div>
          </div>
          <div className="dashboard-mode-switch" role="group" aria-label="Dashboard view">
            <button type="button" aria-pressed={mode === 'payments'} onClick={() => selectMode('payments')}>Payments</button>
            <button type="button" aria-pressed={mode === 'demo'} onClick={() => selectMode('demo')}>Demo</button>
          </div>
        </div>
      </header>

      <main className="container">
        <PaymentPrediction />
        <DashboardActivity key={mode} mode={mode} />
      </main>
    </>
  );
}

export default App;

import { useEffect, useState } from 'react';
import './App.css';
import { fetchDashboard, useSSE } from './api';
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
  const lastEventId = useSSE(mode === 'payments');

  useEffect(() => {
    const controller = new AbortController();
    fetchDashboard(mode, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setSnapshot(data);
        setError(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError(true);
      });
    return () => controller.abort();
  }, [mode, lastEventId]);

  if (!snapshot) {
    return error
      ? <p className="dashboard-message" role="alert">Could not load payment activity. Try refreshing.</p>
      : <p className="dashboard-message" role="status">Loading payment activity…</p>;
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
      </div>
      {error && <p className="text-sm text-muted" role="alert">Could not refresh payment activity.</p>}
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

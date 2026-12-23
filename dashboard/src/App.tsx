import { useEffect, useState } from 'react';
import './App.css';
import { fetchPayments, fetchAuditLog, fetchStats, useSSE } from './api';
import type { PaymentDecision, AuditRecord, CostStats } from './api';
import { CostCounter } from './components/CostCounter';
import { PaymentTable } from './components/PaymentTable';
import { AuditLog } from './components/AuditLog';
import { CircuitBreakerPanel } from './components/CircuitBreakerPanel';
import { PaymentPrediction } from './components/PaymentPrediction';
import { Shield, Activity } from 'lucide-react';

function App() {
  const [payments, setPayments] = useState<PaymentDecision[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditRecord[]>([]);
  const [stats, setStats] = useState<CostStats | null>(null);
  const [isLive, setIsLive] = useState(false);

  const lastEventId = useSSE();

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;

    async function loadData() {
      try {
        const [pData, aData, sData] = await Promise.all([
          fetchPayments(signal),
          fetchAuditLog(signal),
          fetchStats(signal),
        ]);
        if (signal.aborted) return;
        setPayments(pData);
        setAuditLogs(aData);
        setStats(sData);
        setIsLive(true);
      } catch (err) {
        if (signal.aborted) return;
        console.error('Failed to fetch dashboard data:', err);
        setIsLive(false);
      }
    }

    void loadData();
    return () => controller.abort();
  }, [lastEventId]);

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
          <span className={`badge ${isLive ? 'success' : 'danger'}`} role="status">
            {isLive && <Activity size={12} aria-hidden />}
            {isLive ? 'LIVE' : 'OFFLINE'}
          </span>
        </div>
      </header>

      <main className="container">
        <PaymentPrediction />
        {/* Stats + Circuit Breaker row */}
        <section className="stats-row animate-slide-up" style={{ animationDelay: '60ms' }}>
          <CostCounter stats={stats} />
          <CircuitBreakerPanel refreshKey={lastEventId} />
        </section>

        {/* Main Grid: Table + Audit Log */}
        <section className="main-grid animate-slide-up" style={{ animationDelay: '120ms' }}>
          <PaymentTable payments={payments} />
          <AuditLog logs={auditLogs} />
        </section>
      </main>
    </>
  );
}

export default App;

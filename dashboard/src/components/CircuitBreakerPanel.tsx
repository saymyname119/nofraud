/**
 * CircuitBreakerPanel.tsx — Dashboard status card for the circuit breaker.
 *
 * Shows OPEN/CLOSED state, current hold rate, and a visual indicator.
 */
import { Zap, ZapOff } from 'lucide-react';
import type { BreakerStatus } from '../api';

interface Props {
  status: BreakerStatus;
}

export function CircuitBreakerPanel({ status }: Props) {
  const isOpen = status.state === 'OPEN';

  return (
    <div
      className="glass-panel breaker-panel"
      style={{
        padding: '1.25rem',
        borderColor: isOpen ? 'rgba(245, 158, 11, 0.4)' : 'var(--panel-border)',
      }}
    >
      <div className="flex items-center justify-between" style={{ marginBottom: '0.75rem' }}>
        <div className="flex items-center gap-2">
          {isOpen ? (
            <div
              className="animate-pulse"
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                width: 32, height: 32, borderRadius: 'var(--radius-sm)',
                background: 'var(--status-warning-bg)', border: '1px solid rgba(245,158,11,0.3)',
              }}
            >
              <ZapOff size={18} style={{ color: 'var(--status-warning)' }} />
            </div>
          ) : (
            <div
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                width: 32, height: 32, borderRadius: 'var(--radius-sm)',
                background: 'var(--status-success-bg)', border: '1px solid rgba(16,185,129,0.3)',
              }}
            >
              <Zap size={18} style={{ color: 'var(--status-success)' }} />
            </div>
          )}
          <div>
            <div className="text-sm font-semibold" style={{ letterSpacing: '0.02em' }}>
              Circuit Breaker
            </div>
            <div className="text-xs text-muted">{isOpen ? 'Manual review' : 'ML scoring enabled'}</div>
          </div>
        </div>

        <span className={`badge ${isOpen ? 'warning' : 'success'}`}>
          {status.state}
        </span>
      </div>

      {/* Hold rate bar */}
      <div>
        <div className="flex justify-between text-xs" style={{ marginBottom: '0.35rem' }}>
          <span className="text-muted">Hold rate</span>
          <span className="font-semibold" style={{ fontFamily: "'Inter', monospace" }}>
            {(status.hold_rate * 100).toFixed(1)}%
          </span>
        </div>
        <div
          style={{
            width: '100%', height: 6, borderRadius: 3,
            background: 'rgba(26,25,24,0.08)', overflow: 'hidden',
          }}
        >
          <div
            style={{
              height: '100%', borderRadius: 3,
              width: `${Math.min(status.hold_rate * 100, 100)}%`,
              background: isOpen ? 'var(--status-warning)' : 'var(--status-success)',
              transition: 'width 0.6s ease, background 0.4s ease',
            }}
          />
        </div>
      </div>
      {isOpen && <p role="status" className="breaker-warning">{status.reason || 'Scoring paused'}</p>}
      {status.hold_rate_threshold != null && (
        <div className="breaker-limits text-xs text-muted">
          <p>{status.window_size} scored in {status.window_seconds % 60 === 0
            ? `${status.window_seconds / 60} min` : `${status.window_seconds}s`}</p>
          <p>Opens above {status.hold_rate_threshold.toLocaleString('en-IN', { style: 'percent', maximumFractionDigits: 2 })} holds
            {' '}once {status.minimum_sample} decisions are scored.</p>
          {status.max_decisions_per_minute != null && (
            <p>Last minute · {status.decisions_last_minute} requests to scoring or review.
              {' '}Opens at {status.max_decisions_per_minute} requests per minute.</p>
          )}
        </div>
      )}
    </div>
  );
}

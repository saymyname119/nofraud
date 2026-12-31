import { Fragment, useState } from 'react';
import type { PaymentDecision } from '../api';
import { Clock, IndianRupee, ChevronDown, ChevronUp } from 'lucide-react';
import { formatRisk, reasonLabel } from '../paymentDisplay';
import { RiskGauge } from './RiskGauge';
import { LayerVerdicts } from './LayerVerdicts';

interface Props {
  payments: PaymentDecision[];
}

function executionLabel(payment: PaymentDecision) {
  switch (payment.action_status) {
    case 'SUCCESS': return payment.action === 'HOLD' ? 'No capture' : 'Completed';
    case 'FAILED': return 'Failed';
    case 'UNKNOWN': return 'Outcome unknown';
    case 'REVIEW_REQUIRED': return 'Review required';
    case 'PENDING': return 'Pending';
    case 'SKIPPED': return 'Skipped';
    default: return 'Unrecorded';
  }
}

export function PaymentTable({ payments }: Props) {
  const [expandedTxId, setExpandedTxId] = useState<string | null>(null);

  if (payments.length === 0) {
    return (
      <div className="glass-panel" style={{ padding: '3rem', textAlign: 'center' }}>
        <p className="text-muted">No transactions yet. Send a webhook to see live activity.</p>
      </div>
    );
  }

  const getActionBadgeClass = (action: string) => {
    switch (action) {
      case 'CAPTURE': return 'success';
      case 'HOLD': return 'warning';
      case 'VERIFY': return 'info';
      case 'PASS (shadow)': return 'neutral';
      default: return 'neutral';
    }
  };

  const toggleRow = (txId: string) => {
    setExpandedTxId((prev) => (prev === txId ? null : txId));
  };

  return (
    <div className="glass-panel" style={{ overflow: 'hidden' }}>
      <div className="header flex items-center justify-between" style={{ padding: '1.5rem', marginBottom: 0, borderBottom: '1px solid var(--panel-border)' }}>
        <h3 className="text-lg font-semibold flex items-center gap-2">
          <Clock size={20} className="text-secondary" />
          Recent Transactions
        </h3>
      </div>
      
      <div className="payment-table-container">
        <table className="payment-table">
          <thead>
            <tr style={{ backgroundColor: 'transparent', borderBottom: '1px solid var(--ant-border-mid)', color: 'var(--text-muted)', fontSize: '0.75rem', textTransform: 'uppercase', letterSpacing: '0.05em' }}>
              <th className="payment-toggle-cell" scope="col" aria-label="Transaction details" />
              <th scope="col">Time</th>
              <th scope="col">Amount</th>
              <th scope="col">Decision</th>
              <th scope="col" className="hide-mobile">Est. risk</th>
              <th scope="col" className="hide-mobile">Reasons</th>
            </tr>
          </thead>
          <tbody>
            {payments.map((p) => {
              const isExpanded = expandedTxId === p.tx_id;
              const detailId = `payment-details-${p.id}`;
              // Legacy API responses used naive UTC timestamps and 0/1 on policy-only decisions.
              const timestamp = new Date(/(?:[zZ]|[+-]\d\d:\d\d)$/.test(p.timestamp) ? p.timestamp : p.timestamp + 'Z');
              const skipped = ['SKIP', 'BYPASSED'].includes(p.layer_verdicts.ml);
              const score = skipped ? null : p.p_fraud;
              const outcome = executionLabel(p);
              return (
                <Fragment key={p.tx_id}>
                  <tr 
                    className="animate-slide-up payment-row"
                    style={{ 
                      borderTop: '1px solid var(--panel-border)',
                      cursor: 'pointer',
                    }}
                    onClick={() => toggleRow(p.tx_id)}
                  >
                    <td className="payment-toggle-cell">
                      <button
                        type="button"
                        className="payment-toggle"
                        aria-label={`Transaction details for ${p.payment_id ?? p.tx_id}`}
                        aria-expanded={isExpanded}
                        aria-controls={isExpanded ? detailId : undefined}
                        onClick={(event) => {
                          event.stopPropagation();
                          toggleRow(p.tx_id);
                        }}
                      >
                        {isExpanded ? <ChevronUp size={16} aria-hidden /> : <ChevronDown size={16} aria-hidden />}
                      </button>
                    </td>
                    <td className="payment-time">
                      <time dateTime={p.timestamp} title={timestamp.toLocaleString()}>
                        {timestamp.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                      </time>
                    </td>
                    <td className="payment-amount">
                      {p.amount === null ? '—' : `₹${p.amount.toLocaleString('en-IN')}`}
                    </td>
                    <td>
                      <span className={`badge ${getActionBadgeClass(p.action)}`}>
                        {p.action === 'PASS (shadow)' ? 'Shadow' : p.action}
                      </span>
                      <span className="payment-outcome text-xs" data-status={p.action_status}>{outcome}</span>
                    </td>
                    <td className="hide-mobile">
                      {score !== null ? (
                        <div className="flex items-center gap-2">
                          <div 
                            style={{
                              width: '40px', 
                              height: '6px', 
                              background: 'rgba(26,25,24,0.1)',
                              borderRadius: '3px',
                              overflow: 'hidden'
                            }}
                          >
                            <div 
                              style={{
                                height: '100%',
                                width: `${score * 100}%`,
                                background: 'var(--status-info)'
                              }}
                            />
                          </div>
                          <span className="text-xs font-mono">{formatRisk(score)}</span>
                        </div>
                      ) : (
                        <span className="text-xs text-muted">Unscored</span>
                      )}
                    </td>
                    <td className="hide-mobile">
                      <div className="flex gap-2" style={{ flexWrap: 'wrap' }}>
                        {p.reasons.map((r) => (
                          <span key={r} className="badge neutral payment-reason" title={r}>
                            {reasonLabel(r)}
                          </span>
                        ))}
                        {p.reasons.length === 0 && <span className="text-xs text-muted">-</span>}
                      </div>
                    </td>
                  </tr>

                  {/* Expanded detail row */}
                  {isExpanded && (
                    <tr>
                      <td colSpan={6}>
                        <div id={detailId} className="expanded-detail animate-scale-in">
                          <div className="expanded-detail-grid">
                            {/* Risk Gauge */}
                            <div className="expanded-detail-section">
                              <div className="text-xs text-muted uppercase font-semibold" style={{ marginBottom: '0.75rem', letterSpacing: '0.05em' }}>
                                Estimated risk
                              </div>
                              <div className="flex justify-center">
                                {score === null ? (
                                  <span className="text-muted text-sm">{skipped ? 'Model bypassed' : 'Unavailable'}</span>
                                ) : (
                                  <RiskGauge value={score} size={140} label="p(fraud)" />
                                )}
                              </div>
                            </div>

                            {/* Layer Verdicts */}
                            <div className="expanded-detail-section">
                              <div className="text-xs text-muted uppercase font-semibold" style={{ marginBottom: '0.75rem', letterSpacing: '0.05em' }}>
                                Decision Pipeline
                              </div>
                              <LayerVerdicts
                                verdicts={p.layer_verdicts}
                                shadowMode={p.shadow_mode}
                              />
                            </div>

                            {/* Transaction Details */}
                            <div className="expanded-detail-section">
                              <div className="text-xs text-muted uppercase font-semibold" style={{ marginBottom: '0.75rem', letterSpacing: '0.05em' }}>
                                Details
                              </div>
                              <div className="flex-col gap-2 text-xs">
                                <div className="payment-detail-field">
                                  <span className="text-muted">Local time</span>
                                  <span>{timestamp.toLocaleString()}</span>
                                </div>
                                {p.shadow_mode && p.layer_verdicts.intended_action && (
                                  <div className="payment-detail-field">
                                    <span className="text-muted">Intended decision</span>
                                    <span>{p.layer_verdicts.intended_action}</span>
                                  </div>
                                )}
                                <div className="payment-detail-field">
                                  <span className="text-muted">Execution</span>
                                  <span className="payment-outcome" data-status={p.action_status}>{outcome}</span>
                                </div>
                                {p.layer_verdicts.history_source && (
                                  <div className="payment-detail-field">
                                    <span className="text-muted">History source</span>
                                    <span>{p.layer_verdicts.history_source === 'redis' ? 'Redis + SQL' : 'SQL'}</span>
                                  </div>
                                )}
                                <div className="payment-detail-field">
                                  <span className="text-muted">TX ID</span>
                                  <span className="font-mono text-secondary" title={p.tx_id}>
                                    {p.tx_id}
                                  </span>
                                </div>
                                <div className="payment-detail-field">
                                  <span className="text-muted">Payment ID</span>
                                  <span className="font-mono text-secondary">
                                    {p.payment_id ?? '—'}
                                  </span>
                                </div>
                                <div className="payment-detail-field">
                                  <span className="text-muted">Amount</span>
                                  <span className="font-semibold flex items-center">
                                    <IndianRupee size={12} />
                                    {p.amount?.toLocaleString('en-IN') ?? '-'}
                                  </span>
                                </div>
                                <div className="payment-detail-field">
                                  <span className="text-muted">Shadow Mode</span>
                                  <span className={`badge ${p.shadow_mode ? 'warning' : 'neutral'}`} style={{ fontSize: '0.6rem' }}>
                                    {p.shadow_mode ? 'ON' : 'OFF'}
                                  </span>
                                </div>
                                {/* Reasons shown here for mobile (hidden in table on small screens) */}
                                <div className="show-mobile-only" style={{ marginTop: '0.5rem' }}>
                                  <span className="text-muted" style={{ display: 'block', marginBottom: '0.35rem' }}>Reasons</span>
                                  <div className="flex gap-2" style={{ flexWrap: 'wrap' }}>
                                    {p.reasons.map((r) => (
                                      <span key={r} className="badge neutral payment-reason" title={r}>{reasonLabel(r)}</span>
                                    ))}
                                    {p.reasons.length === 0 && <span className="text-muted">—</span>}
                                  </div>
                                </div>
                              </div>
                            </div>
                          </div>
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

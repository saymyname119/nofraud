import type { CostStats } from '../api';
import { IndianRupee, ShieldCheck } from 'lucide-react';

interface Props {
  stats: CostStats | null;
}

const actions = [
  { key: 'CAPTURE', label: 'Capture', color: 'var(--status-success)' },
  { key: 'VERIFY', label: 'Verify', color: 'var(--status-info)' },
  { key: 'HOLD', label: 'Hold', color: 'var(--status-warning)' },
  { key: 'PASS (shadow)', label: 'Shadow pass', color: 'var(--text-muted)' },
] as const;

export function CostCounter({ stats }: Props) {
  if (!stats) {
    return (
      <div className="glass-panel" style={{ padding: '2rem', textAlign: 'center' }}>
        <p className="text-muted animate-pulse">Loading stats...</p>
      </div>
    );
  }

  const breakdown = actions.map((action) => ({
    ...action,
    count: stats.action_breakdown[action.key],
  }));
  const total = breakdown.reduce((sum, action) => sum + action.count, 0);

  return (
    <div className="glass-panel" style={{ padding: '2rem' }}>
      <div className="flex justify-between items-center gap-2 header" style={{ borderBottom: '1px solid var(--ant-border-mid)', paddingBottom: '1rem', marginBottom: '1.5rem' }}>
        <h2 className="text-xl font-semibold flex items-center gap-2" style={{ fontFamily: 'var(--font-serif)', fontStyle: 'italic', fontWeight: 400 }}>
          <ShieldCheck size={24} style={{ color: 'var(--status-info)' }} />
          Payment activity
        </h2>
        <span className="badge neutral">Last {stats.period}</span>
      </div>

      <div className="cost-stats-grid">
        <div className="flex-col gap-2">
          <span className="text-muted text-sm uppercase font-semibold tracking-wider">Hold decision volume</span>
          <div className="flex items-center gap-2 text-4xl font-bold text-gradient">
            <IndianRupee size={32} />
            {stats.held_volume.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
          </div>
          <span className="text-xs text-secondary">Across {stats.action_breakdown.HOLD} hold decisions</span>
        </div>

        <div className="flex-col gap-2">
          <span className="text-muted text-sm uppercase font-semibold tracking-wider">Verify decisions</span>
          <div className="text-4xl font-bold" style={{ color: 'var(--status-info)' }}>
            {stats.action_breakdown.VERIFY.toLocaleString('en-IN')}
          </div>
        </div>

        <div className="flex-col gap-2">
          <span className="text-muted text-sm uppercase font-semibold tracking-wider">Total decision volume</span>
          <div className="flex items-center gap-2 text-2xl font-semibold">
            <IndianRupee size={24} />
            {stats.total_volume.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
          </div>
          <span className="text-xs text-secondary">Across {stats.total_decisions} decisions</span>
        </div>
      </div>

      {total > 0 && (
        <div style={{ marginTop: '1.5rem' }}>
          <div className="flex justify-between text-xs" style={{ marginBottom: '0.5rem' }}>
            <span className="text-muted uppercase font-semibold tracking-wider">Decision breakdown</span>
            <span className="text-secondary">{total} decisions</span>
          </div>
          <div className="action-bar-container">
            {breakdown.filter(({ count }) => count > 0).map(({ key, label, color, count }) => (
              <div
                key={key}
                className="action-bar-segment"
                style={{ width: (count / total) * 100 + '%', background: color }}
                title={label + ' (' + count + ')'}
              />
            ))}
          </div>
          <div className="flex gap-4" style={{ marginTop: '0.5rem', flexWrap: 'wrap' }}>
            {breakdown.filter(({ key, count }) => key !== 'PASS (shadow)' || count > 0).map(({ key, label, color, count }) => (
              <div className="flex items-center gap-2 text-xs" key={key}>
                <div style={{ width: 8, height: 8, borderRadius: 2, background: color }} />
                <span className="text-secondary">{label} ({count})</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

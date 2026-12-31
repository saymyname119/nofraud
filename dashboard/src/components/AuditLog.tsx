import type { AuditRecord } from '../api';
import { Link, Database } from 'lucide-react';

interface Props {
  logs: AuditRecord[];
}

export function AuditLog({ logs }: Props) {
  const failures = logs.filter(log => !log.hash_valid).length;
  if (logs.length === 0) {
    return (
      <div className="glass-panel audit-empty">
        <Database size={28} aria-hidden />
        <p className="text-sm">The audit chain is empty.</p>
      </div>
    );
  }

  return (
    <section className="glass-panel audit-panel" aria-labelledby="audit-heading">
      <div className="audit-header">
        <h2 id="audit-heading" className="flex items-center gap-2">
          <Link size={20} aria-hidden />
          Audit hash chain
        </h2>
        {failures ? (
          <p className="audit-warning text-sm" role="alert">
            {failures} of the latest {logs.length} records failed verification.
          </p>
        ) : (
          <p className="text-muted text-sm">Latest {logs.length} records verified</p>
        )}
      </div>
      <div className="audit-records">
        {logs.slice().reverse().map((log) => (
          <details key={log.id} className="audit-record" data-valid={log.hash_valid}>
            <summary>
              <span className="font-semibold">{log.record_type.replaceAll('_', ' ')}</span>
              <span className="text-muted font-mono"> #{log.id}</span>
              {!log.hash_valid && <span className="audit-warning"> · Verification failed</span>}
              <span className="audit-transaction font-mono">{log.tx_id}</span>
              <span className="audit-digest text-muted font-mono">
                Hash {log.record_hash.slice(0, 16)}…
              </span>
            </summary>
            <dl className="audit-fields">
              <dt>Record hash</dt><dd>{log.record_hash}</dd>
              <dt>Previous hash</dt><dd>{log.previous_log_hash}</dd>
              <dt>Local time</dt><dd>{new Date(log.timestamp).toLocaleString()}</dd>
            </dl>
          </details>
        ))}
      </div>
    </section>
  );
}

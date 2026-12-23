import React from 'react';
import { useBackupStatus } from './LatestBackupCard';
import { utcTime, result, size } from '../utils/backupFormat';

/**
 * NodeDetails — #199
 * Everything the heartbeat reports for one node, in a side panel: status and
 * reasons, times, thresholds, replication lag (replicas), queue backlog,
 * Status-Server, on the primary the latest full backup, and the backups the
 * node takes itself (#335). Read-only.
 */
const Row = ({ id, label, children }) => (
    <div className="py-2 grid grid-cols-5 gap-2">
        <dt className="col-span-2 text-xs font-medium text-slate-500 uppercase">{label}</dt>
        <dd data-testid={`detail-${id}`} className="col-span-3 text-sm text-slate-800">
            {children}
        </dd>
    </div>
);

const PrimaryBackup = () => {
    const { data } = useBackupStatus();
    if (!data) return null;
    const full = data.full;
    return (
        <Row id="backup" label="Latest backup">
            {full ? `${result(full)}, finished ${utcTime(full.finished_at || full.last_attempt)}` : 'No full backup recorded'}
        </Row>
    );
};

const NodeDetails = ({ node, thresholds, statusLabel, onClose }) => {
    const isPrimary = node.node_role === 'primary';
    const since = node.received_at
        ? `${Math.max(0, Math.round((Date.now() - new Date(node.received_at).getTime()) / 1000))} s`
        : '—';
    const titleId = `node-details-${node.node_name}`;

    return (
        <div className="fixed inset-0 z-40 flex justify-end bg-black/30" onClick={onClose}>
            <aside
                role="dialog"
                aria-modal="true"
                aria-labelledby={titleId}
                className="h-full w-full max-w-md bg-white shadow-xl p-6 overflow-y-auto"
                onClick={(e) => e.stopPropagation()}
            >
                <div className="flex items-start justify-between">
                    <h3 id={titleId} className="text-xl font-semibold text-slate-800">
                        Node {node.node_name}
                    </h3>
                    <button
                        type="button"
                        onClick={onClose}
                        className="text-sm text-slate-500 hover:text-slate-800"
                    >
                        Close
                    </button>
                </div>
                <dl className="mt-4 divide-y divide-slate-100">
                    <Row id="role" label="Role">{node.node_role}</Row>
                    <Row id="version" label="Version">{node.version || '—'}</Row>
                    <Row id="status" label="Status">
                        {statusLabel}
                        {node.reasons?.length > 0 && (
                            <ul className="mt-1 text-xs text-slate-500 list-disc list-inside">
                                {node.reasons.map((r) => (
                                    <li key={r}>{r}</li>
                                ))}
                            </ul>
                        )}
                    </Row>
                    <Row id="first-seen" label="First seen">{utcTime(node.first_seen_at)}</Row>
                    <Row id="sent" label="Last heartbeat sent">{utcTime(node.sent_at)}</Row>
                    <Row id="received" label="Last heartbeat received">{utcTime(node.received_at)}</Row>
                    <Row id="since" label="Since last heartbeat">{since}</Row>
                    <Row id="stale" label="Unreachable after (NODE_STALE_SECONDS)">{`${thresholds.stale_seconds} s`}</Row>
                    <Row id="lag" label="Replication lag">
                        {isPrimary || node.replication_lag_seconds == null
                            ? 'n/a'
                            : `${node.replication_lag_seconds} s (warn above ${thresholds.lag_warn_seconds} s)`}
                    </Row>
                    <Row id="backlog" label="Write queue backlog">
                        {node.queue_backlog == null ? '—' : `${node.queue_backlog} (warn above ${thresholds.backlog_warn})`}
                    </Row>
                    <Row id="status-server" label="Status-Server">{node.status_server}</Row>
                    {!isPrimary && (
                        <Row id="update-report" label="Update agent report">
                            {node.update_report
                                ? `#${node.update_report.order_id} ${node.update_report.state}`
                                : '—'}
                        </Row>
                    )}
                    {isPrimary && <PrimaryBackup />}
                    {!isPrimary && node.backup && (
                        <Row id="backup" label="Latest backup">{utcTime(node.backup.last_full_at)}</Row>
                    )}
                    {node.backup && (
                        <>
                            <Row id="binlogs" label="Last binlog copy">{utcTime(node.backup.last_binlog_at)}</Row>
                            <Row id="backup-free" label="Free space for backups">{size(node.backup.free_bytes)}</Row>
                        </>
                    )}
                </dl>
            </aside>
        </div>
    );
};

export default NodeDetails;

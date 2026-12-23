import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import dayjs from 'dayjs';
import relativeTime from 'dayjs/plugin/relativeTime';
import api from '../api';
import { parseServerTime } from '../utils/serverTime';
import { size } from '../utils/backupFormat';
import LatestBackupCard from '../components/LatestBackupCard';
import ServerFilesCard from '../components/ServerFilesCard';
import NodeDetails from '../components/NodeDetails';
import UpdateOrderModal from '../components/UpdateOrderModal';
import { useAuth } from '../context/AuthContext';

dayjs.extend(relativeTime);

// Read-only view of the HA nodes (#158). Nodes appear after their first heartbeat.
// #199: latest backup card and a details panel per node (click its name).
// #249: version per node; a node on another version than the primary is
// degraded, with the reason from the API.
// #251: update state per replica; a superadmin authorizes updating one replica
// to the primary's release (password-confirmed) or cancels a pending order.
// The server enforces every rule; the page only shows its answer.
// #335: last backup of each node that takes them, with its alerts.
const STATUS = {
    green: { label: 'Healthy', dot: '#16A34A', fg: 'text-green-700' },
    yellow: { label: 'Degraded', dot: '#D97706', fg: 'text-amber-700' },
    red: { label: 'Unreachable', dot: '#DC2626', fg: 'text-red-700' },
};

const TH = 'px-3 py-3 text-left text-xs font-medium text-gray-500 uppercase';

const UPDATE_TONE = {
    'up to date': 'text-green-700',
    'update available': 'text-indigo-700',
    updating: 'text-indigo-700',
    updated: 'text-green-700',
    'rolled back': 'text-amber-700',
    failed: 'text-red-700',
    expired: 'text-slate-600',
    cancelled: 'text-slate-600',
};

// "3 h 12 min", "45 min", "less than 1 min".
const duration = (seconds) => {
    const minutes = Math.floor(seconds / 60);
    if (minutes < 1) return 'less than 1 min';
    const h = Math.floor(minutes / 60);
    return h > 0 ? `${h} h ${minutes % 60} min` : `${minutes} min`;
};

const when = (value) => (value ? parseServerTime(value) : null);

const NodesPage = () => {
    const [selected, setSelected] = useState(null);
    const [modal, setModal] = useState(null); // { mode, node, offer?, orderId? }
    const canUpdate = useAuth()?.role === 'superadmin';
    const { data, isLoading, isError } = useQuery({
        queryKey: ['nodes'],
        queryFn: () => api.get('/nodes').then((r) => r.data),
        refetchInterval: 30000, // Poll every 30s
    });

    if (isLoading) return <div>Loading...</div>;

    if (isError) {
        return (
            <div role="alert" className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
                Could not load nodes.
            </div>
        );
    }

    const nodes = data?.nodes ?? [];
    const primary = data?.primary_health;
    // Looked up on every poll so the open panel shows fresh values.
    const current = nodes.find((n) => n.node_name === selected);

    return (
        <div className="space-y-6">
            <h2 className="text-2xl font-bold text-slate-800">Nodes</h2>

            <LatestBackupCard />
            <ServerFilesCard />

            {nodes.length === 0 ? (
                <div className="text-center py-20 bg-white rounded-lg border border-dashed border-slate-300">
                    <p className="text-slate-500">No nodes have reported yet.</p>
                    <p className="text-slate-400 text-sm mt-1">
                        Nodes appear here after their first heartbeat.
                    </p>
                </div>
            ) : (
                <div className="bg-white rounded-lg shadow overflow-x-auto">
                    <table className="min-w-full divide-y divide-gray-200">
                        <thead className="bg-gray-50">
                            <tr>
                                <th className={TH}>Status</th>
                                <th className={TH}>Node</th>
                                <th className={TH}>Role</th>
                                <th className={TH}>Version</th>
                                <th className={TH}>Update</th>
                                <th className={TH}>Last heartbeat</th>
                                <th className={TH}>Replication lag</th>
                                <th className={TH}>Queue backlog</th>
                                <th className={TH}>Status-Server</th>
                                <th className={TH}>Backup</th>
                                <th className={TH}>First seen</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-gray-200">
                            {nodes.map((n) => {
                                const tone = STATUS[n.status] || STATUS.red;
                                const sent = when(n.sent_at);
                                const first = when(n.first_seen_at);
                                return (
                                    <tr key={n.node_name} data-testid="node-row">
                                        <td className="px-3 py-4 whitespace-nowrap align-top">
                                            <span
                                                data-testid="node-status"
                                                data-status={n.status}
                                                className={`inline-flex items-center gap-2 text-sm font-medium ${tone.fg}`}
                                            >
                                                <span
                                                    aria-hidden="true"
                                                    className="inline-block w-2.5 h-2.5 rounded-full"
                                                    style={{ backgroundColor: tone.dot }}
                                                />
                                                {tone.label}
                                            </span>
                                            {n.reasons?.length > 0 && (
                                                <ul data-testid="node-reasons" className="mt-1 text-xs text-slate-500 list-disc list-inside">
                                                    {n.reasons.map((r) => (
                                                        <li key={r}>{r}</li>
                                                    ))}
                                                </ul>
                                            )}
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap font-medium text-gray-900 align-top">
                                            <button
                                                type="button"
                                                aria-label={`Details for ${n.node_name}`}
                                                onClick={() => setSelected(n.node_name)}
                                                className="text-indigo-700 hover:underline"
                                            >
                                                {n.node_name}
                                            </button>
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap text-gray-700 align-top">{n.node_role}</td>
                                        <td data-testid="node-version" className="px-3 py-4 whitespace-nowrap text-gray-700 align-top">
                                            {n.version || '—'}
                                        </td>
                                        <td className="px-3 py-4 text-sm text-gray-700 align-top">
                                            {n.update && (
                                                <div className="space-y-1">
                                                    <div
                                                        data-testid="node-update-state"
                                                        className={`font-medium ${UPDATE_TONE[n.update.state] || 'text-slate-600'}`}
                                                    >
                                                        {n.update.state}
                                                        {n.update.target_version && n.update.state !== 'up to date' && (
                                                            <span className="font-normal text-slate-500"> (v{n.update.target_version})</span>
                                                        )}
                                                    </div>
                                                    {n.update.order_id && (
                                                        <div data-testid="update-order" className="text-xs text-slate-500">
                                                            authorized by {n.update.authorized_by}
                                                            {n.update.authorized_at && ` at ${when(n.update.authorized_at).format('YYYY-MM-DD HH:mm')}`}
                                                        </div>
                                                    )}
                                                    {canUpdate && n.update.offer && (
                                                        <button
                                                            type="button"
                                                            onClick={() => setModal({ mode: 'authorize', node: n, offer: n.update.offer })}
                                                            className="px-3 py-1 text-xs rounded bg-indigo-600 text-white hover:bg-indigo-700"
                                                        >
                                                            {`Update to v${n.update.offer.version}`}
                                                        </button>
                                                    )}
                                                    {canUpdate && n.update.order_state === 'pending' && (
                                                        <button
                                                            type="button"
                                                            onClick={() => setModal({ mode: 'cancel', node: n, orderId: n.update.order_id })}
                                                            className="px-3 py-1 text-xs rounded border border-slate-300 hover:bg-slate-50"
                                                        >
                                                            Cancel update
                                                        </button>
                                                    )}
                                                    {n.update.blocked_reason && (
                                                        <div data-testid="update-blocked" className="text-xs text-slate-500">
                                                            {n.update.blocked_reason}
                                                        </div>
                                                    )}
                                                    {primary?.version &&
                                                        ['update available', 'expired', 'cancelled', 'failed', 'rolled back', 'updated'].includes(n.update.state) &&
                                                        primary.healthy_seconds != null && (
                                                            <div data-testid="primary-healthy" className="text-xs text-slate-500">
                                                                primary healthy on v{primary.version} for {duration(primary.healthy_seconds)}
                                                            </div>
                                                        )}
                                                </div>
                                            )}
                                        </td>
                                        <td
                                            data-testid="node-last-heartbeat"
                                            title={sent ? sent.format('YYYY-MM-DD HH:mm:ss') : undefined}
                                            className="px-3 py-4 whitespace-nowrap text-gray-500 align-top"
                                        >
                                            {sent ? sent.fromNow() : '—'}
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap text-gray-500 align-top">
                                            {n.replication_lag_seconds == null ? '—' : `${n.replication_lag_seconds} s`}
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap text-gray-500 align-top">
                                            {n.queue_backlog == null ? '—' : n.queue_backlog}
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap text-gray-500 align-top">{n.status_server}</td>
                                        <td data-testid="node-backup" className="px-3 py-4 text-sm text-gray-500 align-top">
                                            {n.backup ? (
                                                <>
                                                    <div className={`whitespace-nowrap font-medium ${n.backup.alert ? 'text-amber-700' : 'text-green-700'}`}>
                                                        {n.backup.last_full_at
                                                            ? `${when(n.backup.last_full_at).fromNow()}, ${size(n.backup.last_full_size_bytes)}`
                                                            : 'No backup'}
                                                    </div>
                                                    {n.backup.reasons.length > 0 && (
                                                        <ul className="mt-1 text-xs text-slate-500 list-disc list-inside">
                                                            {n.backup.reasons.map((r) => (
                                                                <li key={r}>{r}</li>
                                                            ))}
                                                        </ul>
                                                    )}
                                                </>
                                            ) : '—'}
                                        </td>
                                        <td className="px-3 py-4 whitespace-nowrap text-gray-500 text-xs align-top">
                                            {first ? first.format('YYYY-MM-DD HH:mm') : '—'}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
            )}

            {modal && (
                <UpdateOrderModal
                    mode={modal.mode}
                    node={modal.node}
                    offer={modal.offer}
                    orderId={modal.orderId}
                    onClose={() => setModal(null)}
                />
            )}

            {current && (
                <NodeDetails
                    node={current}
                    thresholds={data.thresholds}
                    statusLabel={(STATUS[current.status] || STATUS.red).label}
                    onClose={() => setSelected(null)}
                />
            )}
        </div>
    );
};

export default NodesPage;

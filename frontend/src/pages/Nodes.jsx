import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import dayjs from 'dayjs';
import relativeTime from 'dayjs/plugin/relativeTime';
import api from '../api';
import { parseServerTime } from '../utils/serverTime';
import LatestBackupCard from '../components/LatestBackupCard';
import NodeDetails from '../components/NodeDetails';

dayjs.extend(relativeTime);

// Read-only view of the HA nodes (#158). Nodes appear after their first heartbeat.
// #199: latest backup card and a details panel per node (click its name).
// #249: version per node; a node on another version than the primary is
// degraded, with the reason from the API.
const STATUS = {
    green: { label: 'Healthy', dot: '#16A34A', fg: 'text-green-700' },
    yellow: { label: 'Degraded', dot: '#D97706', fg: 'text-amber-700' },
    red: { label: 'Unreachable', dot: '#DC2626', fg: 'text-red-700' },
};

const TH = 'px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase';

const when = (value) => (value ? parseServerTime(value) : null);

const NodesPage = () => {
    const [selected, setSelected] = useState(null);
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
    // Looked up on every poll so the open panel shows fresh values.
    const current = nodes.find((n) => n.node_name === selected);

    return (
        <div className="space-y-6">
            <h2 className="text-2xl font-bold text-slate-800">Nodes</h2>

            <LatestBackupCard />

            {nodes.length === 0 ? (
                <div className="text-center py-20 bg-white rounded-lg border border-dashed border-slate-300">
                    <p className="text-slate-500">No nodes have reported yet.</p>
                    <p className="text-slate-400 text-sm mt-1">
                        Nodes appear here after their first heartbeat.
                    </p>
                </div>
            ) : (
                <div className="bg-white rounded-lg shadow overflow-hidden">
                    <table className="min-w-full divide-y divide-gray-200">
                        <thead className="bg-gray-50">
                            <tr>
                                <th className={TH}>Status</th>
                                <th className={TH}>Node</th>
                                <th className={TH}>Role</th>
                                <th className={TH}>Version</th>
                                <th className={TH}>Last heartbeat</th>
                                <th className={TH}>Replication lag</th>
                                <th className={TH}>Queue backlog</th>
                                <th className={TH}>Status-Server</th>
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
                                        <td className="px-6 py-4 whitespace-nowrap align-top">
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
                                        <td className="px-6 py-4 whitespace-nowrap font-medium text-gray-900 align-top">
                                            <button
                                                type="button"
                                                aria-label={`Details for ${n.node_name}`}
                                                onClick={() => setSelected(n.node_name)}
                                                className="text-indigo-700 hover:underline"
                                            >
                                                {n.node_name}
                                            </button>
                                        </td>
                                        <td className="px-6 py-4 whitespace-nowrap text-gray-700 align-top">{n.node_role}</td>
                                        <td data-testid="node-version" className="px-6 py-4 whitespace-nowrap text-gray-700 align-top">
                                            {n.version || '—'}
                                        </td>
                                        <td
                                            data-testid="node-last-heartbeat"
                                            title={sent ? sent.format('YYYY-MM-DD HH:mm:ss') : undefined}
                                            className="px-6 py-4 whitespace-nowrap text-gray-500 align-top"
                                        >
                                            {sent ? sent.fromNow() : '—'}
                                        </td>
                                        <td className="px-6 py-4 whitespace-nowrap text-gray-500 align-top">
                                            {n.replication_lag_seconds == null ? '—' : `${n.replication_lag_seconds} s`}
                                        </td>
                                        <td className="px-6 py-4 whitespace-nowrap text-gray-500 align-top">
                                            {n.queue_backlog == null ? '—' : n.queue_backlog}
                                        </td>
                                        <td className="px-6 py-4 whitespace-nowrap text-gray-500 align-top">{n.status_server}</td>
                                        <td className="px-6 py-4 whitespace-nowrap text-gray-500 text-xs align-top">
                                            {first ? first.format('YYYY-MM-DD HH:mm') : '—'}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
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

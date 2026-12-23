import { Link } from 'react-router-dom';
import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import relativeTime from 'dayjs/plugin/relativeTime';
import { utcTime } from '../../utils/backupFormat';

dayjs.extend(utc);
dayjs.extend(relativeTime);

const BADGE = {
    ok: 'bg-emerald-100 text-emerald-700',
    failed: 'bg-rose-100 text-rose-700',
    none: 'bg-slate-100 text-slate-600',
};

// Green glow around the whole row, drawn cell by cell: not every browser paints
// a shadow on a table row. The first and last cells also close the sides.
const NEW_GLOW = [
    '[&>td]:shadow-[inset_0_2px_0_#10b981,inset_0_-2px_0_#10b981,inset_0_24px_12px_-24px_rgba(16,185,129,0.8),inset_0_-24px_12px_-24px_rgba(16,185,129,0.8)]',
    '[&>td:first-child]:shadow-[inset_0_2px_0_#10b981,inset_0_-2px_0_#10b981,inset_0_24px_12px_-24px_rgba(16,185,129,0.8),inset_0_-24px_12px_-24px_rgba(16,185,129,0.8),inset_2px_0_0_#10b981,inset_24px_0_12px_-24px_rgba(16,185,129,0.8)]',
    '[&>td:last-child]:shadow-[inset_0_2px_0_#10b981,inset_0_-2px_0_#10b981,inset_0_24px_12px_-24px_rgba(16,185,129,0.8),inset_0_-24px_12px_-24px_rgba(16,185,129,0.8),inset_-2px_0_0_#10b981,inset_-24px_0_12px_-24px_rgba(16,185,129,0.8)]',
].join(' ');

const truncate = (s, n = 60) => (s && s.length > n ? `${s.slice(0, n)}…` : s);

function When({ value, empty = '—' }) {
    if (!value) return <span>{empty}</span>;
    return <span title={utcTime(value)}>{dayjs.utc(value).fromNow()}</span>;
}

function StatusTable({ items, onAcknowledge, onBackUpNow, emptyText = 'No NAS to show.' }) {
    const heads = ['NAS', 'Category', 'Last success', 'Last attempt', 'Status', 'Last error', 'Commit', ''];
    return (
        <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-sm">
                <thead className="bg-slate-50 text-slate-600 text-left">
                    <tr>{heads.map((h) => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
                </thead>
                <tbody>
                    {items.map((r) => {
                        const kind = r.last_status === 'ok' || r.last_status === 'failed' ? r.last_status : 'none';
                        return (
                            <tr key={r.nas_id} data-new={r.is_new || undefined} className={`border-t border-slate-100 ${r.stale ? 'bg-amber-50' : ''} ${r.is_new ? NEW_GLOW : ''}`}>
                                <td className="px-4 py-3">
                                    <span className="font-medium text-slate-800">{r.shortname}</span>
                                    <span className="block text-xs text-slate-500">{r.nasname}</span>
                                    {!r.has_credentials && <span className="block text-xs text-amber-700">No credentials</span>}
                                </td>
                                <td className="px-4 py-3 text-slate-600">{r.category_name || '—'}</td>
                                <td className="px-4 py-3">
                                    <When value={r.last_success_at} empty="Never" />
                                    {r.stale && <span className="ml-2 rounded-full px-2 py-0.5 text-xs bg-amber-200 text-amber-800">Stale</span>}
                                </td>
                                <td className="px-4 py-3 text-slate-600"><When value={r.last_attempt_at} /></td>
                                <td className="px-4 py-3">
                                    <span className={`rounded-full px-2 py-0.5 text-xs ${BADGE[kind]}`}>{kind === 'none' ? 'no result' : kind}</span>
                                    {r.backup_requested_at && (
                                        <span title={utcTime(r.backup_requested_at)} className="mt-1 block w-fit whitespace-nowrap rounded-full px-2 py-0.5 text-xs bg-blue-100 text-blue-700">
                                            Requested
                                        </span>
                                    )}
                                </td>
                                <td className="px-4 py-3 text-slate-600 max-w-xs">
                                    {r.last_error ? <span title={r.last_error}>{truncate(r.last_error)}</span> : '—'}
                                </td>
                                <td className="px-4 py-3 text-xs text-slate-600">
                                    <span className="font-mono">{r.last_commit ? r.last_commit.slice(0, 8) : '—'}</span>
                                    {r.is_new && (
                                        <span title={utcTime(r.last_commit_at)} className="mt-1 block w-fit whitespace-nowrap rounded-full px-2 py-0.5 bg-emerald-100 text-emerald-700">
                                            New · {dayjs.utc(r.last_commit_at).fromNow()}
                                        </span>
                                    )}
                                </td>
                                <td className="px-4 py-3">
                                    <div className="flex flex-wrap gap-x-3 gap-y-1 [&>*]:whitespace-nowrap">
                                        {r.last_success_at && (
                                            <Link to={`/config-backup/nas/${r.nas_id}?view=current`} className="text-blue-600 hover:underline">View current</Link>
                                        )}
                                        <Link to={`/config-backup/nas/${r.nas_id}`} className="text-blue-600 hover:underline">History</Link>
                                        {onBackUpNow && r.has_credentials && (
                                            <button type="button" onClick={() => onBackUpNow(r)} aria-label={`Back up ${r.shortname || r.nasname} now`}
                                                title="Ask Oxidized to back up this NAS next" className="text-blue-600 hover:underline">Back up now</button>
                                        )}
                                        {r.is_new && (
                                            <button type="button" onClick={() => onAcknowledge(r)} aria-label={`ACK ${r.shortname || r.nasname}`}
                                                title="Mark the new configuration as seen, for everyone" className="text-emerald-700 hover:underline">ACK</button>
                                        )}
                                    </div>
                                </td>
                            </tr>
                        );
                    })}
                    {items.length === 0 && (
                        <tr><td colSpan={heads.length} className="px-4 py-6 text-center text-slate-500">{emptyText}</td></tr>
                    )}
                </tbody>
            </table>
        </div>
    );
}

export default StatusTable;

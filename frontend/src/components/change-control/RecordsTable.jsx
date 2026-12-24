import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import LocalTime from './LocalTime';

dayjs.extend(utc);

const BADGE = {
    Cancelled: 'bg-slate-100 text-slate-500',
    Scheduled: 'bg-blue-100 text-blue-700',
    'In progress': 'bg-emerald-100 text-emerald-700',
    Ended: 'bg-slate-100 text-slate-700',
};

export const recordState = (r, now = dayjs()) => {
    if (r.cancelled_at) return 'Cancelled';
    if (now.isBefore(dayjs.utc(r.window_start))) return 'Scheduled';
    return now.isAfter(dayjs.utc(r.window_end)) ? 'Ended' : 'In progress';
};

/** NAS of a record without the version they had before the change (#357). */
export const missingBefore = (r) => r.devices.filter((d) => d.before?.state !== 'ok').length;

const MAX_NAMES = 3;

function Devices({ devices }) {
    const names = devices.map((d) => d.nas_name);
    const more = names.length - MAX_NAMES;
    return <span title={names.join(', ')}>{names.slice(0, MAX_NAMES).join(', ')}{more > 0 && ` +${more}`}</span>;
}

export default function RecordsTable({ items, canWrite, onCancel, onCheckpoints, emptyText = 'No change records yet.' }) {
    const heads = ['#', 'State', 'Type', 'Reason', 'NAS', 'Window', 'Author', 'Commits', 'Checkpoints', ''];
    return (
        <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-sm">
                <thead className="bg-slate-50 text-slate-600 text-left">
                    <tr>{heads.map((h) => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
                </thead>
                <tbody>
                    {items.map((r) => {
                        const state = recordState(r);
                        const missing = r.cancelled_at ? 0 : missingBefore(r);
                        return (
                            <tr key={r.id} data-testid={`record-${r.id}`} className="border-t border-slate-100 align-top">
                                <td className="px-4 py-3">{r.id}</td>
                                <td className="px-4 py-3">
                                    <span title={r.cancelled_by ? `By ${r.cancelled_by}` : undefined}
                                        className={`rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${BADGE[state]}`}>{state}</span>
                                </td>
                                <td className="px-4 py-3 capitalize">
                                    {r.type}
                                    {r.late && <span title="Recorded after it started" className="ml-2 rounded-full px-2 py-0.5 text-xs bg-amber-200 text-amber-800">Late</span>}
                                </td>
                                <td className="px-4 py-3 max-w-xs break-words">
                                    {r.reason}
                                    {r.ticket && <span className="block text-xs text-slate-500">{r.ticket}</span>}
                                </td>
                                <td className="px-4 py-3 min-w-32"><Devices devices={r.devices} /></td>
                                <td className="px-4 py-3"><LocalTime value={r.window_start} /> → <LocalTime value={r.window_end} /></td>
                                <td className="px-4 py-3">{r.created_by}</td>
                                <td className="px-4 py-3">{r.commit_count}</td>
                                <td className="px-4 py-3">
                                    {missing > 0 && (
                                        <span title={`${missing} of ${r.devices.length} NAS have no checkpoint before the change`}
                                            className="inline-block mb-1 rounded-full px-2 py-0.5 text-xs whitespace-nowrap bg-amber-200 text-amber-800">
                                            Without checkpoint
                                        </span>
                                    )}
                                    <button type="button" onClick={() => onCheckpoints(r)} aria-label={`Checkpoints of change ${r.id}`} className="block text-blue-600 hover:underline">
                                        {canWrite && !r.cancelled_at ? 'Manage' : 'View'}
                                    </button>
                                </td>
                                <td className="px-4 py-3">
                                    {canWrite && !r.cancelled_at && (
                                        <button type="button" onClick={() => onCancel(r)} aria-label={`Cancel change ${r.id}`} className="text-rose-600 hover:underline">Cancel</button>
                                    )}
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

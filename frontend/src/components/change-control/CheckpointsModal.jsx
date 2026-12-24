import { useState } from 'react';
import { Link } from 'react-router-dom';
import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import LocalTime from './LocalTime';

dayjs.extend(utc);

const PHASES = [['before', 'Before'], ['after', 'After']];
// A result that did not arrive by then was probably lost, for example because Oxidized restarted.
const ASK_AGAIN_MINUTES = 5;

const stale = (point) => dayjs().diff(dayjs.utc(point.requested_at), 'minute') >= ASK_AGAIN_MINUTES;

/** What the button of a checkpoint says, or null when there is nothing to ask for. */
const actionOf = (phase, point) => {
    if (!point) return 'Take';
    if (point.state === 'pending') return stale(point) ? 'Ask again' : null;
    if (point.state === 'failed') return 'Try again';
    return phase === 'after' ? 'Take again' : null; // the version before the change is kept
};

function Checkpoint({ point }) {
    if (!point) return <span className="text-slate-400">Not taken</span>;
    if (point.state === 'pending') {
        return <span className="rounded-full px-2 py-0.5 text-xs bg-blue-100 text-blue-700">Requested</span>;
    }
    if (point.state === 'failed') {
        return (
            <>
                <span className="rounded-full px-2 py-0.5 text-xs bg-rose-100 text-rose-700">Failed</span>
                <span className="block mt-1 text-xs text-rose-700 break-words">{point.error}</span>
            </>
        );
    }
    return (
        <>
            <code title={point.commit} className="text-xs">{point.commit?.slice(0, 8)}</code>
            {point.late && <span title="Taken after the window started" className="ml-2 rounded-full px-2 py-0.5 text-xs bg-amber-200 text-amber-800">Late</span>}
            <span title={`Requested by ${point.requested_by}`} className="block text-xs text-slate-500">
                <LocalTime value={point.finished_at ?? point.requested_at} />
            </span>
        </>
    );
}

function Result({ device }) {
    const { nas_id: nasId, nas_name: name, before, after } = device;
    if (before?.state !== 'ok' || after?.state !== 'ok') return <span className="text-slate-400">—</span>;
    if (before.commit === after.commit) return <span className="text-slate-500">No changes</span>;
    if (nasId === null) return <span className="text-slate-500">Changed</span>;
    return (
        <Link to={`/config-backup/nas/${nasId}?from=${before.commit}&to=${after.commit}`} aria-label={`Diff of ${name}`} className="text-blue-600 hover:underline">
            View diff
        </Link>
    );
}

/** Checkpoints of a change record (#357): the version each NAS had before and after the change. */
export default function CheckpointsModal({ record, canWrite, onTake, onClose }) {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState(null);
    const writable = canWrite && !record.cancelled_at;
    const heads = ['NAS', ...PHASES.map(([, label]) => label), 'Result'];

    const take = async (phase, nasIds) => {
        setBusy(true);
        setError(await onTake(record.id, phase, nasIds));
        setBusy(false);
    };

    return (
        <div role="dialog" aria-modal="true" aria-label={`Checkpoints of change ${record.id}`} className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
            <div className="bg-white rounded-xl p-6 w-full max-w-3xl max-h-[90vh] flex flex-col gap-4">
                <div>
                    <h2 className="text-lg font-semibold">Checkpoints of change {record.id}</h2>
                    <p className="text-sm text-slate-500">
                        Each one backs up the NAS now and keeps the version it has, even when nothing changed.
                    </p>
                </div>
                {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2 text-sm">{error}</div>}
                {writable && (
                    <div className="flex flex-wrap gap-2">
                        {PHASES.map(([phase]) => (
                            <button key={phase} type="button" onClick={() => take(phase)}
                                disabled={busy || !record.devices.some((d) => d.nas_id !== null && (!d[phase] || d[phase].state === 'failed'))}
                                className="px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                                Take all {phase}
                            </button>
                        ))}
                    </div>
                )}
                <div className="overflow-auto border border-slate-200 rounded-lg">
                    <table className="w-full text-sm">
                        <thead className="bg-slate-50 text-slate-600 text-left">
                            <tr>{heads.map((h) => <th key={h} className="px-4 py-2">{h}</th>)}</tr>
                        </thead>
                        <tbody>
                            {record.devices.map((d, i) => (
                                <tr key={d.nas_id ?? `deleted-${i}`} className="border-t border-slate-100 align-top">
                                    <td className="px-4 py-2 break-words">{d.nas_name}</td>
                                    {PHASES.map(([phase]) => {
                                        const action = writable && d.nas_id !== null && actionOf(phase, d[phase]);
                                        return (
                                            <td key={phase} className="px-4 py-2">
                                                <Checkpoint point={d[phase]} />
                                                {action && (
                                                    <button type="button" disabled={busy} onClick={() => take(phase, [d.nas_id])}
                                                        aria-label={`Checkpoint ${phase}: ${d.nas_name}`}
                                                        className="block mt-1 text-blue-600 hover:underline disabled:opacity-50">
                                                        {action}
                                                    </button>
                                                )}
                                            </td>
                                        );
                                    })}
                                    <td className="px-4 py-2 whitespace-nowrap"><Result device={d} /></td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
                <div className="flex justify-end">
                    <button type="button" onClick={onClose} className="px-3 py-2 rounded-lg text-sm bg-slate-100">Close</button>
                </div>
            </div>
        </div>
    );
}

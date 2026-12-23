import { Link } from 'react-router-dom';
import LocalTime from '../change-control/LocalTime';
import RuleText from './RuleText';

/** In the order the API lists them. */
export const STATUSES = {
    drift: { label: 'Does not comply', badge: 'bg-rose-100 text-rose-700', help: 'The last backup breaks at least one rule' },
    outdated: { label: 'Outdated', badge: 'bg-amber-200 text-amber-800', help: 'The last backup is older than 24 h' },
    no_data: { label: 'No data', badge: 'bg-slate-200 text-slate-700', help: 'There is no stored configuration' },
    pending: { label: 'Pending', badge: 'bg-blue-100 text-blue-700', help: 'Not checked yet with the current rules' },
    compliant: { label: 'Complies', badge: 'bg-emerald-100 text-emerald-700', help: 'A recent backup follows every rule' },
};

const HEADS = ['NAS', 'Category', 'Status', 'Broken rules', 'Last backup', ''];

function Violation({ violation, canWrite, onAccept, onEnd }) {
    const { exception } = violation;
    return (
        <li>
            <span className="font-medium text-slate-800">{violation.name}</span>
            <span className="text-xs text-slate-500"> · since <LocalTime value={violation.since} /></span>
            <span className="block text-xs text-slate-600"><RuleText rule={violation} /></span>
            {violation.line && violation.match === 'pattern' && (
                <span className="block text-xs text-slate-600">Found <code className="rounded bg-rose-50 px-1 break-all">{violation.line}</code></span>
            )}
            {exception && (
                <span className="block text-xs text-slate-600">
                    <span className="rounded-full bg-slate-200 px-2 py-0.5 text-slate-700">Accepted</span>{' '}
                    until <LocalTime value={exception.expires_at} /> by {exception.created_by}: {exception.reason}
                </span>
            )}
            {canWrite && (
                <button type="button" onClick={exception ? onEnd : onAccept} aria-label={`${exception ? 'End exception' : 'Accept deviation'}: ${violation.name}`}
                    className="text-xs text-blue-600 hover:underline">{exception ? 'End exception' : 'Accept'}</button>
            )}
        </li>
    );
}

export default function DevicesTable({ items, emptyText, canWrite, onAccept, onEnd }) {
    return (
        <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-sm">
                <thead className="bg-slate-50 text-slate-600 text-left">
                    <tr>{HEADS.map((h) => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
                </thead>
                <tbody>
                    {items.map((d) => {
                        const status = STATUSES[d.status];
                        return (
                            <tr key={d.nas_id} data-testid={`device-${d.nas_id}`} className="border-t border-slate-100 align-top">
                                <td className="px-4 py-3 min-w-32">
                                    <span className="font-medium text-slate-800">{d.shortname || d.nasname}</span>
                                    {d.shortname && <span className="block text-xs text-slate-500">{d.nasname}</span>}
                                </td>
                                <td className="px-4 py-3">
                                    {d.category_name}
                                    {d.model && <span className="block text-xs text-slate-500">{d.model}</span>}
                                </td>
                                <td className="px-4 py-3">
                                    <span title={status.help} className={`rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${status.badge}`}>{status.label}</span>
                                </td>
                                <td className="px-4 py-3">
                                    {d.violations.length > 0
                                        ? <ul className="space-y-2">{d.violations.map((v) => (
                                            <Violation key={v.rule_id} violation={v} canWrite={canWrite} onAccept={() => onAccept(d, v)} onEnd={() => onEnd(d, v)} />
                                        ))}</ul>
                                        : <span className="text-slate-400">—</span>}
                                </td>
                                <td className="px-4 py-3">
                                    {d.last_success_at ? <LocalTime value={d.last_success_at} /> : <span className="text-slate-400">Never</span>}
                                    {d.status === 'drift' && d.outdated && <span className="block text-xs text-amber-700">Older than 24 h</span>}
                                </td>
                                <td className="px-4 py-3">
                                    {d.commit && <Link to={`/config-backup/nas/${d.nas_id}`} className="text-blue-600 hover:underline">History</Link>}
                                </td>
                            </tr>
                        );
                    })}
                    {items.length === 0 && (
                        <tr><td colSpan={HEADS.length} className="px-4 py-6 text-center text-slate-500">{emptyText}</td></tr>
                    )}
                </tbody>
            </table>
        </div>
    );
}

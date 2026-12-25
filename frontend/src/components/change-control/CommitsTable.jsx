import { Link } from 'react-router-dom';
import Authors from './Authors';
import LocalTime from './LocalTime';

function ChangeTime({ commit }) {
    if (commit.time_source === 'interval') {
        return (
            <span title="The NAS sent no change message: the change happened between its previous backup and this one">
                Between <LocalTime value={commit.first_change_at} /> and <LocalTime value={commit.last_change_at} />
            </span>
        );
    }
    if (commit.first_change_at === commit.last_change_at) return <LocalTime value={commit.first_change_at} />;
    return <><LocalTime value={commit.first_change_at} /> → <LocalTime value={commit.last_change_at} /></>;
}

export default function CommitsTable({ items, canWrite, onLink }) {
    const heads = ['NAS', 'Changed', 'Author', 'Stored', 'Commit', 'Change record', ''];
    return (
        <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-sm">
                <thead className="bg-slate-50 text-slate-600 text-left">
                    <tr>{heads.map((h) => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
                </thead>
                <tbody>
                    {items.map((c) => (
                        <tr key={c.id} data-testid={`commit-${c.id}`} className="border-t border-slate-100">
                            <td className="px-4 py-3 font-medium text-slate-800">{c.nas_name}</td>
                            <td className="px-4 py-3"><ChangeTime commit={c} /></td>
                            <td className="px-4 py-3"><Authors authors={c.authors} /></td>
                            <td className="px-4 py-3"><LocalTime value={c.committed_at} /></td>
                            <td className="px-4 py-3 font-mono text-xs">{c.commit.slice(0, 8)}</td>
                            <td className="px-4 py-3">
                                {c.change_id === null
                                    ? <span className="rounded-full px-2 py-0.5 text-xs bg-amber-200 text-amber-800">Unregistered</span>
                                    : <>#{c.change_id}{c.linked_by && <span className="block text-xs text-slate-500">Linked by {c.linked_by}</span>}</>}
                            </td>
                            <td className="px-4 py-3 whitespace-nowrap space-x-3">
                                {c.nas_id !== null && <Link to={`/config-backup/nas/${c.nas_id}`} className="text-blue-600 hover:underline">History</Link>}
                                {canWrite && c.nas_id !== null && (
                                    <button type="button" onClick={() => onLink(c)} aria-label={`Link ${c.commit.slice(0, 8)}`} className="text-blue-600 hover:underline">Link</button>
                                )}
                            </td>
                        </tr>
                    ))}
                    {items.length === 0 && (
                        <tr><td colSpan={heads.length} className="px-4 py-6 text-center text-slate-500">No configuration changes to show.</td></tr>
                    )}
                </tbody>
            </table>
        </div>
    );
}

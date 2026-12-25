import RuleText from './RuleText';

const HEADS = ['Category', 'Rule', 'Checks', 'State', 'Changed by', ''];

export default function RulesTable({ items, canWrite, onEdit, onDelete }) {
    return (
        <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-sm">
                <thead className="bg-slate-50 text-slate-600 text-left">
                    <tr>{HEADS.map((h) => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
                </thead>
                <tbody>
                    {items.map((r) => (
                        <tr key={r.id} data-testid={`rule-${r.id}`} className="border-t border-slate-100 align-top">
                            <td className="px-4 py-3">
                                {r.category_name}
                                <span className="block text-xs text-slate-500">{r.model ? `Only ${r.model}` : 'All models'}</span>
                            </td>
                            <td className="px-4 py-3 font-medium text-slate-800">{r.name}</td>
                            <td className="px-4 py-3"><RuleText rule={r} /></td>
                            <td className="px-4 py-3">
                                <span className={`rounded-full px-2 py-0.5 text-xs ${r.enabled ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-500'}`}>
                                    {r.enabled ? 'On' : 'Off'}
                                </span>
                            </td>
                            <td className="px-4 py-3">{r.updated_by}</td>
                            <td className="px-4 py-3 whitespace-nowrap">
                                {canWrite && (
                                    <>
                                        <button type="button" onClick={() => onEdit(r)} aria-label={`Edit rule ${r.name}`} className="text-blue-600 hover:underline mr-3">Edit</button>
                                        <button type="button" onClick={() => onDelete(r)} aria-label={`Delete rule ${r.name}`} className="text-rose-600 hover:underline">Delete</button>
                                    </>
                                )}
                            </td>
                        </tr>
                    ))}
                    {items.length === 0 && (
                        <tr><td colSpan={HEADS.length} className="px-4 py-6 text-center text-slate-500">No rules yet.</td></tr>
                    )}
                </tbody>
            </table>
        </div>
    );
}

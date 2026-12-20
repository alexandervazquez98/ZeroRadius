const LEFT = { delete: 'bg-rose-50', replace: 'bg-amber-50' };
const RIGHT = { insert: 'bg-emerald-50', replace: 'bg-amber-50' };

const numCls = 'px-2 text-right text-slate-400 select-none align-top w-12';
const codeCls = 'px-2 whitespace-pre align-top';

/** Side-by-side diff from the backend `rows` (older version on the left). */
function DiffView({ diff }) {
    return (
        <div className="space-y-2">
            <div className="flex gap-4 text-sm">
                <span className="text-emerald-700">+<span data-testid="diff-added">{diff.added}</span> added</span>
                <span className="text-rose-700">-<span data-testid="diff-removed">{diff.removed}</span> removed</span>
            </div>
            <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                <table className="w-full font-mono text-xs border-collapse">
                    <tbody>
                        {diff.rows.map((r, i) => {
                            if (r.type === 'skip') {
                                return (
                                    <tr key={i} className="bg-slate-100 text-slate-500">
                                        <td colSpan={4} className="px-2 py-1 text-center">… {r.count} unchanged lines</td>
                                    </tr>
                                );
                            }
                            return (
                                <tr key={i}>
                                    <td className={numCls}>{r.left_no ?? ''}</td>
                                    <td className={`${codeCls} ${LEFT[r.type] || ''}`}>{r.left ?? ''}</td>
                                    <td className={`${numCls} border-l border-slate-200`}>{r.right_no ?? ''}</td>
                                    <td className={`${codeCls} ${RIGHT[r.type] || ''}`}>{r.right ?? ''}</td>
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

export default DiffView;

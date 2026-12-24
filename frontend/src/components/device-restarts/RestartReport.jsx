const TH = 'px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest';
const PERIODS = [['week', 'Weekly'], ['month', 'Monthly']];

const Counts = ({ items }) => items.map(({ name, count }) => (
    <div key={name ?? ''}>{name ?? 'No user'}: {count}</div>
));

/** Totals per week or month (UTC) by type, user and NAS (#362). */
function RestartReport({ period, onPeriod, periods }) {
    return (
        <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
            <div className="flex items-center justify-between p-4">
                <h3 className="text-sm font-bold text-slate-700">
                    Totals per {period} (UTC{period === 'week' && ', starting Monday'})
                </h3>
                <div className="flex gap-1">
                    {PERIODS.map(([key, label]) => (
                        <button key={key} type="button" aria-pressed={period === key} onClick={() => onPeriod(key)}
                            className={`px-3 py-1 text-xs rounded-lg border ${period === key ? 'bg-indigo-600 text-white border-indigo-600' : 'border-slate-200 hover:bg-slate-50'}`}>
                            {label}
                        </button>
                    ))}
                </div>
            </div>
            <div className="overflow-auto max-h-80">
                <table aria-label="Restart totals" className="min-w-full divide-y divide-slate-100">
                    <thead className="bg-slate-50">
                        <tr>
                            {['From', 'Total', 'By command', 'Cold start', 'By user', 'By NAS'].map((h) => <th key={h} className={TH}>{h}</th>)}
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 text-xs text-slate-600">
                        {periods.map((p) => (
                            <tr key={p.period_start} className="align-top">
                                <td className="px-4 py-2 whitespace-nowrap">{p.period_start}</td>
                                <td className="px-4 py-2 font-bold">{p.total}</td>
                                <td className="px-4 py-2">{p.by_type.command}</td>
                                <td className="px-4 py-2">{p.by_type.cold_start}</td>
                                <td className="px-4 py-2"><Counts items={p.by_user} /></td>
                                <td className="px-4 py-2"><Counts items={p.by_nas} /></td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

export default RestartReport;

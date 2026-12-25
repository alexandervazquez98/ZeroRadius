const HEADS = ['Week of', 'Comply', 'Do not comply', 'Unknown'];

/** Devices that comply at the end of each week. */
export default function WeeklyReport({ weeks }) {
    return (
        <section aria-label="Weekly report" className="bg-white border border-slate-200 rounded-xl p-4">
            <h2 className="font-semibold text-slate-800">Devices that comply per week</h2>
            <p className="text-sm text-slate-500 mb-3">
                Last count of each week; weeks start on Monday (UTC). Unknown: without a recent backup or not checked yet.
            </p>
            <table className="w-full text-sm">
                <thead className="text-left text-slate-600">
                    <tr>{HEADS.map((h) => <th key={h} className="py-1 pr-4">{h}</th>)}<th className="py-1 w-2/5">Share</th></tr>
                </thead>
                <tbody>
                    {weeks.map((w) => (
                        <tr key={w.week_start} className="border-t border-slate-100">
                            <td className="py-1 pr-4 whitespace-nowrap">{w.week_start}</td>
                            {w.percent === null ? <td colSpan={4} className="py-1 text-slate-400">No data</td> : (
                                <>
                                    <td className="py-1 pr-4">{w.compliant}</td>
                                    <td className="py-1 pr-4">{w.drift}</td>
                                    <td className="py-1 pr-4">{w.unknown}</td>
                                    <td className="py-1">
                                        <div className="flex items-center gap-2">
                                            <div aria-hidden="true" className="h-2 flex-1 rounded bg-slate-100">
                                                <div className="h-2 rounded bg-emerald-500" style={{ width: `${w.percent}%` }} />
                                            </div>
                                            <span className="w-14">{w.percent}%</span>
                                        </div>
                                    </td>
                                </>
                            )}
                        </tr>
                    ))}
                </tbody>
            </table>
        </section>
    );
}

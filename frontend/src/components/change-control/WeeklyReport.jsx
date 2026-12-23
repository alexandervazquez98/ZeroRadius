/** Share of the configuration changes of each week that have a record. */
export default function WeeklyReport({ report }) {
    const { target_percent: target, weeks } = report;
    return (
        <section aria-label="Weekly report" className="bg-white border border-slate-200 rounded-xl p-4">
            <h2 className="font-semibold text-slate-800">Changes with a record per week</h2>
            <p className="text-sm text-slate-500 mb-3">Target: at least {target}%. Weeks start on Monday (UTC).</p>
            <table className="w-full text-sm">
                <thead className="text-left text-slate-600">
                    <tr><th className="py-1 pr-4">Week of</th><th className="py-1 pr-4">With record</th><th className="py-1 w-1/2">Share</th></tr>
                </thead>
                <tbody>
                    {weeks.map((w) => {
                        const met = w.total > 0 && w.registered * 100 >= target * w.total;
                        return (
                            <tr key={w.week_start} className="border-t border-slate-100">
                                <td className="py-1 pr-4 whitespace-nowrap">{w.week_start}</td>
                                <td className="py-1 pr-4 whitespace-nowrap">{w.registered} of {w.total}</td>
                                <td className="py-1">
                                    {w.percent === null ? <span className="text-slate-400">No changes</span> : (
                                        <div className="flex items-center gap-2">
                                            <div aria-hidden="true" className="h-2 flex-1 rounded bg-slate-100">
                                                <div className={`h-2 rounded ${met ? 'bg-emerald-500' : 'bg-amber-500'}`} style={{ width: `${w.percent}%` }} />
                                            </div>
                                            <span className="w-36 whitespace-nowrap">{w.percent}%{met ? '' : ' · below target'}</span>
                                        </div>
                                    )}
                                </td>
                            </tr>
                        );
                    })}
                </tbody>
            </table>
        </section>
    );
}

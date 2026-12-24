import { useEffect, useState } from 'react';
import { Download, Power } from 'lucide-react';
import api from '../api';
import RestartReport from '../components/device-restarts/RestartReport';
import { parseServerTime, toServerTime } from '../utils/serverTime';

const PAGE_SIZE = 25;
const NO_FILTERS = { start_date: '', end_date: '', nas: '', user: '', type: '' };
const TYPES = { command: 'By command', cold_start: 'Cold start' };
const INPUT = 'w-full border border-slate-200 rounded-xl px-3 py-2 text-sm';
const TH = 'px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest';

/** Filters only: shared by the list and the CSV export. */
const filterParams = (filters) => Object.fromEntries(
    Object.entries(filters)
        .filter(([, value]) => value !== '')
        .map(([key, value]) => [key, key.endsWith('_date') ? toServerTime(value) : value]),
);

const errorText = (err, fallback) =>
    (typeof err?.response?.data?.detail === 'string' ? err.response.data.detail : fallback);

/** Device restarts detected in syslog (#362): totals, list and CSV export. */
function DeviceRestarts() {
    const [filters, setFilters] = useState(NO_FILTERS);
    const [page, setPage] = useState(0);
    const [period, setPeriod] = useState('week');
    const [data, setData] = useState(null);
    const [periods, setPeriods] = useState([]);
    const [error, setError] = useState(null);
    const [notice, setNotice] = useState(null);
    const [exporting, setExporting] = useState(false);

    useEffect(() => {
        let current = true; // only the newest answer is shown
        api.get('/device-restarts', { params: { ...filterParams(filters), skip: page * PAGE_SIZE, limit: PAGE_SIZE } })
            .then((r) => { if (current) { setData(r.data); setError(null); } })
            .catch((err) => { if (current) setError(errorText(err, 'Could not load the restarts')); });
        return () => { current = false; };
    }, [filters, page]);

    useEffect(() => {
        let current = true;
        api.get('/device-restarts/report', { params: { period } })
            .then((r) => { if (current) setPeriods(r.data.periods); })
            .catch((err) => { if (current) setError(errorText(err, 'Could not load the totals')); });
        return () => { current = false; };
    }, [period]);

    const setFilter = (key, value) => {
        setFilters((f) => ({ ...f, [key]: value }));
        setPage(0);
    };

    const exportCsv = async () => {
        setExporting(true);
        setNotice(null);
        try {
            const response = await api.get('/device-restarts/export', { params: filterParams(filters), responseType: 'blob' });
            const url = window.URL.createObjectURL(new Blob([response.data], { type: 'text/csv;charset=utf-8;' }));
            const match = /filename=([^;]+)/.exec(response.headers?.['content-disposition'] || '');
            const link = document.createElement('a');
            link.href = url;
            link.download = match ? match[1].trim() : 'device_restarts.csv';
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
            if (response.headers?.['x-export-truncated'] === 'true') {
                setNotice(`Export limited to the newest ${response.headers['x-export-row-count']} restarts. Narrow the filters to get the rest.`);
            }
        } catch {
            setNotice('Export failed');
        } finally {
            setExporting(false);
        }
    };

    const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
    const field = (key, label, props) => (
        <label className="block text-xs font-bold text-slate-500">
            {label}
            <input className={INPUT} value={filters[key]} onChange={(e) => setFilter(key, e.target.value)} {...props} />
        </label>
    );

    return (
        <div className="space-y-6 pb-10">
            <div className="flex items-center gap-3">
                <Power className="text-blue-600" />
                <div className="flex-1">
                    <h2 className="text-2xl font-bold text-slate-800">Device Restarts</h2>
                    <p className="text-slate-500 text-sm">Restarts detected in syslog, by command or from a cold start.</p>
                </div>
                <button type="button" onClick={exportCsv} disabled={exporting || !data?.total}
                    className="inline-flex items-center gap-2 px-4 py-2 bg-indigo-600 text-white rounded-xl text-sm font-medium hover:bg-indigo-700 disabled:opacity-50">
                    <Download size={16} />
                    {exporting ? 'Exporting…' : 'Export CSV'}
                </button>
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}
            {notice && <div role="alert" className="rounded-lg bg-amber-50 text-amber-700 px-4 py-3 text-sm">{notice}</div>}

            <RestartReport period={period} onPeriod={setPeriod} periods={periods} />

            <div className="bg-white border border-slate-200 rounded-2xl shadow-sm p-4 grid grid-cols-1 md:grid-cols-6 gap-4 items-end">
                {field('start_date', 'From', { type: 'datetime-local' })}
                {field('end_date', 'To', { type: 'datetime-local' })}
                {field('nas', 'NAS', { type: 'text', maxLength: 128, placeholder: 'Name or IP' })}
                {field('user', 'User', { type: 'text', maxLength: 128 })}
                <label className="block text-xs font-bold text-slate-500">
                    Type
                    <select className={INPUT} value={filters.type} onChange={(e) => setFilter('type', e.target.value)}>
                        <option value="">All</option>
                        {Object.entries(TYPES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                </label>
                <button type="button" onClick={() => { setFilters(NO_FILTERS); setPage(0); }}
                    className="px-4 py-2 border border-slate-200 rounded-xl text-sm text-slate-600 hover:bg-slate-50">
                    Clear Filters
                </button>
            </div>

            <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-x-auto">
                <table aria-label="Restarts" className="min-w-full divide-y divide-slate-100">
                    <thead className="bg-slate-50">
                        <tr>
                            {['Time', 'NAS', 'Device IP', 'Type', 'User', 'Message'].map((h) => <th key={h} className={TH}>{h}</th>)}
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 text-xs text-slate-600">
                        {data?.items.map((r) => (
                            <tr key={r.id}>
                                <td className="px-4 py-3 whitespace-nowrap">{parseServerTime(r.restarted_at).format('YYYY-MM-DD HH:mm:ss')}</td>
                                <td className="px-4 py-3 whitespace-nowrap">
                                    {r.nas_id === null && r.nas_name === r.nas_ip
                                        ? <span className="italic text-slate-400">Unregistered</span>
                                        : r.nas_name}
                                </td>
                                <td className="px-4 py-3 whitespace-nowrap font-mono">{r.nas_ip}</td>
                                <td className="px-4 py-3 whitespace-nowrap">{TYPES[r.type]}</td>
                                <td className="px-4 py-3 whitespace-nowrap">{r.username ?? '-'}</td>
                                <td className="px-4 py-3 break-all">{r.message}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
                {data && data.items.length === 0 && <p className="text-center py-8 text-slate-500 text-sm">No restarts found.</p>}
            </div>

            {data && (
                <div className="flex items-center gap-3 text-sm text-slate-600">
                    <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                    <span>Page {page + 1} of {pages} · {data.total} restarts</span>
                    <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
                </div>
            )}
        </div>
    );
}

export default DeviceRestarts;

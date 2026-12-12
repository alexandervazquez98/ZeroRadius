import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import api from '../api';
import { parseServerTime, toServerTime } from '../utils/serverTime';
import { Filter, CheckCircle, Clock, AlertCircle, Eye, Download } from 'lucide-react';
import NasSyslogStatusCard from '../components/NasSyslogStatusCard';
import SyslogEventModal from '../components/SyslogEventModal';
import { SEVERITY_LABELS, SEVERITY_COLORS, getHashStatus } from '../constants/syslog';

// FileReader works in every browser (and jsdom), unlike Blob.text() in older engines.
const readBlobText = (blob) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
});

const SyslogDashboard = () => {
    const [limit, setLimit] = useState(50);
    const [selectedEvent, setSelectedEvent] = useState(null);
    // Keyset pagination: cursors[i] fetches page i + 1 (null = newest page).
    const [cursors, setCursors] = useState([null]);
    const cursor = cursors[cursors.length - 1];
    const [filters, setFilters] = useState({
        start_date: '',
        end_date: '',
        device_ip: '',
        nas_name: '',
        message: '',
        severity: '',
    });

    const [exporting, setExporting] = useState(false);
    const [exportNotice, setExportNotice] = useState(null);

    // Filters only: shared by the list and the CSV export.
    const buildFilterParams = () => {
        const params = {};
        if (filters.start_date) params.start_date = toServerTime(filters.start_date);
        if (filters.end_date) params.end_date = toServerTime(filters.end_date);
        if (filters.device_ip) params.device_ip = filters.device_ip;
        if (filters.nas_name) params.nas_name = filters.nas_name;
        if (filters.message) params.message = filters.message;
        if (filters.severity !== '') params.severity = parseInt(filters.severity, 10);
        return params;
    };

    const buildQueryParams = () => {
        const params = { limit, ...buildFilterParams() };
        if (cursor) params.cursor = cursor;
        return params;
    };

    const { data, isLoading, error } = useQuery({
        queryKey: ['syslog', limit, cursor, filters],
        queryFn: () => api.get('/syslog', { params: buildQueryParams() }).then(r => r.data),
        staleTime: 30000,
    });

    const handleFilterChange = (key, value) => {
        setFilters(f => ({ ...f, [key]: value }));
        setCursors([null]);
    };

    const clearFilters = () => {
        setFilters({ start_date: '', end_date: '', device_ip: '', nas_name: '', message: '', severity: '' });
        setCursors([null]);
    };

    const currentPage = cursors.length;
    const totalPages = data ? Math.max(1, Math.ceil((data.total ?? 0) / limit)) : null;
    const goOlder = () => data?.next_cursor && setCursors(c => [...c, data.next_cursor]);
    const goNewer = () => setCursors(c => (c.length > 1 ? c.slice(0, -1) : c));
    const detail = error?.response?.data?.detail;
    // FastAPI validation errors carry a list in `detail`; show only plain strings.
    const errorMessage = typeof detail === 'string' ? detail : error?.message;
    const formatWindow = (value) => parseServerTime(value).format('YYYY-MM-DD HH:mm');
    // A full device IP or a NAS name filter allows a longer range (#205).
    const baseRangeHours = data?.default_range_hours ?? 8;
    const filteredRangeHours = data?.filtered_max_range_hours ?? baseRangeHours;

    const exportCsv = async () => {
        setExporting(true);
        setExportNotice(null);
        try {
            const response = await api.get('/syslog/export', {
                params: buildFilterParams(),
                responseType: 'blob',
            });
            const url = window.URL.createObjectURL(new Blob([response.data], { type: 'text/csv;charset=utf-8;' }));
            const match = /filename=([^;]+)/.exec(response.headers?.['content-disposition'] || '');
            const link = document.createElement('a');
            link.href = url;
            link.download = match ? match[1].trim() : 'syslog_export.csv';
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
            if (response.headers?.['x-export-truncated'] === 'true') {
                setExportNotice({
                    type: 'warning',
                    text: `Export limited to the newest ${response.headers['x-export-row-count']} events. Narrow the filters to get the rest.`,
                });
            }
        } catch (err) {
            // A blob response hides the JSON error body; read it back.
            let message = err?.message || 'Export failed';
            try {
                const data = err?.response?.data;
                const raw = data instanceof Blob ? await readBlobText(data) : data;
                const body = typeof raw === 'string' ? JSON.parse(raw) : raw;
                if (typeof body.detail === 'string') message = body.detail;
            } catch {
                // Keep the generic message.
            }
            setExportNotice({ type: 'error', text: `Export failed: ${message}` });
        } finally {
            setExporting(false);
        }
    };

    return (
        <div className="space-y-6 pb-10">
            <div className="flex justify-between items-center">
                <h2 className="text-2xl font-bold text-slate-800">Syslog Dashboard</h2>
                <div className="flex items-center gap-4">
                    {data?.start_date && (
                        <span className="text-sm text-slate-500">
                            Showing {formatWindow(data.start_date)} → {formatWindow(data.end_date)}
                        </span>
                    )}
                    <button
                        onClick={exportCsv}
                        disabled={exporting || !data?.total}
                        className="inline-flex items-center gap-2 px-4 py-2 bg-indigo-600 text-white rounded-xl text-sm font-medium hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                        <Download size={16} />
                        {exporting ? 'Exporting…' : 'Export CSV'}
                    </button>
                </div>
            </div>

            {exportNotice && (
                <div
                    role="alert"
                    className={`text-sm rounded-xl px-4 py-2 border ${exportNotice.type === 'error'
                        ? 'bg-red-50 border-red-200 text-red-700'
                        : 'bg-amber-50 border-amber-200 text-amber-700'}`}
                >
                    {exportNotice.text}
                </div>
            )}

            <NasSyslogStatusCard />

            <div className="bg-white border border-slate-200 rounded-2xl shadow-sm p-4">
                <div className="flex items-center gap-2 mb-4">
                    <Filter size={16} className="text-slate-400" />
                    <h3 className="text-xs font-black text-slate-600 uppercase tracking-widest">Filters</h3>
                    <span className="text-xs text-slate-400">
                        Time range up to {baseRangeHours} hours
                        {filteredRangeHours > baseRangeHours && ` (${filteredRangeHours} with a full device IP or a NAS name filter)`}
                        ; leave dates empty for the last {baseRangeHours} hours.
                    </span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">Start Date</label>
                        <input
                            type="datetime-local"
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500"
                            value={filters.start_date}
                            onChange={e => handleFilterChange('start_date', e.target.value)}
                        />
                    </div>
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">End Date</label>
                        <input
                            type="datetime-local"
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500"
                            value={filters.end_date}
                            onChange={e => handleFilterChange('end_date', e.target.value)}
                        />
                    </div>
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">Device IP (partial)</label>
                        <input
                            type="text"
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm font-mono outline-none focus:ring-2 focus:ring-indigo-500"
                            placeholder="192.168"
                            value={filters.device_ip}
                            onChange={e => handleFilterChange('device_ip', e.target.value)}
                        />
                    </div>
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">NAS Name (partial)</label>
                        <input
                            type="text"
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500"
                            placeholder="tower-north"
                            value={filters.nas_name}
                            onChange={e => handleFilterChange('nas_name', e.target.value)}
                        />
                    </div>
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">Message (partial)</label>
                        <input
                            type="text"
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500"
                            placeholder="error, wan, etc."
                            value={filters.message}
                            onChange={e => handleFilterChange('message', e.target.value)}
                        />
                    </div>
                    <div>
                        <label className="block text-[9px] font-black text-slate-400 uppercase tracking-widest mb-1">Severity</label>
                        <select
                            className="w-full border border-slate-200 rounded-xl px-3 py-2 text-sm"
                            value={filters.severity}
                            onChange={e => handleFilterChange('severity', e.target.value)}
                        >
                            <option value="">All</option>
                            {Object.entries(SEVERITY_LABELS).map(([val, label]) => (
                                <option key={val} value={val}>{val} - {label}</option>
                            ))}
                        </select>
                    </div>
                    <div className="flex items-end">
                        <button
                            onClick={clearFilters}
                            className="w-full px-4 py-2 border border-slate-200 rounded-xl text-sm text-slate-600 hover:bg-slate-50 transition-colors"
                        >
                            Clear Filters
                        </button>
                    </div>
                </div>
            </div>

            {isLoading ? (
                <div className="text-center py-16 text-slate-400">Loading syslog events…</div>
            ) : error ? (
                <div className="text-center py-16 text-red-500">Error loading data: {errorMessage}</div>
            ) : data?.events?.length === 0 ? (
                <div className="text-center py-16 bg-white rounded-lg border border-dashed border-slate-300">
                    <p className="text-slate-500">No syslog events found.</p>
                </div>
            ) : (
                <>
                    <div className="bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden">
                        <div className="overflow-x-auto">
                            <table className="min-w-full divide-y divide-slate-100">
                                <thead className="bg-slate-50">
                                    <tr>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Timestamp</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Device IP</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">NAS Name</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Facility</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Severity</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Program</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Message</th>
                                        <th className="px-4 py-3 text-left text-[9px] font-black text-slate-400 uppercase tracking-widest">Hash Status</th>
                                        <th className="px-2 py-3"><span className="sr-only">Actions</span></th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-slate-100">
                                    {data?.events?.map((event) => {
                                        const hashStatus = getHashStatus(event);
                                        return (
                                            <tr key={event.id} className="hover:bg-slate-50/60 transition-colors">
                                                <td className="px-4 py-3 whitespace-nowrap text-xs text-slate-600">
                                                    {parseServerTime(event.received_at).format('YYYY-MM-DD HH:mm:ss')}
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap text-xs font-mono text-slate-700">
                                                    {event.device_ip}
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap text-xs">
                                                    {event.nas_name
                                                        ? <span className="text-slate-700 font-medium">{event.nas_name}</span>
                                                        : <span className="text-slate-400 italic">Unregistered</span>}
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap text-xs text-slate-500">
                                                    {event.facility ?? '-'}
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap">
                                                    <span className={`text-[10px] font-black px-2 py-0.5 rounded-full ${SEVERITY_COLORS[event.severity] || 'bg-slate-200 text-slate-600'}`}>
                                                        {event.severity ?? '-'}
                                                    </span>
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap text-xs text-slate-500">
                                                    {event.program || '-'}
                                                </td>
                                                <td className="px-4 py-3 text-xs text-slate-600 max-w-xs truncate" title={event.message}>
                                                    {event.message}
                                                </td>
                                                <td className="px-4 py-3 whitespace-nowrap">
                                                    <span className={`inline-flex items-center gap-1 text-[10px] font-bold px-2 py-1 rounded-full ${hashStatus.bg} ${hashStatus.color}`}>
                                                        {hashStatus.status === 'verified' ? (
                                                            <CheckCircle size={12} />
                                                        ) : hashStatus.status === 'pending' ? (
                                                            <Clock size={12} />
                                                        ) : (
                                                            <AlertCircle size={12} />
                                                        )}
                                                        {hashStatus.label}
                                                    </span>
                                                </td>
                                                <td className="px-2 py-3 whitespace-nowrap text-right">
                                                    <button
                                                        onClick={() => setSelectedEvent(event)}
                                                        className="p-1.5 rounded-lg text-indigo-600 hover:bg-indigo-50 hover:text-indigo-800"
                                                        aria-label="View details"
                                                        title="View details"
                                                    >
                                                        <Eye size={16} />
                                                    </button>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </div>

                    <div className="flex flex-col sm:flex-row items-center justify-between gap-4">
                        <div className="flex items-center gap-2">
                            <span className="text-xs text-slate-500">Rows per page:</span>
                            <select
                                value={limit}
                                onChange={e => { setLimit(parseInt(e.target.value, 10)); setCursors([null]); }}
                                className="border border-slate-200 rounded-lg px-2 py-1 text-sm"
                            >
                                <option value="25">25</option>
                                <option value="50">50</option>
                                <option value="100">100</option>
                                <option value="200">200</option>
                            </select>
                        </div>

                        <div className="flex items-center gap-2">
                            <span className="text-xs text-slate-500">
                                Page {currentPage} of {totalPages} · {data.total} events
                            </span>
                            <div className="flex gap-1">
                                <button
                                    onClick={goNewer}
                                    disabled={currentPage === 1}
                                    className="px-3 py-1 text-xs border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed"
                                >
                                    Newer
                                </button>
                                <button
                                    onClick={goOlder}
                                    disabled={!data?.has_more}
                                    className="px-3 py-1 text-xs border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed"
                                >
                                    Older
                                </button>
                            </div>
                        </div>
                    </div>
                </>
            )}

            {selectedEvent && (
                <SyslogEventModal event={selectedEvent} onClose={() => setSelectedEvent(null)} />
            )}
        </div>
    );
};

export default SyslogDashboard;

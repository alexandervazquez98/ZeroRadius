import { useCallback, useEffect, useRef, useState } from 'react';
import { Archive, RefreshCw } from 'lucide-react';
import ConfigBackupService, { errorDetail } from '../services/configBackup';
import { useAuth } from '../context/AuthContext';
import useDebouncedSearch from '../hooks/useDebouncedSearch';
import SummaryCards from '../components/config-backup/SummaryCards';
import StatusTable from '../components/config-backup/StatusTable';

const PAGE_SIZE = 25;
const POLL_MS = 5000; // while a requested backup has no result
const inputCls = 'border border-slate-300 rounded-lg px-3 py-2 text-sm';

/**
 * Config backup status (#266): last Oxidized backup per NAS.
 * Mounted behind ModuleGuard module="config_backup".
 */
function ConfigBackup({ pollMs = POLL_MS }) {
    const { hasRole } = useAuth();
    const [data, setData] = useState(null);
    const [categories, setCategories] = useState([]);
    const [categoryId, setCategoryId] = useState('');
    const [onlyStale, setOnlyStale] = useState(false);
    const [page, setPage] = useState(0);
    const { search, setSearch, query } = useDebouncedSearch(setPage);
    const lastRequest = useRef(0);
    const [error, setError] = useState(null);

    const load = useCallback(async () => {
        const request = ++lastRequest.current; // only the newest answer is shown
        const params = { skip: page * PAGE_SIZE, limit: PAGE_SIZE };
        if (categoryId) params.category_id = categoryId;
        if (onlyStale) params.stale = true;
        if (query) params.q = query;
        try {
            const fresh = await ConfigBackupService.status(params);
            if (request !== lastRequest.current) return;
            setData(fresh);
            setError(null);
        } catch (err) {
            if (request !== lastRequest.current) return;
            setError(errorDetail(err, 'Could not load the backup status'));
        }
    }, [page, categoryId, onlyStale, query]);

    useEffect(() => { load(); }, [load]);
    useEffect(() => {
        ConfigBackupService.listCategories().then(setCategories).catch(() => setCategories([]));
    }, []);

    const pending = Boolean(data?.items.some((r) => r.backup_requested_at));
    useEffect(() => {
        if (!pending) return undefined;
        const timer = setInterval(load, pollMs); // keeps going after a failed load
        return () => clearInterval(timer);
    }, [pending, load, pollMs]);

    const run = async (action, fallback) => {
        let failure = null;
        try {
            await action();
        } catch (err) {
            failure = errorDetail(err, fallback);
        }
        await load(); // clears the error, so it is set after
        if (failure) setError(failure);
    };
    const acknowledge = (row) => run(
        () => ConfigBackupService.acknowledge(row.nas_id, row.last_commit), 'Could not acknowledge the configuration');
    const backUpNow = (row) => run(
        () => ConfigBackupService.backUpNow(row.nas_id), 'Could not request the backup');

    const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

    return (
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <Archive className="text-blue-600" />
                <div>
                    <h1 className="text-2xl font-bold text-slate-800">Config Backup</h1>
                    <p className="text-slate-500 text-sm">Last device configuration backup per NAS, stored in Git by Oxidized.</p>
                </div>
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            {data && <SummaryCards data={data} />}

            <div className="flex flex-wrap items-end gap-4">
                <input type="search" aria-label="Search NAS" maxLength={128} value={search} onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search name, IP, category, model, error…" className={`${inputCls} flex-1 max-w-md`} />
                <label className="text-sm text-slate-600">
                    <span className="block mb-1">Category</span>
                    <select className={inputCls} value={categoryId} onChange={(e) => { setPage(0); setCategoryId(e.target.value); }}>
                        <option value="">All</option>
                        {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                </label>
                <label className="flex items-center gap-2 text-sm text-slate-600 pb-2">
                    <input type="checkbox" checked={onlyStale} onChange={(e) => { setPage(0); setOnlyStale(e.target.checked); }} />
                    Only stale
                </label>
                <button type="button" onClick={load} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <RefreshCw size={14} /> Refresh
                </button>
            </div>

            {data && <StatusTable items={data.items} onAcknowledge={acknowledge}
                onBackUpNow={hasRole(['superadmin', 'admin']) ? backUpNow : undefined} emptyText={query ? 'No matches.' : undefined} />}

            {data && (
                <div className="flex items-center gap-3 text-sm text-slate-600">
                    <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                    <span>Page {page + 1} of {pages}</span>
                    <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
                </div>
            )}
        </div>
    );
}

export default ConfigBackup;

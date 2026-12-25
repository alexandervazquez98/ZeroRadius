import { useCallback, useEffect, useRef, useState } from 'react';
import { ClipboardCheck, Plus, RefreshCw } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import useConfirm from '../hooks/useConfirm';
import useDebouncedSearch from '../hooks/useDebouncedSearch';
import ChangesService from '../services/changes';
import { errorDetail } from '../services/configBackup';
import ChangeForm from '../components/change-control/ChangeForm';
import CheckpointsModal from '../components/change-control/CheckpointsModal';
import CommitsTable from '../components/change-control/CommitsTable';
import LinkModal from '../components/change-control/LinkModal';
import RecordsTable from '../components/change-control/RecordsTable';
import WeeklyReport from '../components/change-control/WeeklyReport';

const PAGE_SIZE = 25;
const POLL_MS = 5000;
const TABS = [['unregistered', 'Unregistered changes'], ['records', 'Change records'], ['all', 'All changes']];

/**
 * Change control (#272): change records, the configuration changes they cover and the weekly share.
 * Mounted behind ModuleGuard module="change_control".
 */
function ChangeControl({ pollMs = POLL_MS }) {
    const { hasRole } = useAuth();
    const canWrite = hasRole(['superadmin', 'admin']);
    const [tab, setTab] = useState('unregistered');
    const [page, setPage] = useState(0);
    const [author, setAuthor] = useState(''); // '' | 'automatic' | 'user' | 'ai'
    const { search, setSearch, query } = useDebouncedSearch(setPage);
    const [data, setData] = useState(null); // { tab, items, total }
    const [report, setReport] = useState(null);
    const [error, setError] = useState(null);
    const [creating, setCreating] = useState(false);
    const [linking, setLinking] = useState(null);
    const [checkpointsOf, setCheckpointsOf] = useState(null); // record id
    const { ask, confirmDialog } = useConfirm();
    const lastRequest = useRef(0);

    const load = useCallback(async () => {
        const request = ++lastRequest.current; // only the newest answer is shown
        const params = { skip: page * PAGE_SIZE, limit: PAGE_SIZE };
        if (tab === 'records' && query) params.q = query;
        if (tab === 'unregistered') params.registered = false;
        if (tab !== 'records' && author) params.author = author;
        try {
            const [list, weekly] = await Promise.all([
                tab === 'records' ? ChangesService.list(params) : ChangesService.listCommits(params),
                ChangesService.report(),
            ]);
            if (request !== lastRequest.current) return;
            setData({ tab, ...list });
            setReport(weekly);
            setError(null);
        } catch (err) {
            if (request === lastRequest.current) setError(errorDetail(err, 'Could not load the changes'));
        }
    }, [tab, page, query, author]);

    useEffect(() => { load(); }, [load]);

    const shown = data?.tab === tab ? data : null;
    const records = tab === 'records' && shown ? shown.items : [];
    const pending = records.some((r) => r.devices.some((d) => [d.before, d.after].some((p) => p?.state === 'pending')));
    useEffect(() => {
        if (!pending) return undefined;
        const timer = setInterval(load, pollMs); // keeps going after a failed load
        return () => clearInterval(timer);
    }, [pending, load, pollMs]);

    /** Returns why it failed, or null. */
    const takeCheckpoints = async (id, phase, nasIds) => {
        let failure = null;
        try {
            await ChangesService.checkpoint(id, phase, nasIds);
        } catch (err) {
            failure = errorDetail(err, 'Could not request the checkpoint');
        }
        await load();
        return failure;
    };

    const cancel = (record) => ask({
        title: `Cancel change ${record.id}`,
        body: `Its ${record.commit_count} linked configuration changes become unregistered unless another record covers them. A cancelled record cannot be restored.`,
        confirmLabel: 'Cancel change',
        onConfirm: async () => {
            let failure = null;
            try {
                await ChangesService.cancel(record.id);
            } catch (err) {
                failure = errorDetail(err, 'Could not cancel the change record');
            }
            await load(); // clears the error, so it is set after
            if (failure) setError(failure);
        },
    });

    const checkpointRecord = records.find((r) => r.id === checkpointsOf);
    const pages = shown ? Math.max(1, Math.ceil(shown.total / PAGE_SIZE)) : 1;

    // The dialogs stay outside the spaced column, or its margin moves their backdrop.
    return (
        <>
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <ClipboardCheck className="text-blue-600" />
                <div className="flex-1">
                    <h1 className="text-2xl font-bold text-slate-800">Change Control</h1>
                    <p className="text-slate-500 text-sm">Every configuration change, matched with its change record.</p>
                </div>
                <button type="button" onClick={load} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <RefreshCw size={14} /> Refresh
                </button>
                {canWrite && (
                    <button type="button" onClick={() => setCreating(true)} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-blue-600 text-white">
                        <Plus size={14} /> New change
                    </button>
                )}
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            <div role="tablist" aria-label="Changes" className="flex gap-2 border-b border-slate-200">
                {TABS.map(([key, label]) => (
                    <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => { setTab(key); setPage(0); }}
                        className={`px-4 py-2 text-sm border-b-2 ${tab === key ? 'border-blue-600 text-blue-700 font-medium' : 'border-transparent text-slate-600'}`}>
                        {label}
                    </button>
                ))}
            </div>

            {tab === 'records' && (
                <input type="search" aria-label="Search changes" maxLength={128} value={search} onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search reason, ticket, type, author, NAS…" className="border border-slate-300 rounded-lg px-3 py-2 text-sm w-full max-w-md" />
            )}

            {tab !== 'records' && (
                <select aria-label="Author" value={author} onChange={(e) => { setAuthor(e.target.value); setPage(0); }}
                    className="border border-slate-300 rounded-lg px-3 py-2 text-sm">
                    <option value="">All authors</option>
                    <option value="automatic">Automatic</option>
                    <option value="user">User</option>
                    <option value="ai">AI assistant</option>
                </select>
            )}

            {shown && (tab === 'records'
                ? <RecordsTable items={shown.items} canWrite={canWrite} onCancel={cancel} onCheckpoints={(r) => setCheckpointsOf(r.id)} emptyText={query ? 'No matches.' : undefined} />
                : <CommitsTable items={shown.items} canWrite={canWrite} onLink={setLinking} />)}

            {shown && (
                <div className="flex items-center gap-3 text-sm text-slate-600">
                    <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                    <span>Page {page + 1} of {pages}</span>
                    <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
                </div>
            )}

            {report && <WeeklyReport report={report} />}
        </div>
        {checkpointRecord && (
            <CheckpointsModal key={checkpointsOf} record={checkpointRecord} canWrite={canWrite} onTake={takeCheckpoints} onClose={() => setCheckpointsOf(null)} />
        )}
        {creating && <ChangeForm onClose={() => setCreating(false)} onCreated={() => { setCreating(false); load(); }} />}
        {linking && <LinkModal commit={linking} onClose={() => setLinking(null)} onLinked={() => { setLinking(null); load(); }} />}
        {confirmDialog}
        </>
    );
}

export default ChangeControl;

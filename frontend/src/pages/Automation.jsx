import { useCallback, useEffect, useState } from 'react';
import { Play, RefreshCw } from 'lucide-react';
import AutomationService, { errorDetail } from '../services/automation';
import { useAuth } from '../context/AuthContext';

const PAGE_SIZE = 25;
const PLAYBOOKS = [{ value: 'zr_show_version', label: 'zr_show_version: show the software version' }];
const SUPPORTED = ['ios', 'nxos', 'aoscx', 'routeros', 'moxa'];
const inputCls = 'border border-slate-300 rounded-lg px-3 py-2 text-sm';
const STATE_CLS = {
    successful: 'bg-emerald-100 text-emerald-700',
    failed: 'bg-rose-100 text-rose-700',
    error: 'bg-rose-100 text-rose-700',
    timeout: 'bg-amber-100 text-amber-700',
    running: 'bg-blue-100 text-blue-700',
    pending: 'bg-slate-100 text-slate-600',
};

const when = (value) => (value ? value.replace('T', ' ').slice(0, 19) : '-');

function Badge({ state }) {
    return <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${STATE_CLS[state] || STATE_CLS.pending}`}>{state}</span>;
}

function RunForm({ onCreated }) {
    const [nas, setNas] = useState([]);
    const [playbook, setPlaybook] = useState(PLAYBOOKS[0].value);
    const [selected, setSelected] = useState([]);
    const [purpose, setPurpose] = useState('');
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        AutomationService.listNas({ limit: 200 })
            .then((data) => setNas(data.items.filter((n) => n.managed && n.credential_profile_id && SUPPORTED.includes(n.model))))
            .catch(() => setNas([]));
    }, []);

    const toggle = (id) => setSelected((cur) => (cur.includes(id) ? cur.filter((i) => i !== id) : [...cur, id]));

    const submit = async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
            const run = await AutomationService.createRun({ playbook, nas_ids: selected, purpose });
            setError(null);
            setSelected([]);
            setPurpose('');
            onCreated(run);
        } catch (err) {
            setError(errorDetail(err, 'Could not request the run'));
        } finally {
            setBusy(false);
        }
    };

    return (
        <form onSubmit={submit} aria-label="Run playbook" className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <h2 className="font-semibold text-slate-700">Run a playbook</h2>
            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2 text-sm">{error}</div>}
            <label className="block text-sm text-slate-600">
                <span className="block mb-1">Playbook</span>
                <select className={inputCls} value={playbook} onChange={(e) => setPlaybook(e.target.value)}>
                    {PLAYBOOKS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
                </select>
            </label>
            <label className="block text-sm text-slate-600">
                <span className="block mb-1">Purpose</span>
                <input className={`${inputCls} w-full`} maxLength={200} value={purpose} onChange={(e) => setPurpose(e.target.value)} />
            </label>
            <fieldset className="text-sm text-slate-600">
                <legend className="mb-1">Target devices</legend>
                <div className="max-h-48 overflow-auto grid grid-cols-1 md:grid-cols-2 gap-1">
                    {nas.map((n) => (
                        <label key={n.nas_id} className="flex items-center gap-2">
                            <input type="checkbox" checked={selected.includes(n.nas_id)} onChange={() => toggle(n.nas_id)} />
                            {n.shortname || n.nasname} <span className="text-slate-400">({n.model})</span>
                        </label>
                    ))}
                    {nas.length === 0 && <span className="text-slate-400">No device with a supported platform and credentials.</span>}
                </div>
            </fieldset>
            <button type="submit" disabled={busy || selected.length === 0 || !purpose.trim()}
                className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                <Play size={14} /> Run
            </button>
        </form>
    );
}

function RunDetail({ run }) {
    return (
        <section aria-label="Run detail" className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <h2 className="font-semibold text-slate-700">Run #{run.id} <Badge state={run.state} /></h2>
            {run.error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2 text-sm">{run.error}</div>}
            <table className="w-full text-sm">
                <thead><tr className="text-left text-slate-500"><th className="py-1">Device</th><th>Result</th><th>Message</th></tr></thead>
                <tbody>
                    {(run.host_results || []).map((h) => (
                        <tr key={h.nas_id} className="border-t border-slate-100">
                            <td className="py-1">{h.name}</td>
                            <td>{h.status}</td>
                            <td className="text-slate-600">{h.msg}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
            <div>
                <div className="text-sm text-slate-500 mb-1">Output (secrets masked)</div>
                <pre className="bg-slate-900 text-slate-100 rounded-lg p-3 text-xs overflow-auto max-h-96">{run.output || ''}</pre>
            </div>
        </section>
    );
}

/**
 * Automation (#274): Ansible runs against the registered NAS.
 * Mounted behind ModuleGuard module="credential_rotation".
 */
function Automation() {
    const { role } = useAuth();
    const [data, setData] = useState(null);
    const [page, setPage] = useState(0);
    const [detail, setDetail] = useState(null);
    const [error, setError] = useState(null);

    const load = useCallback(async () => {
        try {
            setData(await AutomationService.listRuns({ skip: page * PAGE_SIZE, limit: PAGE_SIZE }));
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not load the runs'));
        }
    }, [page]);

    useEffect(() => { load(); }, [load]);

    const open = async (id) => {
        try {
            setDetail(await AutomationService.getRun(id));
        } catch (err) {
            setError(errorDetail(err, 'Could not load the run'));
        }
    };

    const created = (run) => { setDetail(run); load(); };
    const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

    return (
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <Play className="text-blue-600" />
                <div>
                    <h1 className="text-2xl font-bold text-slate-800">Automation</h1>
                    <p className="text-slate-500 text-sm">Ansible playbook runs against the registered devices. Credentials are never stored.</p>
                </div>
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            {role === 'superadmin' && <RunForm onCreated={created} />}

            <div className="flex items-center gap-4">
                <button type="button" onClick={load} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <RefreshCw size={14} /> Refresh
                </button>
            </div>

            {data && (
                <table className="w-full text-sm bg-white rounded-xl border border-slate-200">
                    <thead>
                        <tr className="text-left text-slate-500">
                            <th className="p-2">Run</th><th>State</th><th>Playbook</th><th>Requested by</th><th>Targets</th><th>Created</th><th>Finished</th>
                        </tr>
                    </thead>
                    <tbody>
                        {data.items.map((r) => (
                            <tr key={r.id} className="border-t border-slate-100">
                                <td className="p-2">
                                    <button type="button" className="text-blue-600 hover:underline" onClick={() => open(r.id)}>#{r.id}</button>
                                </td>
                                <td><Badge state={r.state} /></td>
                                <td>{r.playbook}</td>
                                <td>{r.requested_by}</td>
                                <td>{r.target_nas_ids.length}</td>
                                <td>{when(r.created_at)}</td>
                                <td>{when(r.finished_at)}</td>
                            </tr>
                        ))}
                        {data.items.length === 0 && (
                            <tr><td colSpan={7} className="p-4 text-center text-slate-400">No runs yet.</td></tr>
                        )}
                    </tbody>
                </table>
            )}

            {data && (
                <div className="flex items-center gap-3 text-sm text-slate-600">
                    <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                    <span>Page {page + 1} of {pages}</span>
                    <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
                </div>
            )}

            {detail && <RunDetail run={detail} />}
        </div>
    );
}

export default Automation;

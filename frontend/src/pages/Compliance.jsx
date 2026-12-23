import { useCallback, useEffect, useRef, useState } from 'react';
import { ListChecks, Plus, RefreshCw } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import useConfirm from '../hooks/useConfirm';
import useDebouncedSearch from '../hooks/useDebouncedSearch';
import ComplianceService from '../services/compliance';
import { errorDetail } from '../services/configBackup';
import DevicesTable, { STATUSES } from '../components/compliance/DevicesTable';
import ExceptionForm from '../components/compliance/ExceptionForm';
import RuleForm from '../components/compliance/RuleForm';
import RulesTable from '../components/compliance/RulesTable';
import WeeklyReport from '../components/compliance/WeeklyReport';

const PAGE_SIZE = 25;
const TABS = [['devices', 'Devices'], ['rules', 'Rules']];

/**
 * Compliance (#273): devices that break the rules of their category, the rules and the weekly share.
 * Mounted behind ModuleGuard module="compliance".
 */
function Compliance() {
    const { hasRole } = useAuth();
    const canWrite = hasRole(['superadmin', 'admin']);
    const [tab, setTab] = useState('devices');
    const [page, setPage] = useState(0);
    const [status, setStatus] = useState(null);
    const { search, setSearch, query } = useDebouncedSearch(setPage);
    const [devices, setDevices] = useState(null); // { items, total, counts }
    const [weeks, setWeeks] = useState(null);
    const [rules, setRules] = useState(null);
    const [error, setError] = useState(null);
    const [editing, setEditing] = useState(null); // {} for a new rule
    const [accepting, setAccepting] = useState(null); // { device, violation }
    const { ask, confirmDialog } = useConfirm();
    const lastRequest = useRef(0);

    const load = useCallback(async () => {
        const request = ++lastRequest.current; // only the newest answer is shown
        const params = { skip: page * PAGE_SIZE, limit: PAGE_SIZE };
        if (query) params.q = query;
        if (status) params.status = status;
        try {
            const [list, report, all] = await Promise.all([
                ComplianceService.listDevices(params), ComplianceService.report(), ComplianceService.listRules(),
            ]);
            if (request !== lastRequest.current) return;
            setDevices(list);
            setWeeks(report.weeks);
            setRules(all);
            setError(null);
        } catch (err) {
            if (request === lastRequest.current) setError(errorDetail(err, 'Could not load the compliance data'));
        }
    }, [page, query, status]);

    useEffect(() => { load(); }, [load]);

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

    const remove = (rule) => ask({
        title: `Delete rule ${rule.name}`,
        body: 'Devices are no longer checked against it, and what it found and its exceptions are deleted. To stop checking it for a while, edit it instead.',
        confirmLabel: 'Delete rule',
        onConfirm: () => run(() => ComplianceService.deleteRule(rule.id), 'Could not delete the rule'),
    });

    const endException = (device, violation) => ask({
        title: `End exception of ${device.shortname || device.nasname}`,
        body: `The rule ${violation.name} counts again for this device.`,
        confirmLabel: 'End exception',
        onConfirm: () => run(() => ComplianceService.endException(device.nas_id, violation.rule_id), 'Could not end the exception'),
    });

    const pages = devices ? Math.max(1, Math.ceil(devices.total / PAGE_SIZE)) : 1;
    const emptyText = query || status ? 'No matches.' : 'No device has rules yet. Add rules for its NAS category.';

    // The dialogs stay outside the spaced column, or its margin moves their backdrop.
    return (
        <>
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <ListChecks className="text-blue-600" />
                <div className="flex-1">
                    <h1 className="text-2xl font-bold text-slate-800">Compliance</h1>
                    <p className="text-slate-500 text-sm">The last backup of each device against the rules of its category. Changes are checked within a minute.</p>
                </div>
                <button type="button" onClick={load} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <RefreshCw size={14} /> Refresh
                </button>
                {canWrite && (
                    <button type="button" onClick={() => setEditing({})} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-blue-600 text-white">
                        <Plus size={14} /> New rule
                    </button>
                )}
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            <div role="tablist" aria-label="Compliance" className="flex gap-2 border-b border-slate-200">
                {TABS.map(([key, label]) => (
                    <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)}
                        className={`px-4 py-2 text-sm border-b-2 ${tab === key ? 'border-blue-600 text-blue-700 font-medium' : 'border-transparent text-slate-600'}`}>
                        {label}
                    </button>
                ))}
            </div>

            {tab === 'rules' && rules && <RulesTable items={rules} canWrite={canWrite} onEdit={setEditing} onDelete={remove} />}

            {tab === 'devices' && (
                <>
                    <div className="flex flex-wrap items-center gap-2">
                        <input type="search" aria-label="Search devices" maxLength={128} value={search} onChange={(e) => setSearch(e.target.value)}
                            placeholder="Search NAS, category, model, broken rule…" className="border border-slate-300 rounded-lg px-3 py-2 text-sm w-full max-w-md" />
                        {devices && Object.entries(STATUSES).map(([key, s]) => (
                            <button key={key} type="button" title={s.help} aria-pressed={status === key}
                                onClick={() => { setStatus(status === key ? null : key); setPage(0); }}
                                className={`rounded-full px-3 py-1 text-xs ${s.badge} ${status === key ? 'ring-2 ring-blue-500' : ''}`}>
                                {s.label}: {devices.counts[key]}
                            </button>
                        ))}
                    </div>
                    {devices && (
                        <>
                            <DevicesTable items={devices.items} emptyText={emptyText} canWrite={canWrite}
                                onAccept={(device, violation) => setAccepting({ device, violation })} onEnd={endException} />
                            <div className="flex items-center gap-3 text-sm text-slate-600">
                                <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                                <span>Page {page + 1} of {pages}</span>
                                <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
                            </div>
                        </>
                    )}
                    {weeks && <WeeklyReport weeks={weeks} />}
                </>
            )}
        </div>
        {editing && (
            <RuleForm rule={editing.id ? editing : null} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load(); }} />
        )}
        {accepting && (
            <ExceptionForm {...accepting} onClose={() => setAccepting(null)} onSaved={() => { setAccepting(null); load(); }} />
        )}
        {confirmDialog}
        </>
    );
}

export default Compliance;

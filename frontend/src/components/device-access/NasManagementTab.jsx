import { useCallback, useEffect, useRef, useState } from 'react';
import { Pencil, Download } from 'lucide-react';
import useDebouncedSearch from '../../hooks/useDebouncedSearch';
import DeviceAccessService, { errorDetail } from '../../services/deviceAccess';
import useConfirm from '../../hooks/useConfirm';
import HostKeyCell from './HostKeyCell';
import { Field, inputCls } from './Field';
import VendorModelFields, { unsupportedText } from './VendorModelFields';

const PAGE = 25;
function AutomationBadge({ row, platforms }) {
    if (!row.managed) return null;
    if (!row.automation_supported) {
        return <span title={unsupportedText(platforms)} className="whitespace-nowrap px-2 py-0.5 rounded-full text-xs font-medium bg-amber-100 text-amber-700">Unsupported model</span>;
    }
    if (!row.credential_profile_id) {
        return <span className="whitespace-nowrap px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-600">No credential profile</span>;
    }
    return <span className="whitespace-nowrap px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-100 text-emerald-700">Supported</span>;
}

function NasEditModal({ row, platforms, profiles, onClose, onSaved, onError }) {
    const [f, setF] = useState({
        vendor: row.vendor || '', model: row.model || '', mgmt_ip: row.mgmt_ip || '',
        protocol: row.protocol || 'ssh', port: row.port ?? '',
        credential_profile_id: row.credential_profile_id ?? '',
        backup_enabled: row.backup_enabled ?? false,
    });
    const { ask, confirmDialog } = useConfirm();
    const set = (k, v) => setF((s) => ({ ...s, [k]: v }));

    const save = async (e) => {
        e.preventDefault();
        const body = {
            vendor: f.vendor, model: f.model, protocol: f.protocol, backup_enabled: f.backup_enabled,
            mgmt_ip: f.mgmt_ip || null,
            port: f.port === '' ? null : Number(f.port),
            credential_profile_id: f.credential_profile_id === '' ? null : Number(f.credential_profile_id),
        };
        try {
            await DeviceAccessService.updateNas(row.nas_id, body);
            onError(null);
            onSaved();
        } catch (err) {
            onError(errorDetail(err, 'Could not save the management data'));
        }
    };

    const remove = async () => {
        try {
            await DeviceAccessService.removeNas(row.nas_id);
            onError(null);
            onSaved();
        } catch (err) {
            onError(errorDetail(err, 'Could not remove the management data'));
        }
    };

    return (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <form onSubmit={save} role="dialog" aria-label={`Manage ${row.nasname}`}
                className="bg-white rounded-xl p-6 w-full max-w-lg space-y-4">
                <h2 className="text-lg font-semibold text-slate-800">Management data: {row.nasname}</h2>
                <div className="grid grid-cols-2 gap-4">
                    <VendorModelFields idPrefix="na" vendor={f.vendor} model={f.model} platforms={platforms} onChange={(v) => setF((s) => ({ ...s, ...v }))} />
                    <Field id="na-ip" label="Management IP"><input id="na-ip" className={inputCls} placeholder={row.nasname} value={f.mgmt_ip} onChange={(e) => set('mgmt_ip', e.target.value)} /></Field>
                    <Field id="na-proto" label="Protocol">
                        <select id="na-proto" className={inputCls} value={f.protocol} onChange={(e) => set('protocol', e.target.value)}>
                            <option value="ssh">SSH</option><option value="telnet">Telnet</option><option value="https">HTTPS (Cambium ePMP)</option>
                        </select>
                    </Field>
                    <Field id="na-port" label="Port"><input id="na-port" type="number" min="1" max="65535" className={inputCls} placeholder="Default" value={f.port} onChange={(e) => set('port', e.target.value)} /></Field>
                    <Field id="na-profile" label="Credential profile">
                        <select id="na-profile" className={inputCls} value={f.credential_profile_id} onChange={(e) => set('credential_profile_id', e.target.value)}>
                            <option value="">None</option>
                            {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                        </select>
                    </Field>
                </div>
                <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" checked={f.backup_enabled} onChange={(e) => set('backup_enabled', e.target.checked)} />
                    Backup enabled
                </label>
                <div className="flex items-center justify-between">
                    <div className="flex gap-2">
                        <button type="submit" className="bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700">Save</button>
                        <button type="button" onClick={onClose} className="px-4 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">Cancel</button>
                    </div>
                    {row.managed && (
                        <button type="button" onClick={() => ask({
                            title: 'Remove management data',
                            confirmLabel: 'Remove',
                            body: <p>Remove the management data of <strong>{row.nasname}</strong>? Its backups and automation stop. The NAS itself is kept.</p>,
                            onConfirm: remove,
                        })} title="The NAS itself is kept" className="text-sm text-rose-600 hover:underline">
                            Remove management data
                        </button>
                    )}
                </div>
                {row.managed && <p className="text-xs text-slate-500">Removing management data keeps the NAS itself.</p>}
            </form>
            {confirmDialog}
        </div>
    );
}

/** Assigns to the `selected` NAS ids, or to a category when there are none. */
function BulkPanel({ selected = [], categories, platforms, profiles, onDone, onError }) {
    const bySelection = selected.length > 0;
    const [b, setB] = useState({ category_id: '', vendor: '', model: '', protocol: '', port: '', credential_profile_id: '', backup_enabled: '' });
    const [result, setResult] = useState(null);
    const { ask, confirmDialog } = useConfirm();
    const set = (k, v) => setB((s) => ({ ...s, [k]: v }));

    const submit = (e) => {
        e.preventDefault();
        const body = bySelection ? { nas_ids: selected } : { category_id: Number(b.category_id) };
        if (b.vendor) body.vendor = b.vendor;
        if (b.model) body.model = b.model;
        if (b.protocol) body.protocol = b.protocol;
        if (b.port !== '') body.port = Number(b.port);
        if (b.credential_profile_id !== '') body.credential_profile_id = Number(b.credential_profile_id);
        if (b.backup_enabled !== '') body.backup_enabled = b.backup_enabled === 'true';

        const profile = profiles.find((p) => p.id === body.credential_profile_id);
        const changes = [
            ['vendor', body.vendor], ['model', body.model], ['protocol', body.protocol], ['port', body.port],
            ['credential profile', profile?.name],
            ['backup', body.backup_enabled === undefined ? undefined : (body.backup_enabled ? 'enabled' : 'disabled')],
        ].filter(([, v]) => v !== undefined);
        const category = categories.find((c) => c.id === body.category_id);
        const target = bySelection ? `the ${selected.length} selected NAS`
            : `every NAS of ${category?.name ?? 'the category'}${category?.nas_count == null ? '' : ` (${category.nas_count})`}`;
        ask({
            title: bySelection ? `Change ${selected.length} NAS` : 'Change a whole category',
            confirmLabel: 'Apply',
            danger: false,
            body: (
                <>
                    <p>This replaces the current values on {target}:</p>
                    <ul className="list-disc pl-5">{changes.map(([k, v]) => <li key={k}>{k}: <strong>{v}</strong></li>)}</ul>
                </>
            ),
            onConfirm: () => apply(body),
        });
    };

    const apply = async (body) => {
        try {
            setResult(await DeviceAccessService.bulkAssign(body));
            onError(null);
            onDone();
        } catch (err) {
            setResult(null);
            onError(errorDetail(err, 'Bulk assignment failed'));
        }
    };

    return (
        <form onSubmit={submit} className="bg-white border border-slate-200 rounded-xl p-5 space-y-3">
            <h3 className="font-semibold text-slate-800">{bySelection ? 'Assign to the selected NAS' : 'Bulk assign by category'}</h3>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                {!bySelection && <Field id="bk-cat" label="Bulk category">
                    <select id="bk-cat" required className={inputCls} value={b.category_id} onChange={(e) => set('category_id', e.target.value)}>
                        <option value="">Select…</option>
                        {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                </Field>}
                <VendorModelFields idPrefix="bk" bulk vendor={b.vendor} model={b.model} platforms={platforms} onChange={(v) => setB((s) => ({ ...s, ...v }))} />
                <Field id="bk-proto" label="Bulk protocol">
                    <select id="bk-proto" className={inputCls} value={b.protocol} onChange={(e) => set('protocol', e.target.value)}>
                        <option value="">Unchanged</option><option value="ssh">SSH</option><option value="telnet">Telnet</option><option value="https">HTTPS (Cambium ePMP)</option>
                    </select>
                </Field>
                <Field id="bk-port" label="Bulk port"><input id="bk-port" type="number" className={inputCls} value={b.port} onChange={(e) => set('port', e.target.value)} /></Field>
                <Field id="bk-prof" label="Bulk credential profile">
                    <select id="bk-prof" className={inputCls} value={b.credential_profile_id} onChange={(e) => set('credential_profile_id', e.target.value)}>
                        <option value="">Unchanged</option>
                        {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                </Field>
                <Field id="bk-backup" label="Bulk backup">
                    <select id="bk-backup" className={inputCls} value={b.backup_enabled} onChange={(e) => set('backup_enabled', e.target.value)}>
                        <option value="">Unchanged</option><option value="true">Enabled</option><option value="false">Disabled</option>
                    </select>
                </Field>
            </div>
            <button type="submit" className="bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700">{bySelection ? `Apply to ${selected.length} selected NAS` : 'Apply to category'}</button>
            {result && <p className="text-sm text-emerald-700">Updated: {result.updated} · Created: {result.created}</p>}
            {result?.warnings?.map((w) => <p key={w} className="text-sm text-amber-700">{w}</p>)}
            {confirmDialog}
        </form>
    );
}

function CsvPanel({ onDone, onError }) {
    const [file, setFile] = useState(null);
    const [dryRun, setDryRun] = useState(false);
    const [result, setResult] = useState(null);
    const [busy, setBusy] = useState(false);

    const run = async () => {
        if (!file) return;
        setBusy(true);
        try {
            const r = await DeviceAccessService.bulkCsv(file, { dryRun });
            setResult(r);
            onError(null);
            if (!r.dry_run) onDone();
        } catch (err) {
            setResult(null);
            onError(errorDetail(err, 'CSV import failed'));
        } finally {
            setBusy(false);
        }
    };

    const template = async () => {
        try {
            const blob = await DeviceAccessService.downloadBulkTemplate();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'device_access_template.csv';
            document.body.appendChild(a);
            a.click();
            a.remove();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            onError(errorDetail(err, 'Template download failed'));
        }
    };

    return (
        <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-3">
            <div className="flex items-center justify-between">
                <h3 className="font-semibold text-slate-800">Import from CSV</h3>
                <button type="button" onClick={template} className="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline">
                    <Download size={12} /> Download template
                </button>
            </div>
            <div className="flex flex-wrap items-center gap-4">
                <label htmlFor="csv-file" className="text-sm font-medium text-slate-700">CSV file</label>
                <input id="csv-file" type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] || null)} className="text-sm" />
                <label className="flex items-center gap-2 text-sm text-slate-600">
                    <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
                    Validate only (dry run)
                </label>
                <button type="button" disabled={!file || busy} onClick={run} className="bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700 disabled:opacity-50">
                    {busy ? 'Processing…' : (dryRun ? 'Validate' : 'Import')}
                </button>
            </div>
            {result && (
                <div className="text-sm space-y-2">
                    <p className="text-slate-700">
                        {result.dry_run
                            ? `Dry run: would create ${result.created}, would update ${result.updated}`
                            : `Created: ${result.created} · Updated: ${result.updated}`}
                    </p>
                    {result.errors?.length > 0 && (
                        <table className="w-full text-sm border border-rose-200">
                            <thead className="bg-rose-50 text-rose-700 text-left">
                                <tr><th className="px-3 py-2">Row</th><th className="px-3 py-2">NAS</th><th className="px-3 py-2">Error</th></tr>
                            </thead>
                            <tbody>
                                {result.errors.map((er, i) => (
                                    <tr key={i} className="border-t border-rose-100">
                                        <td className="px-3 py-2">{er.row}</td>
                                        <td className="px-3 py-2">{er.nasname}</td>
                                        <td className="px-3 py-2 text-rose-700">{er.error}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    )}
                    {result.warnings?.length > 0 && (
                        <table className="w-full text-sm border border-amber-200">
                            <thead className="bg-amber-50 text-amber-700 text-left">
                                <tr><th className="px-3 py-2">Row</th><th className="px-3 py-2">NAS</th><th className="px-3 py-2">Warning (the row is not skipped)</th></tr>
                            </thead>
                            <tbody>
                                {result.warnings.map((w) => (
                                    <tr key={w.row} className="border-t border-amber-100">
                                        <td className="px-3 py-2">{w.row}</td>
                                        <td className="px-3 py-2">{w.nasname}</td>
                                        <td className="px-3 py-2 text-amber-700">{w.warning}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    )}
                </div>
            )}
        </div>
    );
}

function NasManagementTab({ onError }) {
    const [data, setData] = useState({ items: [], total: 0 });
    const [categories, setCategories] = useState([]);
    const [profiles, setProfiles] = useState([]);
    const [categoryId, setCategoryId] = useState('');
    const [page, setPage] = useState(0);
    const { search, setSearch, query } = useDebouncedSearch(setPage);
    const [selected, setSelected] = useState([]); // NAS ids, kept while filtering and paging
    const lastRequest = useRef(0);
    const [editing, setEditing] = useState(null);

    const load = useCallback(async () => {
        const request = ++lastRequest.current; // only the newest answer is shown
        try {
            const params = { skip: page * PAGE, limit: PAGE };
            if (categoryId) params.category_id = categoryId;
            if (query) params.q = query;
            const fresh = await DeviceAccessService.listNas(params);
            if (request !== lastRequest.current) return;
            setData(fresh);
            onError(null);
        } catch (err) {
            if (request !== lastRequest.current) return;
            onError(errorDetail(err, 'Could not load NAS management data'));
        }
    }, [categoryId, page, query, onError]);

    useEffect(() => { load(); }, [load]);
    useEffect(() => {
        DeviceAccessService.listCategories().then(setCategories).catch(() => setCategories([]));
        DeviceAccessService.listProfiles().then(setProfiles).catch(() => setProfiles([]));
    }, []);

    const platforms = data.automation_platforms || [];
    const pages = Math.max(1, Math.ceil(data.total / PAGE));
    const pageIds = data.items.map((r) => r.nas_id);
    const pageSelected = pageIds.length > 0 && pageIds.every((id) => selected.includes(id));

    const add = (ids) => setSelected((cur) => [...new Set([...cur, ...ids])]);
    const remove = (ids) => setSelected((cur) => cur.filter((id) => !ids.includes(id)));

    // Every NAS of the current filters, not only the page.
    const selectAll = async () => {
        const params = {};
        if (categoryId) params.category_id = categoryId;
        if (query) params.q = query;
        try {
            add((await DeviceAccessService.listAllNas(params)).map((r) => r.nas_id));
            onError(null);
        } catch (err) {
            onError(errorDetail(err, 'Could not select the NAS'));
        }
    };

    const bulk = (
        <BulkPanel key={selected.length > 0 ? 'selection' : 'category'} selected={selected} categories={categories}
            platforms={platforms} profiles={profiles} onDone={load} onError={onError} />
    );

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3">
                <label htmlFor="nas-cat" className="text-sm font-medium text-slate-700">Category</label>
                <select id="nas-cat" className="border border-slate-300 rounded-lg px-3 py-2 text-sm" value={categoryId}
                    onChange={(e) => { setCategoryId(e.target.value); setPage(0); }}>
                    <option value="">All categories</option>
                    {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
                <input type="search" aria-label="Search NAS" maxLength={128} value={search} onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search name, IP, vendor, model, profile…"
                    className="flex-1 max-w-md border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </div>

            <div className="flex flex-wrap items-center gap-3 text-sm text-slate-600">
                <span>{selected.length} selected</span>
                <button type="button" onClick={selectAll} disabled={data.total === 0} className="px-3 py-1 rounded bg-slate-100 hover:bg-slate-200 disabled:opacity-50">Select all {data.total}</button>
                {selected.length > 0 && <button type="button" onClick={() => setSelected([])} className="px-3 py-1 rounded bg-slate-100 hover:bg-slate-200">Clear selection</button>}
                {selected.length === 0 && <span className="text-slate-500">Select NAS to assign vendor, model, credential profile or backup to all of them at once.</span>}
            </div>

            {selected.length > 0 && bulk}

            <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                <table className="w-full text-sm">
                    <thead className="bg-slate-50 text-slate-600 text-left">
                        <tr>
                            <th className="pl-4 py-3">
                                <input type="checkbox" aria-label="Select this page" checked={pageSelected}
                                    onChange={() => (pageSelected ? remove(pageIds) : add(pageIds))} />
                            </th>
                            {['NAS', 'Category', 'Managed', 'Vendor', 'Model', 'Automation', 'Mgmt IP', 'Protocol', 'Port', 'Credential profile', 'Backup', 'SSH host key', ''].map((h, i) => (
                                <th key={i} className="px-4 py-3">{h}</th>
                            ))}
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                        {data.items.map((r) => (
                            <tr key={r.nas_id} className={selected.includes(r.nas_id) ? 'bg-blue-50' : ''}>
                                <td className="pl-4 py-3">
                                    <input type="checkbox" aria-label={`Select ${r.nasname}`} checked={selected.includes(r.nas_id)}
                                        onChange={() => (selected.includes(r.nas_id) ? remove([r.nas_id]) : add([r.nas_id]))} />
                                </td>
                                <td className="px-4 py-3"><div className="font-medium text-slate-800">{r.shortname}</div><div className="text-xs text-slate-500">{r.nasname}</div></td>
                                <td className="px-4 py-3">{r.category_name}</td>
                                <td className="px-4 py-3">{r.managed ? 'Managed' : 'Not managed'}</td>
                                <td className="px-4 py-3">{r.vendor}</td>
                                <td className="px-4 py-3">{r.model}</td>
                                <td className="px-4 py-3"><AutomationBadge row={r} platforms={platforms} /></td>
                                <td className="px-4 py-3">{r.effective_mgmt_ip}</td>
                                <td className="px-4 py-3">{r.protocol}</td>
                                <td className="px-4 py-3">{r.effective_port}</td>
                                <td className="px-4 py-3">{r.credential_profile_name}</td>
                                <td className="px-4 py-3">{r.managed ? (r.backup_enabled ? 'Yes' : 'No') : ''}</td>
                                <td className="px-4 py-3"><HostKeyCell hostKey={r.host_key} /></td>
                                <td className="px-4 py-3">
                                    <button type="button" aria-label={`Edit ${r.nasname}`} onClick={() => setEditing(r)} className="p-1.5 text-slate-500 hover:text-blue-600"><Pencil size={16} /></button>
                                </td>
                            </tr>
                        ))}
                        {data.items.length === 0 && <tr><td colSpan={14} className="px-4 py-3 text-slate-500">{query ? 'No matches.' : 'No NAS found.'}</td></tr>}
                    </tbody>
                </table>
            </div>

            <div className="flex items-center gap-3 text-sm text-slate-600">
                <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Previous</button>
                <span>Page {page + 1} of {pages} · {data.total} NAS</span>
                <button type="button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)} className="px-3 py-1 rounded bg-slate-100 disabled:opacity-50">Next</button>
            </div>

            {selected.length === 0 && bulk}
            <CsvPanel onDone={load} onError={onError} />

            {editing && (
                <NasEditModal row={editing} platforms={platforms} profiles={profiles} onError={onError}
                    onClose={() => setEditing(null)}
                    onSaved={() => { setEditing(null); load(); }} />
            )}
        </div>
    );
}

export default NasManagementTab;

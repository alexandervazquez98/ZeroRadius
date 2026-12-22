import { useCallback, useEffect, useState } from 'react';
import { Plus, Pencil, Trash2 } from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import DeviceAccessService, { errorDetail } from '../../services/deviceAccess';

const EMPTY = { name: '', description: '', username: '', password: '', enable_secret: '', clear_enable: false };
const inputCls = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';

const yesNo = (flag) => (flag ? 'Yes' : 'No');

/** Name, description and the set/unset columns; never the username or a secret. */
function matches(profile, search) {
    const text = search.trim().toLowerCase();
    if (!text) return true;
    return [profile.name, profile.description].some((v) => (v || '').toLowerCase().includes(text))
        || [profile.has_password, profile.has_enable_secret].some((flag) => yesNo(flag).toLowerCase() === text);
}

/**
 * Credential profiles. Secrets are write-only: the form never receives them,
 * starts empty and is wiped as soon as it is submitted or closed.
 */
function CredentialProfilesTab({ onError }) {
    const { hasRole } = useAuth();
    const canWrite = hasRole(['superadmin']);
    const [profiles, setProfiles] = useState([]);
    const [loading, setLoading] = useState(true);
    const [form, setForm] = useState(null); // null = closed; { id?, ...fields }
    const [confirmId, setConfirmId] = useState(null);
    const [saving, setSaving] = useState(false);
    const [search, setSearch] = useState('');

    const load = useCallback(async () => {
        try {
            setProfiles(await DeviceAccessService.listProfiles());
            onError(null);
        } catch (err) {
            onError(errorDetail(err, 'Could not load credential profiles'));
        } finally {
            setLoading(false);
        }
    }, [onError]);

    useEffect(() => { load(); }, [load]);

    const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

    const submit = async (e) => {
        e.preventDefault();
        const { id, name, description, username, password, enable_secret, clear_enable } = form;
        const body = { name, description, username };
        if (password) body.password = password;
        if (clear_enable) body.enable_secret = '';
        else if (enable_secret) body.enable_secret = enable_secret;
        setSaving(true);
        try {
            if (id) await DeviceAccessService.updateProfile(id, body);
            else await DeviceAccessService.createProfile(body);
            setForm(null); // drops every typed secret from state
            onError(null);
            await load();
        } catch (err) {
            onError(errorDetail(err, 'Could not save the profile'));
        } finally {
            setSaving(false);
        }
    };

    const remove = async (id) => {
        try {
            await DeviceAccessService.deleteProfile(id);
            onError(null);
            await load();
        } catch (err) {
            onError(errorDetail(err, 'Could not delete the profile'));
        } finally {
            setConfirmId(null);
        }
    };

    const openEdit = (p) => setForm({ ...EMPTY, id: p.id, name: p.name, description: p.description || '', username: p.username });

    const shown = profiles.filter((p) => matches(p, search));

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3">
                {canWrite && (
                    <button type="button" onClick={() => setForm({ ...EMPTY })}
                        className="inline-flex items-center gap-2 bg-blue-600 text-white px-3 py-2 rounded-lg text-sm hover:bg-blue-700">
                        <Plus size={16} /> New profile
                    </button>
                )}
                <input type="search" aria-label="Search profiles" value={search} onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search name or description…"
                    className="flex-1 max-w-md border border-slate-300 rounded-lg px-3 py-2 text-sm" />
            </div>

            {form && (
                <form onSubmit={submit} autoComplete="off" className="bg-white border border-slate-200 rounded-xl p-5 grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                        <label htmlFor="cp-name" className="block text-sm font-medium text-slate-700 mb-1">Name</label>
                        <input id="cp-name" required className={inputCls} value={form.name} onChange={(e) => set('name', e.target.value)} />
                    </div>
                    <div>
                        <label htmlFor="cp-desc" className="block text-sm font-medium text-slate-700 mb-1">Description</label>
                        <input id="cp-desc" className={inputCls} value={form.description} onChange={(e) => set('description', e.target.value)} />
                    </div>
                    <div>
                        <label htmlFor="cp-user" className="block text-sm font-medium text-slate-700 mb-1">Username</label>
                        <input id="cp-user" required className={inputCls} autoComplete="off" value={form.username} onChange={(e) => set('username', e.target.value)} />
                    </div>
                    <div>
                        <label htmlFor="cp-pass" className="block text-sm font-medium text-slate-700 mb-1">Password</label>
                        <input id="cp-pass" type="password" autoComplete="new-password" className={inputCls}
                            required={!form.id} placeholder={form.id ? 'Leave empty to keep the current one' : ''}
                            value={form.password} onChange={(e) => set('password', e.target.value)} />
                    </div>
                    <div>
                        <label htmlFor="cp-enable" className="block text-sm font-medium text-slate-700 mb-1">Enable secret</label>
                        <input id="cp-enable" type="password" autoComplete="new-password" className={inputCls}
                            disabled={form.clear_enable}
                            placeholder={form.id ? 'Leave empty to keep the current one' : 'Optional'}
                            value={form.enable_secret} onChange={(e) => set('enable_secret', e.target.value)} />
                        {form.id && (
                            <label className="mt-2 flex items-center gap-2 text-sm text-slate-600">
                                <input type="checkbox" checked={form.clear_enable} onChange={(e) => set('clear_enable', e.target.checked)} />
                                Clear enable secret
                            </label>
                        )}
                    </div>
                    <div className="md:col-span-2 flex gap-2">
                        <button type="submit" disabled={saving} className="bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700 disabled:opacity-50">Save profile</button>
                        <button type="button" onClick={() => setForm(null)} className="px-4 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">Cancel</button>
                    </div>
                </form>
            )}

            <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                <table className="w-full text-sm">
                    <thead className="bg-slate-50 text-slate-600 text-left">
                        <tr>
                            <th className="px-4 py-3">Name</th><th className="px-4 py-3">Description</th>
                            <th className="px-4 py-3">Username</th><th className="px-4 py-3">Password set</th>
                            <th className="px-4 py-3">Enable secret set</th><th className="px-4 py-3">NAS</th>
                            <th className="px-4 py-3">Updated</th>{canWrite && <th className="px-4 py-3" />}
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                        {loading && <tr><td className="px-4 py-3 text-slate-500" colSpan={8}>Loading…</td></tr>}
                        {!loading && profiles.length === 0 && <tr><td className="px-4 py-3 text-slate-500" colSpan={8}>No credential profiles yet.</td></tr>}
                        {!loading && profiles.length > 0 && shown.length === 0 && <tr><td className="px-4 py-3 text-slate-500" colSpan={8}>No matches.</td></tr>}
                        {shown.map((p) => (
                            <tr key={p.id}>
                                <td className="px-4 py-3 font-medium text-slate-800">{p.name}</td>
                                <td className="px-4 py-3 text-slate-600">{p.description}</td>
                                <td className="px-4 py-3">{p.username}</td>
                                <td className="px-4 py-3">{yesNo(p.has_password)}</td>
                                <td className="px-4 py-3">{yesNo(p.has_enable_secret)}</td>
                                <td className="px-4 py-3">{p.nas_count}</td>
                                <td className="px-4 py-3 text-slate-500">{p.updated_at ? new Date(p.updated_at).toLocaleString() : ''}</td>
                                {canWrite && (
                                    <td className="px-4 py-3 whitespace-nowrap">
                                        <button type="button" aria-label={`Edit ${p.name}`} onClick={() => openEdit(p)} className="p-1.5 text-slate-500 hover:text-blue-600"><Pencil size={16} /></button>
                                        {confirmId === p.id ? (
                                            <>
                                                <button type="button" onClick={() => remove(p.id)} className="px-2 py-1 text-xs rounded bg-rose-600 text-white">Confirm delete</button>
                                                <button type="button" onClick={() => setConfirmId(null)} className="px-2 py-1 text-xs rounded bg-slate-100 ml-1">Cancel</button>
                                            </>
                                        ) : (
                                            <button type="button" aria-label={`Delete ${p.name}`} onClick={() => setConfirmId(p.id)} className="p-1.5 text-slate-500 hover:text-rose-600"><Trash2 size={16} /></button>
                                        )}
                                    </td>
                                )}
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

export default CredentialProfilesTab;

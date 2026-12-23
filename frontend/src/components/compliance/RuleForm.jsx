import { useEffect, useState } from 'react';
import ComplianceService from '../../services/compliance';
import { errorDetail } from '../../services/configBackup';
import { DEVICE_CATALOG } from '../../constants/deviceCatalog';

const inputCls = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';
const MODELS = [...new Set(DEVICE_CATALOG.flatMap((v) => v.models.map((m) => m.model)))].sort();
const FIELDS = ['category_id', 'model', 'name', 'expect', 'match', 'text', 'enabled'];
const EMPTY = { category_id: '', model: '', name: '', expect: 'present', match: 'line', text: '', enabled: true };

/** New rule, or `rule` to edit. */
export default function RuleForm({ rule, onClose, onSaved }) {
    const [form, setForm] = useState(() => (rule
        ? { ...Object.fromEntries(FIELDS.map((f) => [f, rule[f]])), model: rule.model || '' }
        : EMPTY));
    const [categories, setCategories] = useState([]);
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);
    const title = rule ? 'Edit rule' : 'New rule';

    useEffect(() => {
        ComplianceService.listCategories().then(setCategories)
            .catch((err) => setError(errorDetail(err, 'Could not load the NAS categories')));
    }, []);

    const set = (field) => (e) => setForm({ ...form, [field]: e.target.value });

    const submit = async (e) => {
        e.preventDefault();
        setBusy(true);
        const body = { ...form, category_id: Number(form.category_id), model: form.model || null };
        try {
            await (rule ? ComplianceService.updateRule(rule.id, body) : ComplianceService.createRule(body));
            onSaved();
        } catch (err) {
            setError(errorDetail(err, 'Could not save the rule'));
            setBusy(false);
        }
    };

    return (
        <div role="dialog" aria-modal="true" aria-label={title} className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <form onSubmit={submit} className="bg-white rounded-xl p-6 w-full max-w-2xl max-h-[90vh] overflow-auto space-y-4 text-sm text-slate-600">
                <h2 className="text-lg font-semibold text-slate-800">{title}</h2>
                {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2">{error}</div>}
                <label className="block"><span className="block mb-1">Name</span>
                    <input required maxLength={128} className={inputCls} value={form.name} onChange={set('name')} placeholder="NTP server" />
                </label>
                <div className="grid grid-cols-2 gap-4">
                    <label><span className="block mb-1">NAS category</span>
                        <select required className={inputCls} value={form.category_id} onChange={set('category_id')}>
                            <option value="">Select…</option>
                            {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                        </select>
                    </label>
                    <label><span className="block mb-1">Model (empty: all)</span>
                        <input maxLength={32} list="compliance-models" className={inputCls} value={form.model} onChange={set('model')} />
                        <datalist id="compliance-models">{MODELS.map((m) => <option key={m} value={m} />)}</datalist>
                    </label>
                    <label><span className="block mb-1">The configuration</span>
                        <select className={inputCls} value={form.expect} onChange={set('expect')}>
                            <option value="present">Must have the line</option>
                            <option value="absent">Must not have the line</option>
                        </select>
                    </label>
                    <label><span className="block mb-1">Compare</span>
                        <select className={inputCls} value={form.match} onChange={set('match')}>
                            <option value="line">The exact line</option>
                            <option value="pattern">A pattern (* is any text)</option>
                        </select>
                    </label>
                </div>
                <label className="block"><span className="block mb-1">Line</span>
                    <input required maxLength={255} className={`${inputCls} font-mono`} value={form.text} onChange={set('text')}
                        placeholder={form.match === 'pattern' ? 'ntp server *' : 'ntp server 192.0.2.1'} />
                </label>
                <p className="text-xs text-slate-500">
                    The whole line is compared, without its indentation. Passwords and keys cannot be checked: backups hide them.
                </p>
                <label className="flex items-center gap-2">
                    <input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
                    Check this rule
                </label>
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-2 rounded-lg bg-slate-100">Close</button>
                    <button type="submit" disabled={busy} className="px-3 py-2 rounded-lg bg-blue-600 text-white disabled:opacity-50">Save</button>
                </div>
            </form>
        </div>
    );
}

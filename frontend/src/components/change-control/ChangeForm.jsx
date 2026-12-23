import { useEffect, useState } from 'react';
import dayjs from 'dayjs';
import ChangesService from '../../services/changes';
import { errorDetail } from '../../services/configBackup';

const inputCls = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';
const LOCAL = 'YYYY-MM-DDTHH:mm';

/** New change record. Dates are typed in local time and sent in UTC. */
export default function ChangeForm({ onClose, onCreated }) {
    const [form, setForm] = useState(() => ({
        type: 'normal', reason: '', ticket: '',
        start: dayjs().format(LOCAL), end: dayjs().add(1, 'hour').format(LOCAL),
    }));
    const [nas, setNas] = useState([]);
    const [filter, setFilter] = useState('');
    const [selected, setSelected] = useState([]);
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        ChangesService.listNas().then(setNas).catch((err) => setError(errorDetail(err, 'Could not load the NAS')));
    }, []);

    const set = (field) => (e) => setForm({ ...form, [field]: e.target.value });
    const toggle = (id) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
    const text = filter.trim().toLowerCase();
    const shown = nas.filter((n) => `${n.shortname || ''} ${n.nasname}`.toLowerCase().includes(text));

    const submit = async (e) => {
        e.preventDefault();
        if (selected.length === 0) { setError('Select at least one NAS'); return; }
        if (!dayjs(form.end).isAfter(form.start)) { setError('The window must end after it starts'); return; }
        setBusy(true);
        try {
            await ChangesService.create({
                type: form.type, reason: form.reason, ticket: form.ticket || null, nas_ids: selected,
                window_start: dayjs(form.start).toISOString(), window_end: dayjs(form.end).toISOString(),
            });
            onCreated();
        } catch (err) {
            setError(errorDetail(err, 'Could not create the change record'));
            setBusy(false);
        }
    };

    return (
        <div role="dialog" aria-modal="true" aria-label="New change record" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <form onSubmit={submit} className="bg-white rounded-xl p-6 w-full max-w-2xl max-h-[90vh] overflow-auto space-y-4 text-sm text-slate-600">
                <h2 className="text-lg font-semibold text-slate-800">New change record</h2>
                {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2">{error}</div>}
                <div className="grid grid-cols-2 gap-4">
                    <label><span className="block mb-1">Type</span>
                        <select className={inputCls} value={form.type} onChange={set('type')}>
                            <option value="standard">Standard</option>
                            <option value="normal">Normal</option>
                            <option value="emergency">Emergency</option>
                        </select>
                    </label>
                    <label><span className="block mb-1">Ticket (optional)</span>
                        <input className={inputCls} maxLength={64} value={form.ticket} onChange={set('ticket')} />
                    </label>
                    <label><span className="block mb-1">Start (local time)</span>
                        <input type="datetime-local" required className={inputCls} value={form.start} onChange={set('start')} />
                    </label>
                    <label><span className="block mb-1">End (local time)</span>
                        <input type="datetime-local" required className={inputCls} value={form.end} onChange={set('end')} />
                    </label>
                </div>
                <p className="text-xs text-slate-500">Only an emergency can be recorded after it started; it is marked as late.</p>
                <label className="block"><span className="block mb-1">Reason</span>
                    <textarea required maxLength={500} rows={2} className={inputCls} value={form.reason} onChange={set('reason')} />
                </label>
                <fieldset>
                    <legend className="mb-1">NAS ({selected.length} selected)</legend>
                    <input type="search" aria-label="Filter NAS" placeholder="Filter by name or IP" className={inputCls} value={filter} onChange={(e) => setFilter(e.target.value)} />
                    <div className="mt-2 max-h-48 overflow-auto border border-slate-200 rounded-lg divide-y divide-slate-100">
                        {shown.map((n) => (
                            <label key={n.id} className="flex items-center gap-2 px-3 py-2">
                                <input type="checkbox" checked={selected.includes(n.id)} onChange={() => toggle(n.id)} />
                                <span className="text-slate-800">{n.shortname || n.nasname}</span>
                                <span className="text-xs text-slate-500">{n.nasname}</span>
                            </label>
                        ))}
                        {shown.length === 0 && <p className="px-3 py-2 text-slate-500">No NAS to show.</p>}
                    </div>
                </fieldset>
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-2 rounded-lg bg-slate-100">Close</button>
                    <button type="submit" disabled={busy} className="px-3 py-2 rounded-lg bg-blue-600 text-white disabled:opacity-50">Create</button>
                </div>
            </form>
        </div>
    );
}

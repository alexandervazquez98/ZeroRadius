import { useEffect, useState } from 'react';
import ChangesService from '../../services/changes';
import { errorDetail } from '../../services/configBackup';

/** Link one commit by hand to an active record that includes its NAS. */
export default function LinkModal({ commit, onClose, onLinked }) {
    const [records, setRecords] = useState(null);
    const [changeId, setChangeId] = useState('');
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        ChangesService.list({ nas_id: commit.nas_id, active: true, limit: 200 })
            .then((res) => setRecords(res.items.filter((r) => r.id !== commit.change_id)))
            .catch((err) => setError(errorDetail(err, 'Could not load the change records')));
    }, [commit]);

    const submit = async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
            await ChangesService.link(commit.id, Number(changeId));
            onLinked();
        } catch (err) {
            setError(errorDetail(err, 'Could not link the change'));
            setBusy(false);
        }
    };

    return (
        <div role="dialog" aria-modal="true" aria-label="Link to a change record" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <form onSubmit={submit} className="bg-white rounded-xl p-6 w-full max-w-lg space-y-4">
                <h2 className="text-lg font-semibold">Link {commit.nas_name} {commit.commit.slice(0, 8)}</h2>
                {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2 text-sm">{error}</div>}
                {records?.length === 0 && <p className="text-sm text-slate-600">No other active record includes this NAS. Create one first.</p>}
                {records?.length > 0 && (
                    <label className="block text-sm text-slate-600">
                        <span className="block mb-1">Change record</span>
                        <select required value={changeId} onChange={(e) => setChangeId(e.target.value)} className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm">
                            <option value="">Select a record</option>
                            {records.map((r) => <option key={r.id} value={r.id}>#{r.id} · {r.reason.slice(0, 60)}</option>)}
                        </select>
                    </label>
                )}
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-2 rounded-lg text-sm bg-slate-100">Close</button>
                    <button type="submit" disabled={busy || !changeId} className="px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">Link</button>
                </div>
            </form>
        </div>
    );
}

import { useState } from 'react';
import dayjs from 'dayjs';
import ComplianceService from '../../services/compliance';
import { errorDetail } from '../../services/configBackup';
import RuleText from './RuleText';

const inputCls = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';
const DAY = 'YYYY-MM-DD';

/** Accept that `device` breaks the rule of `violation`, until the end of a day in local time. */
export default function ExceptionForm({ device, violation, onClose, onSaved }) {
    const [reason, setReason] = useState('');
    const [until, setUntil] = useState(() => dayjs().add(30, 'day').format(DAY));
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);

    const submit = async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
            await ComplianceService.setException(device.nas_id, violation.rule_id, {
                reason, expires_at: dayjs(until).endOf('day').toISOString(),
            });
            onSaved();
        } catch (err) {
            setError(errorDetail(err, 'Could not save the exception'));
            setBusy(false);
        }
    };

    return (
        <div role="dialog" aria-modal="true" aria-label="Accept deviation" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <form onSubmit={submit} className="bg-white rounded-xl p-6 w-full max-w-lg space-y-4 text-sm text-slate-600">
                <h2 className="text-lg font-semibold text-slate-800">Accept deviation</h2>
                {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2">{error}</div>}
                <p>{device.shortname || device.nasname} · {violation.name}: <RuleText rule={violation} /></p>
                <label className="block"><span className="block mb-1">Reason</span>
                    <textarea required maxLength={500} rows={2} className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <label className="block"><span className="block mb-1">Until (end of the day, local time)</span>
                    <input type="date" required min={dayjs().format(DAY)} className={inputCls} value={until} onChange={(e) => setUntil(e.target.value)} />
                </label>
                <p className="text-xs text-slate-500">The rule does not count for this device until then. It ends before if the rule changes what it asks for.</p>
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-2 rounded-lg bg-slate-100">Close</button>
                    <button type="submit" disabled={busy} className="px-3 py-2 rounded-lg bg-blue-600 text-white disabled:opacity-50">Accept</button>
                </div>
            </form>
        </div>
    );
}

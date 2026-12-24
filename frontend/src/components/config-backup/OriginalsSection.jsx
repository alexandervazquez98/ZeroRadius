import { useCallback, useEffect, useState } from 'react';
import { Download, Lock } from 'lucide-react';
import ConfigBackupService, { errorDetail } from '../../services/configBackup';
import { localTime, size, utcTime } from '../../utils/backupFormat';
import { saveBlob } from '../../utils/saveBlob';

/** Encrypted originals of a NAS (#370), with their secrets: only mounted for admins. */
function OriginalsSection({ nasId }) {
    const [data, setData] = useState(null);
    const [error, setError] = useState(null);
    // The original being downloaded, while its reason is asked for.
    const [asking, setAsking] = useState(null);
    const [reason, setReason] = useState('');
    const [busy, setBusy] = useState(false);

    const load = useCallback(async () => {
        try {
            setData(await ConfigBackupService.getOriginals(nasId));
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not load the original configurations'));
        }
    }, [nasId]);

    useEffect(() => { load(); }, [load]);

    const ask = (item) => {
        setAsking(item);
        setReason('');
        setError(null);
    };

    const download = async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
            const { blob, filename } = await ConfigBackupService.downloadOriginal(nasId, asking.id, reason.trim());
            saveBlob(blob, filename || `nas-${nasId}-original`);
            setAsking(null);
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Download failed'));
        } finally {
            setBusy(false);
        }
    };

    if (!error && !data?.supported && !data?.items.length) return null;

    return (
        <section aria-label="Original configurations" className="space-y-2">
            <h2 className="flex items-center gap-2 text-lg font-semibold text-slate-800"><Lock size={16} /> Original configurations</h2>
            <p className="text-sm text-slate-500">
                Encrypted copies as the device exported them, to restore it. They hold its passwords and keys: each download is audited.
            </p>
            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}
            {data && (
                <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                    <table className="w-full text-sm">
                        <thead className="bg-slate-50 text-slate-600 text-left">
                            <tr>
                                <th className="px-4 py-3">Stored</th>
                                <th className="px-4 py-3">Last seen on the device</th>
                                <th className="px-4 py-3">Size</th>
                                <th className="px-4 py-3"></th>
                            </tr>
                        </thead>
                        <tbody>
                            {data.items.map((item) => (
                                <tr key={item.id} data-testid="original-row" className="border-t border-slate-100">
                                    <td className="px-4 py-3" title={utcTime(item.stored_at)}>{localTime(item.stored_at)}</td>
                                    <td className="px-4 py-3" title={utcTime(item.last_seen_at)}>{localTime(item.last_seen_at)}</td>
                                    <td className="px-4 py-3 text-slate-600">{size(item.size_bytes)}</td>
                                    <td className="px-4 py-3">
                                        <button type="button" onClick={() => ask(item)}
                                            className="flex items-center gap-1 px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-xs whitespace-nowrap">
                                            <Download size={12} /> Download original
                                        </button>
                                    </td>
                                </tr>
                            ))}
                            {data.items.length === 0 && (
                                <tr><td colSpan={4} className="px-4 py-6 text-center text-slate-500">No original stored yet.</td></tr>
                            )}
                        </tbody>
                    </table>
                </div>
            )}
            {asking && (
                <form onSubmit={download} className="flex flex-wrap items-end gap-2 bg-amber-50 border border-amber-200 rounded-xl p-4">
                    <label className="flex-1 min-w-64 text-sm text-slate-700">
                        Reason to download the original of {localTime(asking.stored_at)}
                        <input type="text" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} autoFocus
                            className="mt-1 w-full border border-slate-300 rounded-lg px-3 py-2 bg-white" />
                    </label>
                    <button type="submit" disabled={busy || !reason.trim()}
                        className="px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">Download</button>
                    <button type="button" onClick={() => setAsking(null)}
                        className="px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">Cancel</button>
                </form>
            )}
        </section>
    );
}

export default OriginalsSection;

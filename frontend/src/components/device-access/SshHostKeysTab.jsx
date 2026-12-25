import { useCallback, useEffect, useState } from 'react';
import DeviceAccessService, { errorDetail } from '../../services/deviceAccess';
import useConfirm from '../../hooks/useConfirm';
import { keyDate } from './HostKeyCell';

/**
 * NAS that offered another SSH host key (#389). Nothing is sent to them until
 * an administrator accepts exactly the fingerprint shown here.
 */
function SshHostKeysTab({ onError }) {
    const [rows, setRows] = useState(null);
    const [selected, setSelected] = useState([]);
    const { ask, confirmDialog } = useConfirm();

    const load = useCallback(async () => {
        try {
            setRows(await DeviceAccessService.listPendingHostKeys());
            setSelected([]);
        } catch (err) {
            onError(errorDetail(err, 'Could not load the SSH host keys'));
        }
    }, [onError]);

    useEffect(() => { load(); }, [load]);

    const chosen = (rows || []).filter((r) => selected.includes(r.nas_id));
    const toggle = (id) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));

    const accept = async () => {
        onError(null);
        try {
            const { results } = await DeviceAccessService.acceptHostKeys(
                chosen.map((r) => ({ nas_id: r.nas_id, fingerprint: r.host_key.pending_fingerprint })));
            const refused = results.filter((x) => !x.accepted)
                .map((x) => `${chosen.find((r) => r.nas_id === x.nas_id)?.name}: ${x.message}`);
            if (refused.length) onError(refused.join('; '));
        } catch (err) {
            onError(errorDetail(err, 'Could not accept the SSH host keys'));
        }
        await load();
    };

    const confirm = () => ask({
        title: 'Accept new SSH host keys',
        confirmLabel: 'Accept',
        body: (
            <>
                <p>Automation and backups will send their credentials to these devices. Check each device first.</p>
                <ul className="max-h-48 overflow-auto space-y-1">
                    {chosen.map((r) => (
                        <li key={r.nas_id}>{r.name} <span className="font-mono text-xs break-all">{r.host_key.pending_fingerprint}</span></li>
                    ))}
                </ul>
            </>
        ),
        onConfirm: accept,
    });

    if (rows === null) return null;
    if (rows.length === 0) return <p className="text-slate-500 text-sm">No changed keys are waiting.</p>;

    return (
        <div className="space-y-3">
            {confirmDialog}
            <p className="text-sm text-slate-600">
                These devices offered another SSH host key. Expected after a replacement, a factory reset or a firmware
                upgrade. If none of these happened, another host may be answering at the address: do not accept.
            </p>
            <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                <table className="w-full text-sm">
                    <thead className="bg-slate-50 text-slate-600 text-left">
                        <tr>
                            <th className="pl-4 py-3">
                                <input type="checkbox" aria-label="Select all pending keys" checked={chosen.length === rows.length}
                                    onChange={() => setSelected(chosen.length === rows.length ? [] : rows.map((r) => r.nas_id))} />
                            </th>
                            {['NAS', 'Accepted key', 'New key', 'First seen'].map((h) => <th key={h} className="px-4 py-3">{h}</th>)}
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                        {rows.map(({ nas_id, name, host_key: key }) => (
                            <tr key={nas_id}>
                                <td className="pl-4 py-3">
                                    <input type="checkbox" aria-label={`Select key of ${name}`} checked={selected.includes(nas_id)}
                                        onChange={() => toggle(nas_id)} />
                                </td>
                                <td className="px-4 py-3 font-medium text-slate-800">{name}</td>
                                <td className="px-4 py-3 text-xs">{key.key_type}<div className="font-mono text-slate-500 break-all">{key.fingerprint}</div></td>
                                <td className="px-4 py-3 text-xs">{key.pending_type}<div className="font-mono text-amber-800 break-all">{key.pending_fingerprint}</div></td>
                                <td className="px-4 py-3">{keyDate(key.pending_seen_at)}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
            <button type="button" disabled={chosen.length === 0} onClick={confirm}
                className="bg-blue-600 text-white px-4 py-2 rounded-lg text-sm hover:bg-blue-700 disabled:opacity-50">
                Accept selected
            </button>
        </div>
    );
}

export default SshHostKeysTab;

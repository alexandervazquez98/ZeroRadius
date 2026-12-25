import { parseServerTime } from '../../utils/serverTime';

export const keyDate = (value) => parseServerTime(value).format('YYYY-MM-DD HH:mm');

/** Stored SSH host key of one NAS (#389). Empty until a first SSH connection. */
function HostKeyCell({ hostKey }) {
    if (!hostKey) return null;
    return (
        <div className="text-xs">
            <div className="font-medium text-slate-700">{hostKey.key_type}</div>
            <div className="font-mono text-slate-500 break-all">{hostKey.fingerprint}</div>
            <div className="text-slate-500">Accepted {keyDate(hostKey.accepted_at)} by {hostKey.accepted_by}</div>
            {hostKey.pending_fingerprint && (
                <span className="inline-block mt-1 px-2 py-0.5 rounded bg-amber-100 text-amber-800">Changed: see SSH host keys</span>
            )}
        </div>
    );
}

export default HostKeyCell;

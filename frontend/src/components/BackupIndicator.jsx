import { useState, useEffect } from 'react';
import api from '../api';

/**
 * BackupIndicator — #157
 * Shows the result of the last backups in the header, next to NTP.
 * Green dot = last full backup and binlog copy succeeded and are recent.
 * Red dot = a backup failed, is too old, or the status cannot be read; the
 * tooltip lists the reasons. Polls every 5 minutes. Only visible to
 * admin/superadmin (Layout handles role gating).
 */
function BackupIndicator() {
    const [status, setStatus] = useState(null);
    const [error, setError] = useState(false);

    const fetchStatus = async () => {
        try {
            const res = await api.get('/system/backup-status');
            setStatus(res.data);
            setError(false);
        } catch (e) {
            setError(true);
        }
    };

    useEffect(() => {
        fetchStatus();
        const interval = setInterval(fetchStatus, 300_000);
        return () => clearInterval(interval);
    }, []);

    if (!status && !error) return null; // Still loading

    const isAlert = error || status?.alert;
    const tone = isAlert
        ? { bg: '#FEF2F2', border: '#FECACA', fg: '#DC2626', dot: '#DC2626', glow: '0 0 4px rgba(220, 38, 38, 0.6)' }
        : { bg: '#F0FDF4', border: '#BBF7D0', fg: '#16A34A', dot: '#16A34A', glow: '0 0 4px rgba(22, 163, 74, 0.6)' };

    const title = error
        ? 'Backup status unavailable'
        : isAlert
        ? `Backup: ${status.reasons.join('; ')}`
        : `Backup OK | Last full: ${status.full?.last_success || 'unknown'} | Last binlog copy: ${status.binlogs?.last_success || 'unknown'}`;

    return (
        <div
            data-testid="backup-indicator"
            data-state={isAlert ? 'alert' : 'ok'}
            className="flex items-center gap-2 px-3 py-1.5 rounded-full border text-xs font-semibold cursor-default"
            style={{ backgroundColor: tone.bg, borderColor: tone.border, color: tone.fg }}
            title={title}
        >
            <span
                className="w-2 h-2 rounded-full inline-block"
                style={{ backgroundColor: tone.dot, boxShadow: tone.glow }}
            />
            <span className="hidden sm:inline">Backup</span>
        </div>
    );
}

export default BackupIndicator;

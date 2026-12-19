import { useState, useEffect } from 'react';
import api from '../api';

/**
 * BackupIndicator — #157
 * Shows the result of the last backups in the header, next to NTP.
 * Green dot = last full backup and binlog copy succeeded and are recent.
 * Red dot = a backup failed, is too old, or the status cannot be read; the
 * tooltip lists the reasons. Blue dot = a full backup is running (#194); the
 * tooltip shows its percentage and the estimated time left. Polls every
 * 5 minutes, every 15 seconds while a backup runs. Only visible to
 * admin/superadmin (Layout handles role gating).
 */
const IDLE_POLL_MS = 300_000;
const RUNNING_POLL_MS = 15_000;

function runningText(running) {
    const { percent, eta_seconds: eta } = running;
    if (percent == null) return 'Full backup running';
    if (percent >= 100) return 'Full backup running: finishing';
    const left = eta == null ? '' : `, about ${Math.max(1, Math.ceil(eta / 60))} min left`;
    return `Full backup running: ${percent} %${left}`;
}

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

    const isRunning = Boolean(status?.running);

    useEffect(() => {
        fetchStatus();
    }, []);

    useEffect(() => {
        const interval = setInterval(fetchStatus, isRunning ? RUNNING_POLL_MS : IDLE_POLL_MS);
        return () => clearInterval(interval);
    }, [isRunning]);

    if (!status && !error) return null; // Still loading

    const isAlert = error || status?.alert;
    const running = !error && status?.running;
    const state = running ? 'running' : isAlert ? 'alert' : 'ok';
    const tone = {
        running: { bg: '#EFF6FF', border: '#BFDBFE', fg: '#2563EB', dot: '#2563EB', glow: '0 0 4px rgba(37, 99, 235, 0.6)' },
        alert: { bg: '#FEF2F2', border: '#FECACA', fg: '#DC2626', dot: '#DC2626', glow: '0 0 4px rgba(220, 38, 38, 0.6)' },
        ok: { bg: '#F0FDF4', border: '#BBF7D0', fg: '#16A34A', dot: '#16A34A', glow: '0 0 4px rgba(22, 163, 74, 0.6)' },
    }[state];

    const summary = error
        ? 'Backup status unavailable'
        : isAlert
        ? `Backup: ${status.reasons.join('; ')}`
        : `Backup OK | Last full: ${status.full?.last_success || 'unknown'} | Last binlog copy: ${status.binlogs?.last_success || 'unknown'}`;
    const title = running ? (isAlert ? `${runningText(running)} | ${summary}` : runningText(running)) : summary;

    return (
        <div
            data-testid="backup-indicator"
            data-state={state}
            className="flex items-center gap-2 px-3 py-1.5 rounded-full border text-xs font-semibold cursor-default"
            style={{ backgroundColor: tone.bg, borderColor: tone.border, color: tone.fg }}
            title={title}
        >
            <span
                className={`w-2 h-2 rounded-full inline-block${running ? ' animate-pulse' : ''}`}
                style={{ backgroundColor: tone.dot, boxShadow: tone.glow }}
            />
            <span className="hidden sm:inline">Backup</span>
        </div>
    );
}

export default BackupIndicator;

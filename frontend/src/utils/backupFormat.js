import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';

dayjs.extend(utc);

// Formatting shared by the backup card and the node details (#199).

/** "2026-12-05 02:30:00 UTC", or "—" when unknown. */
export const utcTime = (value, format = 'YYYY-MM-DD HH:mm:ss') =>
    value ? `${dayjs.utc(value).format(format)} UTC` : '—';

/** A UTC time in the browser's zone: "2026-12-05 02:30:00". */
export const localTime = (value) => dayjs.utc(value).local().format('YYYY-MM-DD HH:mm:ss');

/** "1 min 40 s", "40 s", or "—" when unknown. */
export const duration = (seconds) => {
    if (seconds == null) return '—';
    const min = Math.floor(seconds / 60);
    const s = seconds % 60;
    return min > 0 ? `${min} min ${s} s` : `${s} s`;
};

/** "5.0 MB", or "—" when unknown. */
export const size = (bytes) => {
    if (bytes == null) return '—';
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
    return `${(bytes / 1024).toFixed(1)} KB`;
};

/** Result of the last full backup: "Succeeded" or "Failed". */
export const result = (full) => (full.ok ? 'Succeeded' : 'Failed');

import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, Download, GitCompare } from 'lucide-react';
import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import ConfigBackupService, { errorDetail } from '../services/configBackup';
import DiffView from '../components/config-backup/DiffView';
import { utcTime } from '../utils/backupFormat';

dayjs.extend(utc);

const localTime = (value) => dayjs.utc(value).local().format('YYYY-MM-DD HH:mm:ss');

/**
 * Per-NAS configuration history (#269): versions, who changed what, side-by-side diff, download.
 * Mounted behind ModuleGuard module="config_backup".
 */
function ConfigHistory() {
    const { nasId } = useParams();
    const [data, setData] = useState(null);
    const [from, setFrom] = useState(null);
    const [to, setTo] = useState(null);
    const [diff, setDiff] = useState(null);
    const [error, setError] = useState(null);

    const load = useCallback(async () => {
        try {
            const res = await ConfigBackupService.getVersions(nasId);
            setData(res);
            setFrom(res.versions[1]?.oid ?? null);
            setTo(res.versions[0]?.oid ?? null);
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not load the configuration history'));
        }
    }, [nasId]);

    useEffect(() => { load(); }, [load]);

    const compare = async () => {
        // Older version on the left, whatever order the two radios were picked in.
        const dates = Object.fromEntries(data.versions.map((v) => [v.oid, v.date]));
        const [older, newer] = dates[from] <= dates[to] ? [from, to] : [to, from];
        try {
            setDiff(await ConfigBackupService.getDiff(nasId, older, newer));
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not compare the versions'));
        }
    };

    const download = async (oid) => {
        try {
            const { blob, filename } = await ConfigBackupService.downloadVersion(nasId, oid);
            const url = window.URL.createObjectURL(new Blob([blob], { type: 'text/plain;charset=utf-8;' }));
            const link = document.createElement('a');
            link.href = url;
            link.setAttribute('download', filename || `${data?.shortname || `nas-${nasId}`}-${oid.slice(0, 8)}.cfg`);
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            setError(errorDetail(err, 'Download failed'));
        }
    };

    return (
        <div className="p-6 space-y-6">
            <div>
                <Link to="/config-backup" className="inline-flex items-center gap-1 text-sm text-blue-600 hover:underline">
                    <ArrowLeft size={14} /> Config Backup
                </Link>
                <h1 className="text-2xl font-bold text-slate-800 mt-2">
                    {data ? data.shortname : 'Configuration history'}
                </h1>
                {data && <p className="text-slate-500 text-sm">{data.nasname}</p>}
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            {data && (
                <>
                    <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
                        <table className="w-full text-sm">
                            <thead className="bg-slate-50 text-slate-600 text-left">
                                <tr>
                                    <th className="px-4 py-3">From</th>
                                    <th className="px-4 py-3">To</th>
                                    <th className="px-4 py-3">Date</th>
                                    <th className="px-4 py-3">Commit</th>
                                    <th className="px-4 py-3">Changes</th>
                                    <th className="px-4 py-3"></th>
                                </tr>
                            </thead>
                            <tbody>
                                {data.versions.map((v) => (
                                    <tr key={v.oid} data-testid="version-row" className="border-t border-slate-100 align-top">
                                        <td className="px-4 py-3">
                                            <input type="radio" name="from" aria-label={`From ${v.oid.slice(0, 8)}`}
                                                checked={from === v.oid} onChange={() => setFrom(v.oid)} />
                                        </td>
                                        <td className="px-4 py-3">
                                            <input type="radio" name="to" aria-label={`To ${v.oid.slice(0, 8)}`}
                                                checked={to === v.oid} onChange={() => setTo(v.oid)} />
                                        </td>
                                        <td className="px-4 py-3" title={utcTime(v.date)}>{localTime(v.date)}</td>
                                        <td className="px-4 py-3 font-mono text-xs text-slate-600">{v.oid.slice(0, 8)}</td>
                                        <td className="px-4 py-3 text-slate-600">
                                            {v.changes.length === 0 ? (
                                                <span className="text-slate-400">No change message in syslog</span>
                                            ) : (
                                                <ul className="space-y-1">
                                                    {v.changes.map((c, i) => (
                                                        <li key={i}>
                                                            <span className="text-xs text-slate-400 mr-2" title={utcTime(c.received_at)}>{localTime(c.received_at)}</span>
                                                            {c.message}
                                                        </li>
                                                    ))}
                                                </ul>
                                            )}
                                        </td>
                                        <td className="px-4 py-3">
                                            <button type="button" onClick={() => download(v.oid)}
                                                className="flex items-center gap-1 px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-xs">
                                                <Download size={12} /> Download
                                            </button>
                                        </td>
                                    </tr>
                                ))}
                                {data.versions.length === 0 && (
                                    <tr><td colSpan={6} className="px-4 py-6 text-center text-slate-500">No versions yet.</td></tr>
                                )}
                            </tbody>
                        </table>
                    </div>

                    <button type="button" onClick={compare} disabled={!from || !to || from === to}
                        className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                        <GitCompare size={14} /> Compare
                    </button>

                    {diff && <DiffView diff={diff} />}
                </>
            )}
        </div>
    );
}

export default ConfigHistory;

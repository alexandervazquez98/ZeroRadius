import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { ArrowLeft, Download, Eye, GitCompare } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import ConfigBackupService, { errorDetail } from '../services/configBackup';
import Authors from '../components/change-control/Authors';
import ConfigView from '../components/config-backup/ConfigView';
import DiffView from '../components/config-backup/DiffView';
import OriginalsSection from '../components/config-backup/OriginalsSection';
import { localTime, utcTime } from '../utils/backupFormat';
import { saveBlob } from '../utils/saveBlob';

const ADMINS = ['admin', 'superadmin'];

const actionCls = 'flex items-center gap-1 px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-xs whitespace-nowrap';

/**
 * Per-NAS configuration history (#269): versions, who changed what, side-by-side diff, download,
 * and the full text of a version in the page (#318).
 * Mounted behind ModuleGuard module="config_backup".
 */
function ConfigHistory() {
    const { nasId } = useParams();
    const { hasRole } = useAuth();
    const [data, setData] = useState(null);
    const [from, setFrom] = useState(null);
    const [to, setTo] = useState(null);
    // What is open below the list: { type: 'view', version } or { type: 'diff', diff, older, newer, full }.
    const [panel, setPanel] = useState(null);
    const panelRef = useRef(null);
    const request = useRef(0);
    const [searchParams] = useSearchParams();
    const openCurrent = searchParams.get('view') === 'current';
    // A change record links to the diff between its two checkpoints (#357).
    const linkedFrom = searchParams.get('from');
    const linkedTo = searchParams.get('to');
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

    // Loads what to open; only the last request counts, so a slow answer never replaces a newer one.
    const open = useCallback(async (fetchPanel, fallback) => {
        const id = ++request.current;
        try {
            const next = await fetchPanel();
            if (id !== request.current) return;
            setPanel(next);
            setError(null);
        } catch (err) {
            if (id !== request.current) return;
            setPanel(null);
            setError(errorDetail(err, fallback));
        }
    }, []);

    const openVersion = useCallback((oid) => open(
        async () => ({ type: 'view', version: await ConfigBackupService.getVersion(nasId, oid) }),
        'Could not load the configuration',
    ), [open, nasId]);

    const openDiff = useCallback((older, newer, full = false) => open(
        async () => ({ type: 'diff', older, newer, full, diff: await ConfigBackupService.getDiff(nasId, older, newer, full) }),
        'Could not compare the versions',
    ), [open, nasId]);

    const currentOid = data?.versions[0]?.oid;
    useEffect(() => {
        if (openCurrent && currentOid) openVersion(currentOid);
    }, [openCurrent, currentOid, openVersion]);

    useEffect(() => {
        if (linkedFrom && linkedTo) openDiff(linkedFrom, linkedTo);
    }, [linkedFrom, linkedTo, openDiff]);

    // The panel opens below a list that can be long.
    const panelKey = panel && (panel.type === 'view' ? panel.version.oid : `${panel.older}-${panel.newer}`);
    useEffect(() => {
        if (panelKey) panelRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    }, [panelKey]);

    const compare = () => {
        // Older version on the left, whatever order the two radios were picked in.
        const dates = Object.fromEntries(data.versions.map((v) => [v.oid, v.date]));
        const [older, newer] = dates[from] <= dates[to] ? [from, to] : [to, from];
        openDiff(older, newer);
    };

    const download = async (oid) => {
        try {
            const { blob, filename } = await ConfigBackupService.downloadVersion(nasId, oid);
            saveBlob(
                new Blob([blob], { type: 'text/plain;charset=utf-8;' }),
                filename || `${data?.shortname || `nas-${nasId}`}-${oid.slice(0, 8)}.cfg`,
            );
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
                                    <th className="px-4 py-3">Author</th>
                                    <th className="px-4 py-3"></th>
                                </tr>
                            </thead>
                            <tbody>
                                {data.versions.map((v, i) => (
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
                                                    {v.changes.map((c, n) => (
                                                        <li key={n}>
                                                            <span className="text-xs text-slate-400 mr-2" title={utcTime(c.received_at)}>{localTime(c.received_at)}</span>
                                                            {c.message}
                                                        </li>
                                                    ))}
                                                </ul>
                                            )}
                                        </td>
                                        <td className="px-4 py-3"><Authors authors={v.authors} /></td>
                                        <td className="px-4 py-3">
                                            <div className="flex flex-wrap gap-2">
                                                <button type="button" onClick={() => openVersion(v.oid)} className={actionCls}>
                                                    <Eye size={12} /> View
                                                </button>
                                                {data.versions[i + 1] && (
                                                    <button type="button" onClick={() => openDiff(data.versions[i + 1].oid, v.oid)} className={actionCls}>
                                                        <GitCompare size={12} /> View changes
                                                    </button>
                                                )}
                                                <button type="button" onClick={() => download(v.oid)} className={actionCls}>
                                                    <Download size={12} /> Download
                                                </button>
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                                {data.versions.length === 0 && (
                                    <tr><td colSpan={7} className="px-4 py-6 text-center text-slate-500">No versions yet.</td></tr>
                                )}
                            </tbody>
                        </table>
                    </div>

                    <button type="button" onClick={compare} disabled={!from || !to || from === to}
                        className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                        <GitCompare size={14} /> Compare
                    </button>

                    {panel?.type === 'view' && (
                        <section ref={panelRef} aria-label="Configuration" className="space-y-2">
                            <h2 className="text-lg font-semibold text-slate-800">
                                {panel.version.oid === currentOid ? 'Current configuration' : 'Configuration'}
                                <span className="ml-2 text-sm font-normal text-slate-500" title={panel.version.date ? utcTime(panel.version.date) : undefined}>
                                    {panel.version.date && `backup of ${localTime(panel.version.date)}, `}commit {panel.version.oid.slice(0, 8)}
                                </span>
                            </h2>
                            <ConfigView key={panel.version.oid} content={panel.version.content} />
                        </section>
                    )}

                    {panel?.type === 'diff' && (
                        <section ref={panelRef} aria-label="Comparison" className="space-y-2">
                            <h2 className="text-lg font-semibold text-slate-800">
                                Changes
                                <span className="ml-2 text-sm font-normal text-slate-500">{panel.older.slice(0, 8)} → {panel.newer.slice(0, 8)}</span>
                            </h2>
                            <div className="flex gap-2">
                                {[['Changes only', false], ['Full configuration', true]].map(([label, full]) => (
                                    <button key={label} type="button" aria-pressed={panel.full === full}
                                        onClick={() => panel.full !== full && openDiff(panel.older, panel.newer, full)}
                                        className={`px-3 py-1 rounded-lg text-sm ${panel.full === full ? 'bg-blue-600 text-white' : 'bg-slate-100 hover:bg-slate-200'}`}>
                                        {label}
                                    </button>
                                ))}
                            </div>
                            <DiffView diff={panel.diff} />
                        </section>
                    )}
                </>
            )}

            {hasRole(ADMINS) && <OriginalsSection nasId={nasId} />}
        </div>
    );
}

export default ConfigHistory;

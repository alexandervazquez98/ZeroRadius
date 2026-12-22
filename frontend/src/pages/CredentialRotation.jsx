import { Fragment, useCallback, useEffect, useState } from 'react';
import { Eye, RefreshCw, RotateCw, Copy } from 'lucide-react';
import CredentialRotationService, { errorDetail } from '../services/credentialRotation';
import { useAuth } from '../context/AuthContext';

const REVEALERS = ['admin', 'superadmin', 'helpdesk'];
const inputCls = 'border border-slate-300 rounded-lg px-3 py-2 text-sm';
const STATE_CLS = {
    active: 'bg-emerald-100 text-emerald-700',
    none: 'bg-slate-100 text-slate-600',
    rotating: 'bg-blue-100 text-blue-700',
    cleanup_pending: 'bg-amber-100 text-amber-700',
    failed: 'bg-rose-100 text-rose-700',
    passed: 'bg-emerald-100 text-emerald-700',
    rotated: 'bg-emerald-100 text-emerald-700',
    rotated_cleanup_pending: 'bg-amber-100 text-amber-700',
    skipped: 'bg-slate-100 text-slate-600',
    pending: 'bg-slate-100 text-slate-600',
    running: 'bg-blue-100 text-blue-700',
    done: 'bg-emerald-100 text-emerald-700',
    verifying: 'bg-blue-100 text-blue-700',
    reverted: 'bg-amber-100 text-amber-700',
    manual: 'bg-rose-100 text-rose-700',
    eligible: 'bg-emerald-100 text-emerald-700',
    'not eligible': 'bg-slate-100 text-slate-600',
};
const RADIUS = 'radius_secret';

const when = (value) => (value ? value.replace('T', ' ').slice(0, 19) : '-');

function Badge({ state }) {
    return <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${STATE_CLS[state] || STATE_CLS.pending}`}>{state}</span>;
}

function RevealModal({ nas, secret, onClose }) {
    const copy = () => navigator.clipboard?.writeText(secret.password);
    return (
        <div role="dialog" aria-label="Local account" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <div className="bg-white rounded-xl p-6 w-full max-w-md space-y-3">
                <h2 className="font-semibold text-slate-800">Local account of {nas.name}</h2>
                <dl className="text-sm grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                    <dt className="text-slate-500">Username</dt><dd className="font-mono">{secret.username}</dd>
                    <dt className="text-slate-500">Password</dt><dd className="font-mono">{secret.password}</dd>
                </dl>
                <button type="button" onClick={copy} className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <Copy size={14} /> Copy password
                </button>
                <p className="text-xs text-slate-500">
                    This view is recorded in the audit log. The password rotates 8 hours after the first view
                    (due {when(secret.rotate_due_at)} UTC).
                </p>
                <div className="text-right">
                    <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg text-sm bg-blue-600 text-white">Close</button>
                </div>
            </div>
        </div>
    );
}

function ReviewSecretsModal({ nas, secrets, onClose }) {
    const rows = [['Current (ZeroRadius)', secrets.current], ['New', secrets.new], ['Previous', secrets.previous]];
    return (
        <div role="dialog" aria-label="RADIUS secrets in review" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <div className="bg-white rounded-xl p-6 w-full max-w-lg space-y-3">
                <h2 className="font-semibold text-slate-800">RADIUS secrets of {nas.name}</h2>
                <p className="text-sm text-slate-600">
                    The device holds one of these. Log in with the local account, set the device and the NAS
                    to the same secret, then mark the review resolved. This view is recorded in the audit log.
                </p>
                <dl className="text-sm grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                    {rows.map(([label, value]) => (
                        <Fragment key={label}>
                            <dt className="text-slate-500">{label}</dt>
                            <dd className="font-mono break-all">{value || '—'}</dd>
                        </Fragment>
                    ))}
                </dl>
                <div className="text-right">
                    <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg text-sm bg-blue-600 text-white">Close</button>
                </div>
            </div>
        </div>
    );
}

const OUTCOMES = [['new', 'The new secret'], ['previous', 'The previous secret']];

function ResolveReviewModal({ nas, onConfirm, onClose, busy }) {
    const [outcome, setOutcome] = useState(null);
    return (
        <div role="dialog" aria-label="Mark the review resolved" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <div className="bg-white rounded-xl p-6 w-full max-w-md space-y-3">
                <h2 className="font-semibold text-slate-800">Mark {nas.name} resolved</h2>
                <p className="text-sm text-slate-600">
                    The device and the NAS must already hold the same secret. The stored copies are deleted.
                </p>
                <fieldset className="text-sm space-y-1">
                    <legend className="font-medium text-slate-700">Which secret did the device end with?</legend>
                    {OUTCOMES.map(([value, label]) => (
                        <label key={value} className="flex items-center gap-2">
                            <input type="radio" name="outcome" value={value} checked={outcome === value} onChange={() => setOutcome(value)} />
                            {label}
                        </label>
                    ))}
                </fieldset>
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">Cancel</button>
                    <button type="button" disabled={busy || !outcome} onClick={() => onConfirm(outcome)}
                        className="px-3 py-1.5 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">Mark resolved</button>
                </div>
            </div>
        </div>
    );
}

function ConfirmRadiusModal({ count, onConfirm, onClose, busy }) {
    return (
        <div role="dialog" aria-label="Confirm RADIUS secret rotation" className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <div className="bg-white rounded-xl p-6 w-full max-w-md space-y-3">
                <h2 className="font-semibold text-slate-800">Rotate the RADIUS secret of {count} devices?</h2>
                <p className="text-sm text-slate-600">
                    Each device is changed one at a time. While a device is rotated its authentications may fail
                    for up to a minute, until ZeroRadius and the device agree on the new secret. If the check fails the
                    previous secret is restored.
                </p>
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-1.5 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">Cancel</button>
                    <button type="button" disabled={busy} onClick={onConfirm}
                        className="px-3 py-1.5 rounded-lg text-sm bg-amber-600 text-white disabled:opacity-50">Rotate now</button>
                </div>
            </div>
        </div>
    );
}

function JobPanel({ job, canConfirm, onConfirm, busy }) {
    const [asking, setAsking] = useState(false);
    const results = job.results || [];
    const passed = results.filter((r) => r.status === 'passed').length;
    const confirmable = canConfirm && job.kind === 'dry_run' && job.state === 'done' && passed > 0;
    const radius = job.target === RADIUS;
    return (
        <section aria-label="Job results" className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <h2 className="font-semibold text-slate-700">
                {radius ? 'RADIUS secret ' : ''}{job.kind === 'dry_run' ? (radius ? 'dry run' : 'Dry run') : (radius ? 'rotation' : 'Rotation')} #{job.id} <Badge state={job.state} />
            </h2>
            {job.error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-2 text-sm">{job.error}</div>}
            <table className="w-full text-sm">
                <thead><tr className="text-left text-slate-500"><th className="py-1">Device</th><th>Result</th><th>Message</th></tr></thead>
                <tbody>
                    {results.map((r) => (
                        <tr key={r.nas_id} className="border-t border-slate-100">
                            <td className="py-1">{r.name}</td>
                            <td><Badge state={r.status} /></td>
                            <td className="text-slate-600">{r.msg}</td>
                        </tr>
                    ))}
                    {results.length === 0 && <tr><td colSpan={3} className="py-2 text-slate-400">Waiting for results.</td></tr>}
                </tbody>
            </table>
            {confirmable && (
                <button type="button" disabled={busy} onClick={() => (radius ? setAsking(true) : onConfirm(job.id))}
                    className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-amber-600 text-white disabled:opacity-50">
                    <RotateCw size={14} /> Confirm rotation for {passed} devices
                </button>
            )}
            {asking && (
                <ConfirmRadiusModal count={passed} busy={busy} onClose={() => setAsking(false)}
                    onConfirm={() => { setAsking(false); onConfirm(job.id); }} />
            )}
        </section>
    );
}

/**
 * Credential rotation (#270): local emergency account of each device.
 * Mounted behind ModuleGuard module="credential_rotation".
 */
function CredentialRotation() {
    const { role, hasRole } = useAuth();
    const isSuper = role === 'superadmin';
    const canReveal = hasRole(REVEALERS);
    const [tab, setTab] = useState('local');
    const radius = tab === 'radius';
    const [accounts, setAccounts] = useState([]);
    const [categories, setCategories] = useState([]);
    const [categoryId, setCategoryId] = useState('');
    const [selected, setSelected] = useState([]);
    const [jobs, setJobs] = useState({ local: null, radius: null });
    const job = jobs[tab];
    const setJob = useCallback((value) => setJobs((cur) => ({ ...cur, [tab]: value })), [tab]);
    const [secret, setSecret] = useState(null);
    const [review, setReview] = useState(null);
    const [rate, setRate] = useState(30);
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);
    const [resolving, setResolving] = useState(null); // NAS whose manual review is being closed

    const load = useCallback(async () => {
        try {
            const params = categoryId ? { category_id: categoryId } : {};
            const items = radius
                ? await CredentialRotationService.listRadiusSecrets(params)
                : await CredentialRotationService.listAccounts(params);
            // One shape for the table: the RADIUS list says eligible, the local one supported.
            setAccounts(radius ? items.map((i) => ({ ...i, supported: i.eligible })) : items);
            setError(null);
        } catch (err) {
            setError(errorDetail(err, radius ? 'Could not load the RADIUS secrets' : 'Could not load the accounts'));
        }
    }, [categoryId, radius]);

    useEffect(() => { load(); }, [load]);
    useEffect(() => {
        CredentialRotationService.listCategories().then(setCategories).catch(() => setCategories([]));
    }, []);

    // Follow the open job until it finishes.
    useEffect(() => {
        if (!job || job.state === 'done' || job.state === 'failed') return undefined;
        const timer = setTimeout(async () => {
            try {
                const fresh = await CredentialRotationService.getJob(job.id);
                setJob(fresh);
                if (fresh.state === 'done' || fresh.state === 'failed') load();
            } catch (err) {
                setError(errorDetail(err, 'Could not load the job'));
            }
        }, 2000);
        return () => clearTimeout(timer);
    }, [job, load, setJob]);

    const switchTab = (next) => { setTab(next); setSelected([]); setAccounts([]); setError(null); };
    const supported = accounts.filter((a) => a.supported);
    const toggle = (id) => setSelected((cur) => (cur.includes(id) ? cur.filter((i) => i !== id) : [...cur, id]));

    const request = async (body) => {
        setBusy(true);
        try {
            setJob(await CredentialRotationService.createDryRun({
                ...body,
                ...(radius ? { target: RADIUS } : {}),
                rate_seconds: Number(rate),
            }));
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not request the dry run'));
        } finally {
            setBusy(false);
        }
    };

    const confirm = async (id) => {
        setBusy(true);
        try {
            setJob(await CredentialRotationService.confirm(id));
            setError(null);
        } catch (err) {
            setError(errorDetail(err, 'Could not confirm the rotation'));
        } finally {
            setBusy(false);
        }
    };

    const reveal = async (account) => {
        try {
            const data = await CredentialRotationService.reveal(account.nas_id);
            setSecret({ nas: account, ...data });
            load();
        } catch (err) {
            setError(errorDetail(err, 'Could not reveal the account'));
        }
    };

    const showReview = async (nas) => {
        try {
            setReview({ nas, secrets: await CredentialRotationService.revealRadiusSecrets(nas.nas_id) });
        } catch (err) {
            setError(errorDetail(err, 'Could not show the secrets'));
        }
    };

    const resolve = async (outcome) => {
        setBusy(true);
        try {
            await CredentialRotationService.resolveRadiusSecret(resolving.nas_id, outcome);
            load();
        } catch (err) {
            setError(errorDetail(err, 'Could not close the review'));
        } finally {
            setResolving(null);
            setBusy(false);
        }
    };

    return (
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <RotateCw className="text-blue-600" />
                <div>
                    <h1 className="text-2xl font-bold text-slate-800">Credential rotation</h1>
                    <p className="text-slate-500 text-sm">
                        {radius
                            ? 'Changes the RADIUS shared secret of a device and of ZeroRadius, then checks it with a new login. Only devices registered with a single IP.'
                            : 'Each device has its own local emergency account. RADIUS users are never changed here.'}
                    </p>
                </div>
            </div>

            <div role="tablist" aria-label="Rotation target" className="flex gap-2 border-b border-slate-200">
                {[['local', 'Local accounts'], ['radius', 'RADIUS secrets']].map(([key, label]) => (
                    <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => switchTab(key)}
                        className={`px-3 py-2 text-sm -mb-px border-b-2 ${tab === key ? 'border-blue-600 text-blue-700 font-medium' : 'border-transparent text-slate-500'}`}>
                        {label}
                    </button>
                ))}
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            <div className="flex flex-wrap items-end gap-4">
                <label className="text-sm text-slate-600">
                    <span className="block mb-1">Category</span>
                    <select className={inputCls} value={categoryId} onChange={(e) => { setCategoryId(e.target.value); setSelected([]); }}>
                        <option value="">All categories</option>
                        {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                    </select>
                </label>
                <button type="button" onClick={load} className="flex items-center gap-2 px-3 py-2 rounded-lg text-sm bg-slate-100 hover:bg-slate-200">
                    <RefreshCw size={14} /> Refresh
                </button>
                {isSuper && (
                    <>
                        <label className="text-sm text-slate-600">
                            <span className="block mb-1">Seconds between devices</span>
                            <input type="number" min="0" max="3600" className={`${inputCls} w-28`} value={rate} onChange={(e) => setRate(e.target.value)} />
                        </label>
                        <button type="button" disabled={busy || supported.length === 0}
                            onClick={() => (categoryId ? request({ scope: 'category', category_id: Number(categoryId) }) : request({ scope: 'all' }))}
                            className="px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                            {categoryId ? 'Dry run on category' : 'Dry run on all'}
                        </button>
                        <button type="button" disabled={busy || selected.length === 0}
                            onClick={() => request({ scope: 'nas', nas_ids: selected })}
                            className="px-3 py-2 rounded-lg text-sm bg-blue-600 text-white disabled:opacity-50">
                            Dry run on selected ({selected.length})
                        </button>
                    </>
                )}
            </div>

            <table className="w-full text-sm bg-white rounded-xl border border-slate-200">
                <thead>
                    <tr className="text-left text-slate-500">
                        {isSuper && <th className="p-2 w-8"></th>}
                        <th className="p-2">Device</th><th>Category</th><th>Platform</th>
                        {radius && <th>Eligibility</th>}
                        <th>State</th>
                        {!radius && <th>Generation</th>}
                        <th>Last rotated</th>
                        {!radius && <th>Rotation due</th>}
                        <th>Last error</th><th></th>
                    </tr>
                </thead>
                <tbody>
                    {accounts.map((a) => (
                        <tr key={a.nas_id} className="border-t border-slate-100">
                            {isSuper && (
                                <td className="p-2">
                                    <input type="checkbox" aria-label={`Select ${a.name}`} disabled={!a.supported}
                                        checked={selected.includes(a.nas_id)} onChange={() => toggle(a.nas_id)} />
                                </td>
                            )}
                            <td className="p-2">{a.name}</td>
                            <td>{a.category_name || '-'}</td>
                            <td>{a.platform || '-'}</td>
                            {radius && (
                                <td>
                                    <Badge state={a.eligible ? 'eligible' : 'not eligible'} />
                                    {a.reason && <span className="ml-2 text-slate-500">{a.reason}</span>}
                                </td>
                            )}
                            <td><Badge state={a.state} /></td>
                            {!radius && <td>{a.generation}</td>}
                            <td>{when(a.last_rotated_at)}</td>
                            {!radius && <td>{when(a.rotate_due_at)}</td>}
                            <td className="text-slate-600">{a.last_error || ''}</td>
                            <td>
                                {!radius && canReveal && a.state !== 'none' && (
                                    <button type="button" aria-label={`Reveal ${a.name}`} onClick={() => reveal(a)}
                                        className="flex items-center gap-1 text-blue-600 hover:underline">
                                        <Eye size={14} /> Reveal
                                    </button>
                                )}
                                {radius && isSuper && a.state === 'manual' && (
                                    <div className="flex gap-3">
                                        <button type="button" aria-label={`Show secrets of ${a.name}`} onClick={() => showReview(a)}
                                            className="flex items-center gap-1 text-blue-600 hover:underline">
                                            <Eye size={14} /> Show secrets
                                        </button>
                                        <button type="button" aria-label={`Mark ${a.name} resolved`} onClick={() => setResolving(a)}
                                            className="text-slate-600 hover:underline">
                                            Mark resolved
                                        </button>
                                    </div>
                                )}
                            </td>
                        </tr>
                    ))}
                    {accounts.length === 0 && (
                        <tr><td colSpan={10} className="p-4 text-center text-slate-400">{radius ? 'No devices.' : 'No managed devices.'}</td></tr>
                    )}
                </tbody>
            </table>

            {job && <JobPanel job={job} canConfirm={isSuper} onConfirm={confirm} busy={busy} />}
            {secret && <RevealModal nas={secret.nas} secret={secret} onClose={() => setSecret(null)} />}
            {review && <ReviewSecretsModal nas={review.nas} secrets={review.secrets} onClose={() => setReview(null)} />}
            {resolving && <ResolveReviewModal nas={resolving} busy={busy} onConfirm={resolve} onClose={() => setResolving(null)} />}
        </div>
    );
}

export default CredentialRotation;

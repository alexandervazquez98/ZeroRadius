import { useState } from 'react';
import { Puzzle } from 'lucide-react';
import { useModules } from '../context/ModulesContext';
import ModulesService from '../services/modules';
import useConfirm from '../hooks/useConfirm';

/**
 * Optional modules (#264). Superadmin only: enable or disable each NetDevOps
 * module. A disabled module exposes no routes, pages or workers.
 */
function ModulesPage() {
    const { modules, loaded, replace } = useModules();
    const [busy, setBusy] = useState(null);
    const [error, setError] = useState(null);
    const { ask, confirmDialog } = useConfirm();

    const toggle = async (m) => {
        setBusy(m.key);
        setError(null);
        try {
            replace(await ModulesService.setEnabled(m.key, !m.enabled));
        } catch (err) {
            setError(err?.response?.data?.detail || `Could not change ${m.name}`);
        } finally {
            setBusy(null);
        }
    };

    return (
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <Puzzle className="text-blue-600" />
                <div>
                    <h1 className="text-2xl font-bold text-slate-800">Modules</h1>
                    <p className="text-slate-500 text-sm">
                        Optional features. A disabled module has no pages, endpoints or background jobs.
                    </p>
                </div>
            </div>

            {error && (
                <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>
            )}

            {!loaded ? (
                <p className="text-slate-500">Loading…</p>
            ) : (
                <div className="bg-white rounded-xl border border-slate-200 divide-y divide-slate-100">
                    {modules.map((m) => (
                        <div key={m.key} className="flex items-center justify-between gap-4 px-5 py-4">
                            <div>
                                <div className="font-semibold text-slate-800">{m.name}</div>
                                <div className="text-sm text-slate-500">{m.description}</div>
                            </div>
                            <div className="flex items-center gap-3">
                                <span className={`text-xs font-semibold px-2 py-1 rounded-full ${m.enabled
                                    ? 'bg-emerald-100 text-emerald-700'
                                    : 'bg-slate-100 text-slate-500'}`}>
                                    {m.enabled ? 'Enabled' : 'Disabled'}
                                </span>
                                <button
                                    type="button"
                                    aria-label={`${m.enabled ? 'Disable' : 'Enable'} ${m.name}`}
                                    disabled={busy === m.key}
                                    onClick={() => (m.enabled ? ask({
                                        title: 'Disable module',
                                        confirmLabel: 'Disable',
                                        body: <p>Disable <strong>{m.name}</strong>? Its pages disappear for everyone and its background jobs stop.</p>,
                                        onConfirm: () => toggle(m),
                                    }) : toggle(m))}
                                    className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 ${m.enabled
                                        ? 'bg-slate-200 text-slate-700 hover:bg-slate-300'
                                        : 'bg-blue-600 text-white hover:bg-blue-700'}`}
                                >
                                    {m.enabled ? 'Disable' : 'Enable'}
                                </button>
                            </div>
                        </div>
                    ))}
                </div>
            )}
            {confirmDialog}
        </div>
    );
}

export default ModulesPage;

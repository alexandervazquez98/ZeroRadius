import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import api from '../api';
import { useAuth } from '../context/AuthContext';
import { size, utcTime } from '../utils/backupFormat';
import RecoveryKeyModal from './RecoveryKeyModal';

/**
 * ServerFilesCard (#335): encrypted copy of what the database backup does not
 * hold (.env, certificates, configuration history). A superadmin creates the
 * recovery key that opens it.
 */
const ServerFilesCard = () => {
    const [open, setOpen] = useState(false);
    const canCreate = useAuth()?.role === 'superadmin';
    const { data, isLoading, isError } = useQuery({
        queryKey: ['server-files'],
        queryFn: () => api.get('/system/server-files').then((r) => r.data),
        refetchInterval: 60000,
    });
    if (isLoading) return null;

    const alert = isError || data?.alert;
    const key = data?.key;

    return (
        <section
            data-testid="server-files"
            data-state={alert ? 'alert' : 'ok'}
            className={`rounded-lg border p-4 ${alert ? 'bg-amber-50 border-amber-200' : 'bg-white border-slate-200 shadow'}`}
        >
            <div className="flex items-start justify-between gap-4">
                <div>
                    <h3 className="text-lg font-semibold text-slate-800">Server files copy</h3>
                    <p className="text-sm text-slate-500">
                        Encrypted copy of the settings, certificates and configuration history of the
                        primary. It travels to every node with the database.
                    </p>
                </div>
                {canCreate && !isError && (
                    <button
                        type="button"
                        onClick={() => setOpen(true)}
                        className="shrink-0 px-3 py-2 text-sm rounded border border-slate-300 bg-white hover:bg-slate-50"
                    >
                        {key ? 'Replace recovery key' : 'Create recovery key'}
                    </button>
                )}
            </div>
            {isError ? (
                <p className="mt-2 text-sm text-amber-800">Status of the server files copy unavailable.</p>
            ) : (
                <>
                    {data.reasons?.length > 0 && (
                        <ul data-testid="server-files-reasons" className="mt-2 text-sm text-amber-800 list-disc list-inside">
                            {data.reasons.map((r) => (
                                <li key={r}>{r}</li>
                            ))}
                        </ul>
                    )}
                    {key && (
                        <dl className="mt-3 grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                            <div>
                                <dt className="text-slate-500">Last copy</dt>
                                <dd>
                                    {data.last_copy
                                        ? `${utcTime(data.last_copy.created_at)}, ${size(data.last_copy.size_bytes)}`
                                        : 'Pending'}
                                </dd>
                            </div>
                            <div>
                                <dt className="text-slate-500">Last check for changes</dt>
                                <dd>{utcTime(data.last_check)}</dd>
                            </div>
                            <div>
                                <dt className="text-slate-500">Recovery key</dt>
                                <dd>
                                    <span className="font-mono">{key.fingerprint}</span>, by {key.created_by}
                                </dd>
                            </div>
                            <div>
                                <dt className="text-slate-500">Key created</dt>
                                <dd>{utcTime(key.created_at)}</dd>
                            </div>
                        </dl>
                    )}
                </>
            )}
            {open && <RecoveryKeyModal replacing={Boolean(key)} onClose={() => setOpen(false)} />}
        </section>
    );
};

export default ServerFilesCard;

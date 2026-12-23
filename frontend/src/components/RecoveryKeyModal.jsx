import React, { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import api from '../api';

/**
 * RecoveryKeyModal (#335): creates the recovery key after a password check and
 * shows it once. It closes only when the user confirms that the key is stored.
 */
const RecoveryKeyModal = ({ replacing, onClose }) => {
    const queryClient = useQueryClient();
    const [password, setPassword] = useState('');
    const [stored, setStored] = useState(false);
    const [created, setCreated] = useState(null);
    // As it was on opening: once created, the page already knows of a key.
    const [title] = useState(replacing ? 'Replace recovery key' : 'Create recovery key');

    const mutation = useMutation({
        mutationFn: (body) => api.post('/system/server-files/recovery-key', body).then((r) => r.data),
        // The result holds the key: do not keep it in the mutation cache.
        gcTime: 0,
        onSuccess: (data) => {
            setPassword('');
            setCreated(data);
            queryClient.invalidateQueries({ queryKey: ['server-files'] });
        },
    });

    const submit = (e) => {
        e.preventDefault();
        mutation.mutate({ password });
    };
    const error = mutation.error?.response?.data?.detail || mutation.error?.message;

    return (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-50">
            <div
                role="dialog"
                aria-modal="true"
                aria-label={title}
                className="bg-white rounded-lg shadow-lg w-full max-w-lg p-6"
            >
                <h3 className="text-lg font-bold text-slate-800">{title}</h3>
                {created ? (
                    <div className="mt-4 space-y-4">
                        <p className="text-sm text-slate-700">
                            Store this key outside the servers, for example in a password manager. It is
                            shown <strong>only now</strong>: without it nobody can open the copies made with it.
                        </p>
                        <code
                            data-testid="recovery-key"
                            className="block p-3 rounded bg-slate-100 border border-slate-200 font-mono text-sm break-all select-all"
                        >
                            {created.recovery_key}
                        </code>
                        <p className="text-sm text-slate-500">
                            Key <span className="font-mono">{created.fingerprint}</span>. The first copy is made
                            within a few minutes.
                        </p>
                        <label className="flex items-center gap-2 text-sm">
                            <input type="checkbox" checked={stored} onChange={(e) => setStored(e.target.checked)} />
                            I stored the recovery key
                        </label>
                        <div className="flex justify-end">
                            <button
                                type="button"
                                disabled={!stored}
                                onClick={onClose}
                                className="px-3 py-2 text-sm rounded bg-indigo-600 text-white disabled:opacity-50"
                            >
                                Done
                            </button>
                        </div>
                    </div>
                ) : (
                    <form onSubmit={submit} className="mt-4 space-y-4">
                        <p className="text-sm text-slate-600">
                            {replacing
                                ? 'New copies will need the new key. The copies made until now still need the current one: keep both.'
                                : 'The key opens the encrypted copy of the server files if the primary is lost.'}
                        </p>
                        <div>
                            <label htmlFor="recovery-key-password" className="block text-sm font-medium text-slate-700">
                                Your password
                            </label>
                            <input
                                id="recovery-key-password"
                                type="password"
                                autoComplete="current-password"
                                autoFocus
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                className="mt-1 w-full rounded border border-slate-300 px-3 py-2 text-sm"
                            />
                        </div>
                        {error && (
                            <div role="alert" className="p-2 bg-red-50 border border-red-200 text-red-700 text-sm rounded">
                                {typeof error === 'string' ? error : 'The recovery key was not created.'}
                            </div>
                        )}
                        <div className="flex justify-end gap-2">
                            <button type="button" onClick={onClose} className="px-3 py-2 text-sm rounded border border-slate-300">
                                Cancel
                            </button>
                            <button
                                type="submit"
                                disabled={!password || mutation.isPending}
                                className="px-3 py-2 text-sm rounded bg-indigo-600 text-white disabled:opacity-50"
                            >
                                Create key
                            </button>
                        </div>
                    </form>
                )}
            </div>
        </div>
    );
};

export default RecoveryKeyModal;

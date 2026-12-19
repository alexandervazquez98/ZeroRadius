import React, { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import api from '../api';

/**
 * UpdateOrderModal (#251): password-confirmed authorize or cancel of a replica
 * update order. The server enforces every rule; its reason is shown as is.
 *
 * mode "authorize": node, offer {version, tag, commit_sha}.
 * mode "cancel": node, orderId.
 */
const UpdateOrderModal = ({ mode, node, offer, orderId, onClose }) => {
    const queryClient = useQueryClient();
    const [password, setPassword] = useState('');
    const cancel = mode === 'cancel';
    const title = cancel ? `Cancel update of ${node.node_name}` : `Update ${node.node_name}`;

    const mutation = useMutation({
        mutationFn: (body) =>
            api
                .post(
                    cancel
                        ? `/nodes/update-orders/${orderId}/cancel`
                        : `/nodes/${encodeURIComponent(node.node_name)}/update-orders`,
                    body,
                )
                .then((r) => r.data),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['nodes'] });
            onClose();
        },
    });

    const submit = (e) => {
        e.preventDefault();
        mutation.mutate({ password });
    };
    const error = mutation.error?.response?.data?.detail || mutation.error?.message;

    return (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-50">
            <form
                role="dialog"
                aria-modal="true"
                aria-label={title}
                onSubmit={submit}
                className="bg-white rounded-lg shadow-lg w-full max-w-md p-6 space-y-4"
            >
                <h3 className="text-lg font-bold text-slate-800">{title}</h3>
                {cancel ? (
                    <p className="text-sm text-slate-600">
                        The order for {node.node_name} is withdrawn before the replica starts it.
                    </p>
                ) : (
                    <dl className="text-sm grid grid-cols-3 gap-y-1">
                        <dt className="text-slate-500">Node</dt>
                        <dd className="col-span-2">{node.node_name}</dd>
                        <dt className="text-slate-500">Version</dt>
                        <dd className="col-span-2">{node.version} → {offer.version}</dd>
                        <dt className="text-slate-500">Tag</dt>
                        <dd className="col-span-2">{offer.tag}</dd>
                        <dt className="text-slate-500">Commit</dt>
                        <dd className="col-span-2 font-mono">{offer.commit_sha.slice(0, 7)}</dd>
                    </dl>
                )}
                <div>
                    <label htmlFor="update-order-password" className="block text-sm font-medium text-slate-700">
                        Your password
                    </label>
                    <input
                        id="update-order-password"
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
                        {error}
                    </div>
                )}
                <div className="flex justify-end gap-2">
                    <button type="button" onClick={onClose} className="px-3 py-2 text-sm rounded border border-slate-300">
                        Close
                    </button>
                    <button
                        type="submit"
                        disabled={!password || mutation.isPending}
                        className="px-3 py-2 text-sm rounded bg-indigo-600 text-white disabled:opacity-50"
                    >
                        {cancel ? 'Cancel order' : 'Authorize update'}
                    </button>
                </div>
            </form>
        </div>
    );
};

export default UpdateOrderModal;

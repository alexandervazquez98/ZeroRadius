import React from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import GroupsService from '../services/groups';
import { macroUsageText } from '../utils/macroUsage';

const detail = (err) => {
    const d = err?.response?.data?.detail;
    return typeof d === 'string' ? d : null;
};

/** Shows who loses access before deleting a RADIUS macro (#330). */
function DeleteMacroModal({ groupname, onDeleted, onClose }) {
    const { hasRole } = useAuth();
    const { data: usage, isError, isFetching, refetch } = useQuery({
        queryKey: ['groups', 'usage', groupname],
        queryFn: () => GroupsService.getUsage(groupname),
        staleTime: 0,
    });
    const mutation = useMutation({
        mutationFn: () => GroupsService.deleteGroup(groupname, usage.token),
        onSuccess: onDeleted,
        // The affected users may have changed since they were shown.
        onError: () => refetch(),
    });
    const inUse = usage?.users.length > 0;
    // The API only lets a superadmin delete access policies.
    const blocked = usage?.policies > 0 && !hasRole(['superadmin']);

    return (
        <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm flex items-center justify-center p-4 z-50">
            <div role="dialog" aria-label="Eliminar política" className="bg-white rounded-xl p-6 w-full max-w-md shadow-2xl space-y-3">
                <h3 className="text-xl font-black text-slate-800">Eliminar política</h3>
                <p className="text-sm text-slate-700">
                    ¿Eliminar <strong>{groupname}</strong> con todos sus atributos? No se puede deshacer.
                </p>
                {!usage && !isError && <p className="text-sm text-slate-500">Revisando quién la usa…</p>}
                {isError && <p role="alert" className="text-sm text-rose-700">No se pudo revisar quién usa esta política. Cierra e inténtalo de nuevo.</p>}
                {usage && !inUse && <p className="text-sm text-slate-600">Ningún usuario la usa.</p>}
                {inUse && (
                    <div className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-sm text-amber-900 space-y-2">
                        <p className="font-bold">Afecta a {macroUsageText(usage)}:</p>
                        <ul className="max-h-40 overflow-y-auto font-mono text-xs space-y-0.5">
                            {usage.users.map(u => <li key={u.username}>{u.username}</li>)}
                        </ul>
                        <p>
                            {blocked
                                ? 'Solo un superadmin puede eliminar políticas de acceso.'
                                : usage.policies > 0 && 'También se eliminan esas políticas de acceso. RADIUS rechazará a estos usuarios donde ninguna otra política los cubra.'}
                        </p>
                        <p>
                            {blocked ? 'Primero asígnales otra en' : 'Para conservar su acceso, primero asígnales otra en'}{' '}
                            <Link to="/access-policies" className="font-bold underline">Access Policies</Link>.
                        </p>
                    </div>
                )}
                {mutation.isError && (
                    <p role="alert" className="text-sm text-rose-700">{detail(mutation.error) || 'Error al eliminar la política'}</p>
                )}
                <div className="flex gap-2 justify-end pt-3 border-t">
                    <button type="button" onClick={onClose} className="px-4 py-2 text-gray-500 hover:bg-gray-100 rounded-lg font-bold">Cancelar</button>
                    <button
                        type="button"
                        onClick={() => mutation.mutate()}
                        disabled={!usage || blocked || isFetching || mutation.isPending}
                        className="px-4 py-2 bg-rose-600 text-white font-black rounded-lg hover:bg-rose-700 disabled:opacity-50"
                    >
                        {inUse ? 'Eliminar de todos modos' : 'Eliminar'}
                    </button>
                </div>
            </div>
        </div>
    );
}

export default DeleteMacroModal;

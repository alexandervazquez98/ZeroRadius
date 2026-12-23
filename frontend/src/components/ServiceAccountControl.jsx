import { useEffect, useState } from 'react';
import GroupsService from '../services/groups';
import useConfirm from '../hooks/useConfirm';
import { SERVICE_ACCOUNT_GROUP, SERVICE_ACCOUNT_PRIORITY } from '../constants/serviceAccounts';

/**
 * Whether credential profiles may use this RADIUS user (#303). Applies at once,
 * apart from the rest of the form.
 */
function ServiceAccountControl({ username, attribute }) {
    const [member, setMember] = useState(null); // null = not known yet
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState(null);
    const { ask, confirmDialog } = useConfirm();

    useEffect(() => {
        let current = true;
        GroupsService.getUserGroups(username)
            .then((groups) => current && setMember(groups.some((g) => g.groupname === SERVICE_ACCOUNT_GROUP)))
            .catch(() => current && setError('Could not read the groups of this user'));
        return () => { current = false; };
    }, [username]);

    const apply = async (next) => {
        setBusy(true);
        setError(null);
        try {
            if (next) await GroupsService.assignUserToGroup(username, SERVICE_ACCOUNT_GROUP, SERVICE_ACCOUNT_PRIORITY);
            else await GroupsService.removeUserFromGroup(username, SERVICE_ACCOUNT_GROUP);
            setMember(next);
        } catch (err) {
            const detail = err?.response?.data?.detail;
            setError(typeof detail === 'string' ? detail : 'Could not change the group');
        } finally {
            setBusy(false);
        }
    };

    // Only a Cleartext-Password can be used; a member can always be removed.
    if (!error && !member && attribute.toLowerCase() !== 'cleartext-password') return null;

    return (
        <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-sm text-gray-600 space-y-2">
            {member === null && !error && <p>Checking service account…</p>}
            {member !== null && (
                <>
                    <p>
                        {member
                            ? 'Service account: credential profiles in Device Access can use this user.'
                            : 'Not a service account: credential profiles in Device Access cannot use this user.'}
                    </p>
                    <button type="button" disabled={busy} onClick={() => (member ? ask({
                        title: 'Remove from service accounts',
                        confirmLabel: 'Remove',
                        body: <p>Remove <strong>{username}</strong> from the service accounts? Credential profiles in Device Access can no longer use it.</p>,
                        onConfirm: () => apply(false),
                    }) : apply(true))}
                        className="px-3 py-1.5 rounded-lg bg-white border border-slate-300 hover:bg-slate-100 disabled:opacity-50">
                        {member ? 'Remove from service accounts' : 'Allow as service account'}
                    </button>
                </>
            )}
            {error && <p role="alert" className="text-rose-700">{error}</p>}
            {confirmDialog}
        </div>
    );
}

export default ServiceAccountControl;

import { useEffect, useState } from 'react';
import GroupsService from '../services/groups';
import useConfirm from '../hooks/useConfirm';

/**
 * A mark of a RADIUS user, kept as a reserved group. It applies at once, apart
 * from the rest of the form. `confirmAdd` and `confirmRemove` are the dialogs;
 * without `confirmAdd` the mark is set at once.
 */
function AccountMarkControl({
    username, group, priority, canAdd = true, checking, memberText, otherText,
    addLabel, removeLabel, confirmAdd, confirmRemove, onChange,
}) {
    const [member, setMember] = useState(null); // null = not known yet
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState(null);
    const { ask, confirmDialog } = useConfirm();

    useEffect(() => {
        let current = true;
        GroupsService.getUserGroups(username)
            .then((groups) => current && setMember(groups.some((g) => g.groupname === group)))
            .catch(() => current && setError('Could not read the groups of this user'));
        return () => { current = false; };
    }, [username, group]);

    const apply = async (next) => {
        setBusy(true);
        setError(null);
        try {
            if (next) await GroupsService.assignUserToGroup(username, group, priority);
            else await GroupsService.removeUserFromGroup(username, group);
            setMember(next);
            onChange?.();
        } catch (err) {
            const detail = err?.response?.data?.detail;
            setError(typeof detail === 'string' ? detail : 'Could not change the group');
        } finally {
            setBusy(false);
        }
    };

    const toggle = () => {
        const dialog = member ? confirmRemove : confirmAdd;
        if (dialog) ask({ ...dialog, onConfirm: () => apply(!member) });
        else apply(!member);
    };

    // A member can always be removed.
    if (!error && !member && !canAdd) return null;

    return (
        <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 text-sm text-gray-600 space-y-2">
            {member === null && !error && <p>{checking}</p>}
            {member !== null && (
                <>
                    <p>{member ? memberText : otherText}</p>
                    <button type="button" disabled={busy} onClick={toggle}
                        className="px-3 py-1.5 rounded-lg bg-white border border-slate-300 hover:bg-slate-100 disabled:opacity-50">
                        {member ? removeLabel : addLabel}
                    </button>
                </>
            )}
            {error && <p role="alert" className="text-rose-700">{error}</p>}
            {confirmDialog}
        </div>
    );
}

export default AccountMarkControl;

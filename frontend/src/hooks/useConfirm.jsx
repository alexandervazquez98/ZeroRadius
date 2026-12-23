import { useState } from 'react';
import ConfirmDialog from '../components/ConfirmDialog';

/**
 * `ask({ title, body, confirmLabel, onConfirm })` opens the shared confirmation;
 * render `confirmDialog` somewhere in the page. `asking` is true while it is open.
 */
export default function useConfirm() {
    const [request, setRequest] = useState(null);
    const close = () => setRequest(null);
    let confirmDialog = null;
    if (request) {
        const { body, onConfirm, ...props } = request;
        confirmDialog = (
            <ConfirmDialog {...props} onClose={close} onConfirm={() => { close(); onConfirm(); }}>{body}</ConfirmDialog>
        );
    }
    return { ask: setRequest, confirmDialog, asking: request !== null };
}

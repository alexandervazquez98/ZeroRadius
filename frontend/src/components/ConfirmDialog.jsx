import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';

/**
 * The confirmation every page shows before deleting something or changing many
 * things at once (#330). Cancel has the focus, and Escape cancels.
 */
function ConfirmDialog({ title, children, confirmLabel = 'Delete', cancelLabel = 'Cancel', danger = true, disabled = false, onConfirm, onClose }) {
    const close = useRef(onClose);
    useEffect(() => { close.current = onClose; });
    useEffect(() => {
        const onKeyDown = (e) => { if (e.key === 'Escape') close.current(); };
        document.addEventListener('keydown', onKeyDown);
        return () => document.removeEventListener('keydown', onKeyDown);
    }, []);

    return createPortal(
        <div className="fixed inset-0 bg-slate-900/50 flex items-center justify-center p-4 z-[60]">
            <div role="dialog" aria-modal="true" aria-label={title} className="bg-white rounded-xl shadow-2xl w-full max-w-md p-6 space-y-3 text-left text-sm text-slate-700">
                <h3 className="text-lg font-bold text-slate-800">{title}</h3>
                {children}
                <div className="flex justify-end gap-2 pt-2">
                    <button type="button" autoFocus onClick={onClose} className="px-4 py-2 rounded-lg text-slate-700 bg-slate-100 hover:bg-slate-200">{cancelLabel}</button>
                    <button type="button" onClick={onConfirm} disabled={disabled}
                        className={`px-4 py-2 rounded-lg text-white disabled:opacity-50 ${danger ? 'bg-rose-600 hover:bg-rose-700' : 'bg-blue-600 hover:bg-blue-700'}`}>
                        {confirmLabel}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
}

export default ConfirmDialog;

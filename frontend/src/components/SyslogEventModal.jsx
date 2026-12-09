import React, { useEffect, useState } from 'react';
import dayjs from 'dayjs';
import { X, Copy, Check } from 'lucide-react';
import { parseServerTime } from '../utils/serverTime';
import { SEVERITY_LABELS, FACILITY_LABELS, codeLabel, getHashStatus } from '../constants/syslog';

const Field = ({ label, children, mono = false }) => (
    <div>
        <dt className="text-[9px] font-black text-slate-400 uppercase tracking-widest">{label}</dt>
        <dd className={`text-sm text-slate-700 break-all ${mono ? 'font-mono' : ''}`}>{children}</dd>
    </div>
);

// Full view of one syslog event (#187). Built from the row the list already
// returned, so opening it makes no request.
const SyslogEventModal = ({ event, onClose }) => {
    const [copied, setCopied] = useState(false);

    useEffect(() => {
        const onKey = (e) => e.key === 'Escape' && onClose();
        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [onClose]);

    const copyMessage = async () => {
        try {
            await navigator.clipboard.writeText(event.message);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
        } catch {
            // Clipboard can be blocked (non-HTTPS origin); the text stays selectable.
        }
    };

    const hashStatus = getHashStatus(event);

    return (
        <div
            data-testid="syslog-modal-backdrop"
            className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-50"
            onClick={onClose}
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-labelledby="syslog-event-title"
                className="bg-white rounded-2xl shadow-lg w-full max-w-3xl max-h-[90vh] flex flex-col"
                onClick={e => e.stopPropagation()}
            >
                <div className="flex justify-between items-center p-4 border-b border-slate-100">
                    <h3 id="syslog-event-title" className="text-lg font-bold text-slate-800">Syslog event</h3>
                    <button onClick={onClose} className="text-slate-400 hover:text-slate-600" aria-label="Close">
                        <X size={20} />
                    </button>
                </div>

                <div className="p-4 space-y-4 overflow-y-auto">
                    <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <Field label="Received (local)">
                            {parseServerTime(event.received_at).format('YYYY-MM-DD HH:mm:ss')}
                        </Field>
                        <Field label="Received (UTC)">
                            {`${dayjs.utc(event.received_at).format('YYYY-MM-DD HH:mm:ss')} UTC`}
                        </Field>
                        <Field label="NAS name">{event.nas_name || 'Unregistered'}</Field>
                        <Field label="Device IP" mono>{event.device_ip}</Field>
                        <Field label="Severity">{codeLabel(event.severity, SEVERITY_LABELS)}</Field>
                        <Field label="Facility">{codeLabel(event.facility, FACILITY_LABELS)}</Field>
                        <Field label="Program">{event.program || '-'}</Field>
                        <Field label="Integrity">{hashStatus.label}</Field>
                    </dl>

                    <div>
                        <div className="flex justify-between items-center mb-1">
                            <span className="text-[9px] font-black text-slate-400 uppercase tracking-widest">Message</span>
                            <button
                                onClick={copyMessage}
                                className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-700"
                            >
                                {copied ? <Check size={14} /> : <Copy size={14} />}
                                {copied ? 'Copied' : 'Copy'}
                            </button>
                        </div>
                        <pre
                            data-testid="syslog-full-message"
                            className="bg-slate-50 border border-slate-200 rounded-xl p-3 text-xs text-slate-700 whitespace-pre-wrap break-all font-mono"
                        >{event.message}</pre>
                    </div>

                    <dl className="grid grid-cols-1 gap-3">
                        <Field label="Hash" mono>{event.hash || '-'}</Field>
                        <Field label="Previous hash" mono>{event.previous_hash || '-'}</Field>
                    </dl>
                </div>
            </div>
        </div>
    );
};

export default SyslogEventModal;

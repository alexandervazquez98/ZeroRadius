import { useState, useEffect, useRef } from 'react';
import { Bell } from 'lucide-react';
import api from '../api';

/**
 * NotificationBell — #197
 * Bell in the header with the number of unread notifications. Opens a list of
 * recent notifications; "Mark as read" acknowledges one for every admin and
 * "Mark all as read" acknowledges all of them. Read items stay visible,
 * dimmed, with who acknowledged them. Polls the unread count every minute.
 * Only visible to admin/superadmin (Layout handles role gating).
 */
const LEVEL_COLOR = { info: '#2563EB', warning: '#D97706', error: '#DC2626' };
const LIST_LIMIT = 20;

const when = (iso) => (iso ? new Date(iso).toLocaleString() : '');

function NotificationBell() {
    const [unread, setUnread] = useState(0);
    const [open, setOpen] = useState(false);
    const [items, setItems] = useState(null);
    const [error, setError] = useState(null);
    const panel = useRef(null);

    const fetchCount = async () => {
        try {
            const res = await api.get('/notifications/unread-count');
            setUnread(res.data.unread);
        } catch (e) {
            // Keep the last count; the bell stays usable.
        }
    };

    const fetchList = async () => {
        try {
            const res = await api.get('/notifications', { params: { limit: LIST_LIMIT } });
            setItems(res.data.items);
            setError(null);
        } catch (e) {
            setError('Could not load notifications');
        }
    };

    useEffect(() => {
        fetchCount();
        const interval = setInterval(fetchCount, 60_000);
        return () => clearInterval(interval);
    }, []);

    useEffect(() => {
        if (!open) return undefined;
        const close = (e) => {
            if (panel.current && !panel.current.contains(e.target)) setOpen(false);
        };
        document.addEventListener('mousedown', close);
        return () => document.removeEventListener('mousedown', close);
    }, [open]);

    const toggle = () => {
        if (!open) fetchList();
        setOpen(o => !o);
    };

    const ack = async (id) => {
        try {
            const res = await api.post(`/notifications/${id}/ack`);
            setItems(list => list.map(n => (n.id === id ? res.data : n)));
            setError(null);
        } catch (e) {
            setError('Could not mark the notification as read');
        }
        fetchCount();
    };

    const ackAll = async () => {
        try {
            await api.post('/notifications/ack-all');
        } catch (e) {
            setError('Could not mark the notifications as read');
            return;
        }
        await Promise.all([fetchList(), fetchCount()]);
    };

    return (
        <div className="relative" ref={panel}>
            <button
                data-testid="notification-bell"
                onClick={toggle}
                aria-label={unread ? `Notifications: ${unread} unread` : 'Notifications'}
                title="Notifications"
                className="relative flex items-center p-1.5 rounded-full text-gray-500 hover:bg-gray-100"
            >
                <Bell size={18} />
                {unread > 0 && (
                    <span
                        data-testid="notification-count"
                        className="absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 rounded-full bg-red-600 text-white text-[10px] font-bold flex items-center justify-center"
                    >
                        {unread > 99 ? '99+' : unread}
                    </span>
                )}
            </button>

            {open && (
                <div className="absolute right-0 mt-2 w-96 max-h-[28rem] overflow-auto bg-white border border-gray-200 rounded-lg shadow-lg z-50">
                    <div className="flex items-center justify-between px-4 py-2 border-b border-gray-100">
                        <span className="text-sm font-semibold text-gray-700">Notifications</span>
                        <button
                            onClick={ackAll}
                            disabled={!items?.some(n => !n.acked_at)}
                            className="text-xs text-blue-600 hover:underline disabled:text-gray-300 disabled:no-underline"
                        >
                            Mark all as read
                        </button>
                    </div>
                    {error && (
                        <p data-testid="notification-error" className="px-4 py-2 text-xs text-red-600">{error}</p>
                    )}
                    {items === null ? (
                        !error && <p className="px-4 py-3 text-sm text-gray-400">Loading...</p>
                    ) : items.length === 0 ? (
                        <p className="px-4 py-3 text-sm text-gray-400">No notifications</p>
                    ) : (
                        <ul>
                            {items.map(n => {
                                const read = Boolean(n.acked_at);
                                return (
                                    <li
                                        key={n.id}
                                        data-testid={`notification-${n.id}`}
                                        data-read={String(read)}
                                        className={`px-4 py-3 border-b border-gray-50 text-sm ${read ? 'opacity-50' : ''}`}
                                    >
                                        <div className="flex items-start justify-between gap-2">
                                            <span className="font-semibold" style={{ color: LEVEL_COLOR[n.level] || '#374151' }}>
                                                {n.title}
                                            </span>
                                            {!read && (
                                                <button
                                                    onClick={() => ack(n.id)}
                                                    aria-label={`Mark as read: ${n.title}`}
                                                    className="shrink-0 text-xs text-blue-600 hover:underline"
                                                >
                                                    Mark as read
                                                </button>
                                            )}
                                        </div>
                                        <p className="text-gray-600 break-words">{n.message}</p>
                                        <p className="text-xs text-gray-400 mt-1">
                                            {when(n.created_at)}
                                            {read && ` · Read by ${n.acked_by} at ${when(n.acked_at)}`}
                                        </p>
                                    </li>
                                );
                            })}
                        </ul>
                    )}
                </div>
            )}
        </div>
    );
}

export default NotificationBell;

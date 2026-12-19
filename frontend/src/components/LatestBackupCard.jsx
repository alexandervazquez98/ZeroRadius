import React from 'react';
import { useQuery } from '@tanstack/react-query';
import dayjs from 'dayjs';
import api from '../api';
import { utcTime, duration, size, result } from '../utils/backupFormat';

/**
 * LatestBackupCard — #199
 * Latest full backup on the Nodes page: result, start, end, duration, size and
 * file (#197 run details), the last binlog copy and the next scheduled full
 * backup (BACKUP_TIME) in UTC and local time. Red with the reasons when the
 * backup status is in alert. Same data as the header Backup indicator.
 */
export const useBackupStatus = () =>
    useQuery({
        queryKey: ['backup-status'],
        queryFn: () => api.get('/system/backup-status').then((r) => r.data),
        refetchInterval: 60000,
    });

const Field = ({ id, label, children }) => (
    <div>
        <dt className="text-xs font-medium text-slate-500 uppercase">{label}</dt>
        <dd data-testid={`backup-${id}`} className="mt-1 text-sm text-slate-800 break-all">
            {children}
        </dd>
    </div>
);

const LatestBackupCard = () => {
    const { data, isLoading, isError } = useBackupStatus();
    if (isLoading) return null;

    const alert = isError || data?.alert;
    const full = data?.full;
    const next = data?.next_full_at;

    return (
        <section
            data-testid="latest-backup"
            data-state={alert ? 'alert' : 'ok'}
            className={`rounded-lg border p-4 ${alert ? 'bg-red-50 border-red-200' : 'bg-white border-slate-200 shadow'}`}
        >
            <h3 className={`text-lg font-semibold ${alert ? 'text-red-700' : 'text-slate-800'}`}>Latest backup</h3>
            {isError ? (
                <p className="mt-2 text-sm text-red-700">Backup status unavailable.</p>
            ) : (
                <>
                    {data.reasons?.length > 0 && (
                        <ul data-testid="backup-reasons" className="mt-2 text-sm text-red-700 list-disc list-inside">
                            {data.reasons.map((r) => (
                                <li key={r}>{r}</li>
                            ))}
                        </ul>
                    )}
                    {!full && <p className="mt-2 text-sm text-slate-500">No full backup recorded.</p>}
                    <dl className="mt-3 grid grid-cols-2 md:grid-cols-4 gap-4">
                        {full && (
                            <>
                                <Field id="result" label="Result">{result(full)}</Field>
                                <Field id="started" label="Started">{utcTime(full.started_at)}</Field>
                                <Field id="finished" label="Finished">{utcTime(full.finished_at)}</Field>
                                <Field id="duration" label="Duration">{duration(full.duration_seconds)}</Field>
                                <Field id="size" label="Size">{size(full.size_bytes)}</Field>
                                <Field id="file" label="File">{full.file || '—'}</Field>
                            </>
                        )}
                        <Field id="binlogs" label="Last binlog copy">{utcTime(data.binlogs?.last_success)}</Field>
                        <Field id="next" label="Next full backup">
                            {next ? (
                                <>
                                    {utcTime(next, 'YYYY-MM-DD HH:mm')}
                                    <span className="block text-xs text-slate-500">
                                        {dayjs(next).format('YYYY-MM-DD HH:mm')} local
                                    </span>
                                </>
                            ) : (
                                '—'
                            )}
                        </Field>
                    </dl>
                </>
            )}
        </section>
    );
};

export default LatestBackupCard;

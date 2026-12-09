// Syslog severity and facility codes (RFC 5424, section 6.2.1).

export const SEVERITY_LABELS = {
    0: 'Emergency',
    1: 'Alert',
    2: 'Critical',
    3: 'Error',
    4: 'Warning',
    5: 'Notice',
    6: 'Info',
    7: 'Debug',
};

export const SEVERITY_COLORS = {
    0: 'bg-red-600 text-white',
    1: 'bg-red-500 text-white',
    2: 'bg-orange-500 text-white',
    3: 'bg-red-400 text-white',
    4: 'bg-yellow-500 text-white',
    5: 'bg-blue-500 text-white',
    6: 'bg-slate-500 text-white',
    7: 'bg-slate-300 text-slate-700',
};

export const FACILITY_LABELS = {
    0: 'kern',
    1: 'user',
    2: 'mail',
    3: 'daemon',
    4: 'auth',
    5: 'syslog',
    6: 'lpr',
    7: 'news',
    8: 'uucp',
    9: 'cron',
    10: 'authpriv',
    11: 'ftp',
    12: 'ntp',
    13: 'security',
    14: 'console',
    15: 'solaris-cron',
    16: 'local0',
    17: 'local1',
    18: 'local2',
    19: 'local3',
    20: 'local4',
    21: 'local5',
    22: 'local6',
    23: 'local7',
};

// "5 - Notice"; the bare code when it is unknown; "-" when missing.
export const codeLabel = (code, labels) => {
    if (code === null || code === undefined) return '-';
    return labels[code] ? `${code} - ${labels[code]}` : String(code);
};

export const getHashStatus = (event) => {
    if (event.hash && event.previous_hash) {
        return { status: 'verified', label: 'Verified', color: 'text-emerald-600', bg: 'bg-emerald-100' };
    }
    return { status: 'pending', label: 'Pending', color: 'text-amber-500', bg: 'bg-amber-100' };
};

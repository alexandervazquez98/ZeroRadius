const SERVICE_STYLE = {
    running: 'text-emerald-600',
    stopped: 'text-amber-600',
    unknown: 'text-amber-600',
    missing: 'text-rose-600',
};

const SERVICE_HINT = {
    stopped: 'The Oxidized container is stopped.',
    unknown: 'The Oxidized state could not be determined.',
    missing: 'Oxidized is not installed: start the stack with the netdevops profile.',
};

function Card({ label, children }) {
    return (
        <div className="bg-white border border-slate-200 rounded-xl p-4">
            <p className="text-xs uppercase tracking-wide text-slate-500">{label}</p>
            {children}
        </div>
    );
}

function SummaryCards({ data }) {
    const service = data.service;
    return (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <Card label="NAS backed up">
                <p data-testid="total-count" className="text-2xl font-bold text-slate-800">{data.total}</p>
            </Card>
            <Card label={`Older than ${data.stale_after_hours} h`}>
                <p data-testid="stale-count" className={`text-2xl font-bold ${data.stale_count > 0 ? 'text-amber-600' : 'text-emerald-600'}`}>
                    {data.stale_count}
                </p>
            </Card>
            <Card label="Oxidized service">
                <p data-testid="service-state" className={`text-2xl font-bold ${SERVICE_STYLE[service] || 'text-amber-600'}`}>{service}</p>
                {SERVICE_HINT[service] && <p className="text-xs text-slate-500 mt-1">{SERVICE_HINT[service]}</p>}
            </Card>
        </div>
    );
}

export default SummaryCards;

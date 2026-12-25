const AUTHOR = {
    automatic: ['Automatic', 'bg-blue-100 text-blue-700'],
    user: [null, 'bg-emerald-100 text-emerald-700'],
    local: ['Local account', 'bg-amber-200 text-amber-800'],
    unknown: ['Unknown', 'bg-slate-100 text-slate-600'],
    ai: [null, 'bg-violet-100 text-violet-700'],
};

/** Who made a configuration change (#359); `authors` is null for changes stored before it was recorded. */
export default function Authors({ authors }) {
    return (
        <span data-testid="authors" className="flex flex-wrap gap-1">
            {authors
                ? authors.map((a) => (
                    <span key={`${a.type}:${a.name}`} className={`rounded-full px-2 py-0.5 text-xs whitespace-nowrap ${AUTHOR[a.type][1]}`}>
                        {AUTHOR[a.type][0] ?? (a.type === 'ai' ? `AI assistant: ${a.name}` : a.name)}
                    </span>
                ))
                : <span title="Stored before authors were recorded" className="text-slate-400">—</span>}
        </span>
    );
}

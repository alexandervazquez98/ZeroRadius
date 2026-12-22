import { memo, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Copy } from 'lucide-react';

const btnCls = 'flex items-center gap-1 px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 text-xs disabled:opacity-50';

// Memoized: a search only renders again the lines whose match state changes.
const Line = memo(function Line({ index, text, state }) {
    const color = state === 'active' ? 'bg-amber-300' : state === 'match' ? 'bg-amber-100' : '';
    return (
        <div data-testid="config-line" data-line={index} className={`flex ${color}`}>
            <span className="w-14 shrink-0 px-2 text-right text-slate-400 select-none">{index + 1}</span>
            <span className="px-2 whitespace-pre">{text}</span>
        </div>
    );
});

/** One stored configuration, read-only (#318). */
function ConfigView({ content }) {
    const [query, setQuery] = useState('');
    const [active, setActive] = useState(0);
    const [copied, setCopied] = useState(null);
    const box = useRef(null);
    const needle = useDeferredValue(query.trim().toLowerCase());

    const lines = useMemo(() => content.replace(/\r?\n$/, '').split(/\r?\n/), [content]);
    const matches = useMemo(
        () => (needle ? lines.flatMap((l, i) => (l.toLowerCase().includes(needle) ? [i] : [])) : []),
        [lines, needle],
    );
    const matchSet = useMemo(() => new Set(matches), [matches]);
    const current = matches[active];

    useEffect(() => {
        if (current === undefined) return;
        box.current?.querySelector(`[data-line="${current}"]`)?.scrollIntoView?.({ block: 'center' });
    }, [current]);

    const move = (step) => setActive((active + step + matches.length) % matches.length);

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(content);
            setCopied('Copied');
        } catch {
            setCopied('Could not copy');
        }
        setTimeout(() => setCopied(null), 2000);
    };

    return (
        <div className="bg-white border border-slate-200 rounded-xl">
            <div className="flex flex-wrap items-center gap-2 px-4 py-2 border-b border-slate-200">
                <input type="search" aria-label="Find in configuration" placeholder="Find in configuration" value={query}
                    onChange={(e) => { setQuery(e.target.value); setActive(0); }}
                    onKeyDown={(e) => { if (e.key === 'Enter' && matches.length) move(e.shiftKey ? -1 : 1); }}
                    className="border border-slate-300 rounded-lg px-3 py-1 text-sm" />
                <button type="button" aria-label="Previous match" disabled={!matches.length} onClick={() => move(-1)} className={btnCls}><ChevronUp size={14} /></button>
                <button type="button" aria-label="Next match" disabled={!matches.length} onClick={() => move(1)} className={btnCls}><ChevronDown size={14} /></button>
                {needle && (
                    <span className="text-xs text-slate-500">{matches.length ? `${active + 1} of ${matches.length}` : 'No matches'}</span>
                )}
                <span className="ml-auto text-xs text-slate-500">{copied || `${lines.length} lines`}</span>
                <button type="button" onClick={copy} className={btnCls}><Copy size={12} /> Copy</button>
            </div>
            <div ref={box} className="max-h-[70vh] overflow-auto font-mono text-xs py-2">
                {lines.map((l, i) => (
                    <Line key={i} index={i} text={l} state={i === current ? 'active' : matchSet.has(i) ? 'match' : null} />
                ))}
            </div>
        </div>
    );
}

export default ConfigView;

import { useEffect, useState } from 'react';

const DEBOUNCE_MS = 300;

/**
 * Search box whose text is asked to the server once typing stops.
 * `search` is what the box shows, `query` the trimmed text to ask for.
 * `setPage` goes back to the first page with every new query.
 */
export default function useDebouncedSearch(setPage) {
    const [search, setSearch] = useState('');
    const [query, setQuery] = useState('');
    useEffect(() => {
        const text = search.trim();
        if (text === query) return undefined;
        const timer = setTimeout(() => { setQuery(text); setPage(0); }, DEBOUNCE_MS);
        return () => clearTimeout(timer);
    }, [search, query, setPage]);
    return { search, setSearch, query };
}

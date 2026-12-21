import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { useAuth } from './AuthContext';
import ModulesService from '../services/modules';

/**
 * Optional modules (#264). Loads the module list once the user is signed in
 * so the panel can hide the menu entries and pages of disabled modules.
 * Without a provider, or before the list loads, every module is disabled.
 */
const DEFAULT = {
    modules: [],
    loaded: false,
    isEnabled: () => false,
    refresh: async () => {},
    replace: () => {},
};

const ModulesContext = createContext(DEFAULT);

export const ModulesProvider = ({ children }) => {
    const { user } = useAuth();
    // Reload when a different user signs in, not on every new user object.
    const username = user?.username || null;
    const [modules, setModules] = useState([]);
    const [loaded, setLoaded] = useState(false);

    const refresh = useCallback(async () => {
        try {
            setModules(await ModulesService.list());
        } catch {
            setModules([]);
        } finally {
            setLoaded(true);
        }
    }, []);

    useEffect(() => {
        if (username) {
            refresh();
        } else {
            setModules([]);
            setLoaded(false);
        }
    }, [username, refresh]);

    const isEnabled = useCallback(
        (key) => modules.some((m) => m.key === key && m.enabled),
        [modules],
    );

    /** Replace one module after a toggle, without another round trip. */
    const replace = useCallback((updated) => {
        setModules((prev) => prev.map((m) => (m.key === updated.key ? { ...m, ...updated } : m)));
    }, []);

    return (
        <ModulesContext.Provider value={{ modules, loaded, isEnabled, refresh, replace }}>
            {children}
        </ModulesContext.Provider>
    );
};

export const useModules = () => useContext(ModulesContext);

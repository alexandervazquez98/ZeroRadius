import { Navigate } from 'react-router-dom';
import { useModules } from '../context/ModulesContext';

/**
 * ModuleGuard (#264): renders children only while the optional module is
 * enabled. A disabled module's page is not reachable: it redirects to the
 * dashboard (or renders `fallback`). Nothing renders while the list loads.
 *
 * Usage:
 *   <ModuleGuard module="config_backup"><Backups /></ModuleGuard>
 */
function ModuleGuard({ module, fallback = <Navigate to="/" replace />, children }) {
    const { loaded, isEnabled } = useModules();
    if (!loaded) return null;
    if (!isEnabled(module)) return fallback;
    return children;
}

export default ModuleGuard;

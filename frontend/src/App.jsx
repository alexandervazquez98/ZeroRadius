import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { ToastProvider } from './context/ToastContext';
import { ModulesProvider } from './context/ModulesContext';
import ProtectedRoute from './components/ProtectedRoute';
import RoleGuard from './components/RoleGuard';
import ErrorBoundary from './components/ErrorBoundary';
import Layout from './components/Layout';
import Login from './pages/Login';
import ChangePassword from './pages/ChangePassword';
import SetupPassword from './pages/SetupPassword';
import Dashboard from './pages/Dashboard';
import Users from './pages/Users';
import NAS from './pages/NAS';
import Sessions from './pages/Sessions';
import Nodes from './pages/Nodes';
import Groups from './pages/Groups';
import Audit from './pages/Audit';
import Dictionaries from './pages/Dictionaries';
import AdminUsers from './pages/AdminUsers';
import AccessPolicies from './pages/AccessPolicies';
import NetworkSegments from './pages/NetworkSegments';
import DeviceRegistry from './pages/DeviceRegistry';
import CircuitPage from './pages/CircuitPage';
import SyslogDashboard from './pages/SyslogDashboard';
import Modules from './pages/Modules';
import DeviceAccess from './pages/DeviceAccess';
import ConfigBackup from './pages/ConfigBackup';
import Automation from './pages/Automation';
import CredentialRotation from './pages/CredentialRotation';
import ConfigHistory from './pages/ConfigHistory';
import ChangeControl from './pages/ChangeControl';
import Compliance from './pages/Compliance';
import DeviceRestarts from './pages/DeviceRestarts';
import ModuleGuard from './components/ModuleGuard';

/** Simple page shown when a user lacks permissions to access a route */
function Unauthorized() {
    return (
        <div className="flex flex-col items-center justify-center min-h-[60vh] gap-6 text-center px-4">
            <div className="w-20 h-20 rounded-full bg-rose-100 flex items-center justify-center">
                <svg xmlns="http://www.w3.org/2000/svg" className="w-10 h-10 text-rose-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M18.364 5.636a9 9 0 11-12.728 0M12 9v4m0 4h.01" />
                </svg>
            </div>
            <div>
                <h2 className="text-2xl font-black text-slate-800">Access Denied</h2>
                <p className="text-slate-500 mt-2 max-w-sm">You don't have permission to access this page. Contact your administrator if you believe this is an error.</p>
            </div>
        </div>
    );
}

function App() {
    return (
        <ToastProvider>
        <AuthProvider>
        <ModulesProvider>
            <BrowserRouter>
                <Routes>
                    <Route path="/login" element={<ErrorBoundary><Login /></ErrorBoundary>} />
                    <Route path="/change-password" element={<ErrorBoundary><ChangePassword /></ErrorBoundary>} />
                    <Route path="/setup-password/:token" element={<ErrorBoundary><SetupPassword /></ErrorBoundary>} />

                    <Route path="/" element={
                        <ProtectedRoute>
                            <Layout />
                        </ProtectedRoute>
                    }>
                        <Route index element={<ErrorBoundary><Dashboard /></ErrorBoundary>} />
                        <Route path="users" element={<ErrorBoundary><Users /></ErrorBoundary>} />
                        <Route path="nas" element={<ErrorBoundary><NAS /></ErrorBoundary>} />
                        <Route path="sessions" element={<ErrorBoundary><Sessions /></ErrorBoundary>} />
                        <Route path="groups" element={<ErrorBoundary><Groups /></ErrorBoundary>} />
                        <Route path="audit" element={<ErrorBoundary><Audit /></ErrorBoundary>} />
                        <Route path="dictionaries" element={<ErrorBoundary><Dictionaries /></ErrorBoundary>} />
                        <Route path="syslog" element={<ErrorBoundary><SyslogDashboard /></ErrorBoundary>} />
                        <Route path="device-restarts" element={<ErrorBoundary><DeviceRestarts /></ErrorBoundary>} />

                        {/* Superadmin-only: System Users */}
                        <Route
                            path="admin-users"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin']} fallback={<Unauthorized />}>
                                        <AdminUsers />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Superadmin-only: optional modules (#264) */}
                        <Route
                            path="modules"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin']} fallback={<Unauthorized />}>
                                        <Modules />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Access Policies: superadmin, admin, auditor */}
                        <Route
                            path="access-policies"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <AccessPolicies />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Nodes (#158) */}
                        <Route
                            path="nodes"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin']} fallback={<Unauthorized />}>
                                        <Nodes />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Network Segments */}
                        <Route
                            path="network-segments"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin']} fallback={<Unauthorized />}>
                                        <NetworkSegments />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Device Registry */}
                        <Route
                            path="device-registry"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin']} fallback={<Unauthorized />}>
                                        <DeviceRegistry />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Device Access (#265) */}
                        <Route
                            path="device-access"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="device_access">
                                            <DeviceAccess />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Config Backup (#266) and per-NAS history (#269) */}
                        <Route
                            path="config-backup"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="config_backup">
                                            <ConfigBackup />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />
                        <Route
                            path="config-backup/nas/:nasId"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="config_backup">
                                            <ConfigHistory />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Change control (#272) */}
                        <Route
                            path="changes"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="change_control">
                                            <ChangeControl />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Compliance (#273) */}
                        <Route
                            path="compliance"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="compliance">
                                            <Compliance />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Automation engine (#274), owned by the credential_rotation module */}
                        <Route
                            path="automation"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="credential_rotation">
                                            <Automation />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Local account rotation (#270), owned by the credential_rotation module */}
                        <Route
                            path="credential-rotation"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'helpdesk', 'auditor']} fallback={<Unauthorized />}>
                                        <ModuleGuard module="credential_rotation">
                                            <CredentialRotation />
                                        </ModuleGuard>
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        {/* Circuit Identifier Records */}
                        <Route
                            path="circuits"
                            element={
                                <ErrorBoundary>
                                    <RoleGuard allowedRoles={['superadmin', 'admin', 'auditor']} fallback={<Unauthorized />}>
                                        <CircuitPage />
                                    </RoleGuard>
                                </ErrorBoundary>
                            }
                        />

                        <Route path="unauthorized" element={<Unauthorized />} />
                    </Route>

                    {/* Fallback */}
                    <Route path="*" element={<Navigate to="/" replace />} />
                </Routes>
            </BrowserRouter>
        </ModulesProvider>
        </AuthProvider>
        </ToastProvider>
    );
}

export default App;

import { useState } from 'react';
import { KeyRound } from 'lucide-react';
import CredentialProfilesTab from '../components/device-access/CredentialProfilesTab';
import NasManagementTab from '../components/device-access/NasManagementTab';
import SshHostKeysTab from '../components/device-access/SshHostKeysTab';

/**
 * Device access (#265): credential profiles (write-only secrets) and per-NAS
 * management data. Mounted behind ModuleGuard module="device_access".
 */
function DeviceAccess() {
    const [tab, setTab] = useState('profiles');
    const [error, setError] = useState(null);

    const switchTab = (t) => { setError(null); setTab(t); };
    const tabCls = (t) => `px-4 py-2 text-sm font-medium border-b-2 ${tab === t
        ? 'border-blue-600 text-blue-600' : 'border-transparent text-slate-500 hover:text-slate-700'}`;

    return (
        <div className="p-6 space-y-6">
            <div className="flex items-center gap-3">
                <KeyRound className="text-blue-600" />
                <div>
                    <h1 className="text-2xl font-bold text-slate-800">Device Access</h1>
                    <p className="text-slate-500 text-sm">
                        Management data and credential profiles for network devices. Secrets are write-only.
                    </p>
                </div>
            </div>

            {error && <div role="alert" className="rounded-lg bg-rose-50 text-rose-700 px-4 py-3 text-sm">{error}</div>}

            <div className="flex gap-2 border-b border-slate-200">
                <button type="button" className={tabCls('profiles')} onClick={() => switchTab('profiles')}>Credential profiles</button>
                <button type="button" className={tabCls('nas')} onClick={() => switchTab('nas')}>NAS management</button>
                <button type="button" className={tabCls('keys')} onClick={() => switchTab('keys')}>SSH host keys</button>
            </div>

            {tab === 'profiles' && <CredentialProfilesTab onError={setError} />}
            {tab === 'nas' && <NasManagementTab onError={setError} />}
            {tab === 'keys' && <SshHostKeysTab onError={setError} />}
        </div>
    );
}

export default DeviceAccess;

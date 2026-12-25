import AccountMarkControl from './AccountMarkControl';
import { SERVICE_ACCOUNT_GROUP, SERVICE_ACCOUNT_PRIORITY } from '../constants/serviceAccounts';

/** Whether credential profiles may use this RADIUS user (#303). */
function ServiceAccountControl({ username, attribute }) {
    return (
        <AccountMarkControl
            username={username}
            group={SERVICE_ACCOUNT_GROUP}
            priority={SERVICE_ACCOUNT_PRIORITY}
            // Only a Cleartext-Password can be used.
            canAdd={attribute.toLowerCase() === 'cleartext-password'}
            checking="Checking service account…"
            memberText="Service account: credential profiles in Device Access can use this user."
            otherText="Not a service account: credential profiles in Device Access cannot use this user."
            addLabel="Allow as service account"
            removeLabel="Remove from service accounts"
            confirmRemove={{
                title: 'Remove from service accounts',
                confirmLabel: 'Remove',
                body: <p>Remove <strong>{username}</strong> from the service accounts? Credential profiles in Device Access can no longer use it.</p>,
            }}
        />
    );
}

export default ServiceAccountControl;

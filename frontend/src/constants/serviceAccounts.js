// RADIUS users in this group can be used by credential profiles (#303).
// Must match SERVICE_ACCOUNT_GROUP in backend/app/services/device_access.py.
export const SERVICE_ACCOUNT_GROUP = 'zr-service-accounts';

// Groups are read in priority order: this one goes last, so it never hides
// the reply attributes of the user's other groups.
export const SERVICE_ACCOUNT_PRIORITY = 1000;

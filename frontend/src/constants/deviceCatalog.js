// Vendors and Oxidized models offered on the Device Access forms, the usual model first.
// Same table as docs/netdevops/config-backup.md, section 3. Any other can still be typed.
export const DEVICE_CATALOG = [
    { vendor: 'cisco', name: 'Cisco', models: [
        { model: 'ios', name: 'IOS / IOS-XE' }, { model: 'nxos', name: 'NX-OS' },
        { model: 'iosxr', name: 'IOS-XR' }, { model: 'asa', name: 'ASA' }] },
    { vendor: 'aruba', name: 'Aruba', models: [
        { model: 'aoscx', name: 'ArubaOS-CX' }, { model: 'aosw', name: 'ArubaOS controllers' },
        { model: 'arubainstant', name: 'Aruba Instant' }, { model: 'procurve', name: 'ProCurve' }] },
    { vendor: 'mikrotik', name: 'MikroTik', models: [{ model: 'routeros', name: 'RouterOS' }] },
    { vendor: 'moxa', name: 'Moxa', models: [{ model: 'moxa', name: 'managed switches' }] },
    { vendor: 'cambium', name: 'Cambium', models: [{ model: 'cambiumepmp', name: 'ePMP' }] },
];

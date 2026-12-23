const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** "2 usuarios (3 políticas de acceso)" for a GET /groups/usage answer (#330). */
export const macroUsageText = ({ users, policies }) =>
    `${count(users.length, 'usuario', 'usuarios')} (${count(policies, 'política de acceso', 'políticas de acceso')})`;

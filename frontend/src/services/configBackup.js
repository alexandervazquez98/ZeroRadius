import api from '../api';

const ConfigBackupService = {
  status: async (params = {}) => (await api.get('/config-backup/status', { params })).data,
  listCategories: async () => (await api.get('/nas-categories')).data,
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default ConfigBackupService;

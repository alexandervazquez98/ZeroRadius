import api from '../api';

const ConfigBackupService = {
  status: async (params = {}) => (await api.get('/config-backup/status', { params })).data,
  listCategories: async () => (await api.get('/nas-categories')).data,
  getVersions: async (nasId, limit = 50) =>
    (await api.get(`/config-backup/nas/${nasId}/versions`, { params: { limit } })).data,
  getDiff: async (nasId, from, to) =>
    (await api.get(`/config-backup/nas/${nasId}/diff`, { params: { from, to } })).data,
  // Returns { blob, filename }; filename comes from Content-Disposition when present.
  downloadVersion: async (nasId, oid) => {
    const res = await api.get(`/config-backup/nas/${nasId}/versions/${oid}/download`, { responseType: 'blob' });
    const match = /filename="?([^";]+)"?/.exec(res.headers?.['content-disposition'] || '');
    return { blob: res.data, filename: match ? match[1] : null };
  },
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default ConfigBackupService;

import api from '../api';

// { blob, filename }; filename comes from Content-Disposition when present.
const fileOf = (res) => {
  const match = /filename="?([^";]+)"?/.exec(res.headers?.['content-disposition'] || '');
  return { blob: res.data, filename: match ? match[1] : null };
};

const ConfigBackupService = {
  status: async (params = {}) => (await api.get('/config-backup/status', { params })).data,
  listCategories: async () => (await api.get('/nas-categories')).data,
  // Stops showing `commit` as new, for everyone.
  acknowledge: async (nasId, commit) => { await api.post(`/config-backup/nas/${nasId}/ack`, { commit }); },
  // Only queues it: the result shows in the status (backup_requested_at is null again).
  backUpNow: async (nasId) => (await api.post(`/config-backup/nas/${nasId}/backup`)).data,
  getVersions: async (nasId, limit = 50) =>
    (await api.get(`/config-backup/nas/${nasId}/versions`, { params: { limit } })).data,
  getVersion: async (nasId, oid) =>
    (await api.get(`/config-backup/nas/${nasId}/versions/${oid}`)).data,
  // full: also the unchanged lines.
  getDiff: async (nasId, from, to, full = false) =>
    (await api.get(`/config-backup/nas/${nasId}/diff`, { params: full ? { from, to, full } : { from, to } })).data,
  downloadVersion: async (nasId, oid) =>
    fileOf(await api.get(`/config-backup/nas/${nasId}/versions/${oid}/download`, { responseType: 'blob' })),
  // Encrypted originals, with their secrets (admins only).
  getOriginals: async (nasId) => (await api.get(`/config-backup/nas/${nasId}/originals`)).data,
  downloadOriginal: async (nasId, id, reason) => {
    try {
      return fileOf(await api.post(`/config-backup/nas/${nasId}/originals/${id}/download`, { reason }, { responseType: 'blob' }));
    } catch (err) {
      // With responseType blob the error body is a blob too.
      if (err.response?.data instanceof Blob) {
        err.response.data = await new Response(err.response.data).json().catch(() => null);
      }
      throw err;
    }
  },
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default ConfigBackupService;

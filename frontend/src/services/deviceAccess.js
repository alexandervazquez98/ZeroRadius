import api from '../api';

const BASE = '/device-access';

const DeviceAccessService = {
  listProfiles: async () => (await api.get(`${BASE}/credential-profiles`)).data,
  createProfile: async (data) => (await api.post(`${BASE}/credential-profiles`, data)).data,
  updateProfile: async (id, data) => (await api.put(`${BASE}/credential-profiles/${id}`, data)).data,
  deleteProfile: async (id) => { await api.delete(`${BASE}/credential-profiles/${id}`); },

  // RADIUS users a profile may use: [{ username, problem }], problem = why it cannot be used.
  listServiceAccounts: async () => (await api.get(`${BASE}/service-accounts`)).data,

  listNas: async (params = {}) => (await api.get(`${BASE}/nas`, { params })).data,
  updateNas: async (nasId, data) => (await api.put(`${BASE}/nas/${nasId}`, data)).data,
  removeNas: async (nasId) => { await api.delete(`${BASE}/nas/${nasId}`); },
  // Every NAS of the filters: the endpoint returns at most 200 per page.
  listAllNas: async (params = {}) => {
    const items = [];
    for (;;) {
      const { data } = await api.get(`${BASE}/nas`, { params: { ...params, skip: items.length, limit: 200 } });
      items.push(...data.items);
      if (data.items.length === 0 || items.length >= data.total) return items;
    }
  },
  // data has category_id or nas_ids.
  bulkAssign: async (data) => (await api.post(`${BASE}/nas/bulk`, data)).data,

  bulkCsv: async (file, { dryRun = false } = {}) => {
    const form = new FormData();
    form.append('file', file);
    // axios sets the multipart Content-Type (with boundary) for FormData.
    return (await api.post(`${BASE}/nas/bulk/csv`, form, { params: { dry_run: dryRun } })).data;
  },
  downloadBulkTemplate: async () =>
    (await api.get(`${BASE}/nas/bulk/template`, { responseType: 'blob' })).data,

  // SSH host keys that changed (#389): items are [{ nas_id, fingerprint }].
  listPendingHostKeys: async () => (await api.get(`${BASE}/host-keys/pending`)).data,
  acceptHostKeys: async (items) => (await api.post(`${BASE}/host-keys/accept`, { items })).data,

  listCategories: async () => (await api.get('/nas-categories')).data,
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default DeviceAccessService;

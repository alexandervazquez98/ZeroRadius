import api from '../api';

const AutomationService = {
  listRuns: async (params = {}) => (await api.get('/automation/runs', { params })).data,
  getRun: async (id) => (await api.get(`/automation/runs/${id}`)).data,
  createRun: async (data) => (await api.post('/automation/runs', data)).data,
  // Management data of every NAS: the ones with a platform and credentials can be targeted.
  // The endpoint returns at most 200 per page: read them all.
  listAllNas: async () => {
    const limit = 200;
    const items = [];
    for (;;) {
      const { data } = await api.get('/device-access/nas', { params: { skip: items.length, limit } });
      items.push(...data.items);
      if (data.items.length === 0 || items.length >= data.total) return items;
    }
  },
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default AutomationService;

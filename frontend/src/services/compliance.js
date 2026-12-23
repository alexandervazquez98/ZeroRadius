import api from '../api';

const ComplianceService = {
  listDevices: async (params = {}) => (await api.get('/compliance/devices', { params })).data,
  report: async (weeks = 12) => (await api.get('/compliance/report', { params: { weeks } })).data,
  listRules: async () => (await api.get('/compliance/rules')).data,
  createRule: async (rule) => (await api.post('/compliance/rules', rule)).data,
  updateRule: async (id, rule) => (await api.put(`/compliance/rules/${id}`, rule)).data,
  deleteRule: async (id) => { await api.delete(`/compliance/rules/${id}`); },
  listCategories: async () => (await api.get('/nas-categories')).data,
};

export default ComplianceService;

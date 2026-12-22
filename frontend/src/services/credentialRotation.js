import api from '../api';

const CredentialRotationService = {
  listAccounts: async (params = {}) => (await api.get('/credential-rotation/accounts', { params })).data,
  listRadiusSecrets: async (params = {}) => (await api.get('/credential-rotation/radius-secrets', { params })).data,
  listCategories: async () => (await api.get('/nas-categories')).data,
  listJobs: async (params = {}) => (await api.get('/credential-rotation/jobs', { params })).data,
  getJob: async (id) => (await api.get(`/credential-rotation/jobs/${id}`)).data,
  createDryRun: async (data) => (await api.post('/credential-rotation/jobs', data)).data,
  confirm: async (id) => (await api.post(`/credential-rotation/jobs/${id}/confirm`)).data,
  reveal: async (nasId) => (await api.post(`/credential-rotation/nas/${nasId}/reveal`)).data,
  revealRadiusSecrets: async (nasId) => (await api.post(`/credential-rotation/radius-secrets/${nasId}/reveal`)).data,
  resolveRadiusSecret: async (nasId, outcome) => (await api.post(`/credential-rotation/radius-secrets/${nasId}/resolve`, { outcome })).data,
};

export const errorDetail = (err, fallback) => {
  const d = err?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => e.msg).join('; ');
  return fallback;
};

export default CredentialRotationService;

import api from '../api';

const ChangesService = {
  list: async (params = {}) => (await api.get('/changes', { params })).data,
  create: async (record) => (await api.post('/changes', record)).data,
  cancel: async (id) => (await api.post(`/changes/${id}/cancel`)).data,
  checkpoint: async (id, phase, nasIds) =>
    (await api.post(`/changes/${id}/checkpoints`, { phase, nas_ids: nasIds })).data,
  listCommits: async (params = {}) => (await api.get('/changes/commits', { params })).data,
  link: async (commitId, changeId) =>
    (await api.post(`/changes/commits/${commitId}/link`, { change_id: changeId })).data,
  report: async (weeks = 12) => (await api.get('/changes/report', { params: { weeks } })).data,
  listNas: async () => (await api.get('/nas')).data,
};

export default ChangesService;

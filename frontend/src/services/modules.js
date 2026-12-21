import api from '../api';

/** Optional modules (#264): /api/modules. */
const ModulesService = {
  list: async () => {
    const r = await api.get('/modules');
    return r.data;
  },

  setEnabled: async (key, enabled) => {
    const r = await api.put(`/modules/${key}`, { enabled });
    return r.data;
  },
};

export default ModulesService;

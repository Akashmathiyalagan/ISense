import { apiClient } from './api';
import { FRONTEND_CACHE_TTLS, ttlCache } from '../utils/cache';
import {
  Application,
  ApplicationRequirement,
  ApplicationRevision,
  ApplicationResearchRecord,
  BISStandard,
  ApplicationActivity
} from '../types/application';

const CACHE_TTL_APPS_MS = FRONTEND_CACHE_TTLS.appsMs;
const CACHE_TTL_STANDARDS_MS = FRONTEND_CACHE_TTLS.standardsMs;

export const applicationApi = {
  getApplications: async (forceRefresh = false): Promise<Application[]> => {
    if (!forceRefresh) {
      const cached = ttlCache.get<Application[]>('apps:list');
      if (cached) return cached;
    }
    try {
      const response = await apiClient.get<Application[]>('/api/applications');
      ttlCache.set('apps:list', response.data, CACHE_TTL_APPS_MS);
      return response.data;
    } catch (err) {
      ttlCache.invalidate('apps:list');
      throw err;
    }
  },

  getApplicationById: async (id: string): Promise<Application | null> => {
    const cacheKey = `apps:detail:${id}`;
    const cached = ttlCache.get<Application>(cacheKey);
    if (cached) return cached;
    try {
      const response = await apiClient.get<Application>(
        `/api/applications/${id}`
      );
      ttlCache.set(cacheKey, response.data, CACHE_TTL_APPS_MS);
      return response.data;
    } catch (err: any) {
      ttlCache.invalidate(cacheKey);
      if (
        err.response?.status === 403 ||
        err.response?.status === 404
      ) {
        return null;
      }

      throw err;
    }
  },

  createApplication: async (payload: {
    productName: string;
    productCategory: string;
    manufacturer: string;
    countryOfOrigin: string;
    description: string;
    standardCode?: string;
    standardTitle?: string;
    applicantName?: string;
    applicantEmail?: string;
  }): Promise<Application> => {
    const response = await apiClient.post<Application>(
      '/api/applications',
      payload
    );
    ttlCache.invalidate('apps:');
    return response.data;
  },

  getRequirements: async (
    applicationId: string
  ): Promise<ApplicationRequirement[]> => {
    const response = await apiClient.get<ApplicationRequirement[]>(
      `/api/applications/${applicationId}/requirements`
    );

    return response.data;
  },

  getActivities: async (
    applicationId?: string
  ): Promise<ApplicationActivity[]> => {
    const url = applicationId
      ? `/api/applications/${applicationId}/activity`
      : '/api/activity';

    const response = await apiClient.get<ApplicationActivity[]>(url);

    return response.data;
  },

  searchBISStandards: async (
    query: string,
    forceRefresh = false
  ): Promise<BISStandard[]> => {
    const normalized = query.trim().toLowerCase();
    const cacheKey = `standards:v1:${normalized}`;
    if (!forceRefresh) {
      const cached = ttlCache.get<BISStandard[]>(cacheKey);
      if (cached) return cached;
    }
    const response = await apiClient.get<BISStandard[]>(
      '/api/bis/search',
      {
        params: { query }
      }
    );
    ttlCache.set(cacheKey, response.data, CACHE_TTL_STANDARDS_MS);
    return response.data;
  },

  updateApplication: async (
    id: string,
    payload: {
      version: number;
      productName?: string;
      productCategory?: string;
      manufacturer?: string;
      countryOfOrigin?: string;
      description?: string;
      standardCode?: string;
      standardTitle?: string;
      changeReason?: string;
    }
  ): Promise<Application> => {
    const response = await apiClient.patch<Application>(
      `/api/applications/${id}`,
      payload
    );
    ttlCache.invalidate('apps:');
    return response.data;
  },

  getRevisions: async (id: string): Promise<ApplicationRevision[]> => {
    const response = await apiClient.get<ApplicationRevision[]>(
      `/api/applications/${id}/revisions`
    );
    return response.data;
  },

  getResearchHistory: async (id: string): Promise<{
    aiResearchStatus: string;
    currentVersion: number;
    history: ApplicationResearchRecord[];
  }> => {
    const response = await apiClient.get(
      `/api/applications/${id}/research`
    );
    return response.data;
  },

  refreshResearch: async (id: string): Promise<{
    aiResearchStatus: string;
    latest: ApplicationResearchRecord;
    history: ApplicationResearchRecord[];
  }> => {
    const response = await apiClient.post(
      `/api/applications/${id}/research/refresh`
    );
    ttlCache.invalidate(`apps:detail:${id}`);
    return response.data;
  },

  regenerateRequirements: async (id: string): Promise<ApplicationRequirement[]> => {
    const response = await apiClient.post<ApplicationRequirement[]>(
      `/api/applications/${id}/requirements/regenerate`
    );
    ttlCache.invalidate(`apps:detail:${id}`);
    return response.data;
  },
};

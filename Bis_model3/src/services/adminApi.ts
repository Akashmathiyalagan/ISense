import { apiClient } from './api';
import { ttlCache } from '../utils/cache';

export interface CacheStats {
  status?: string;
  entries: number;
  maxEntries: number;
  hits: number;
  misses: number;
  evictions: number;
  hitRatePercent: number;
  approxBytes?: number;
  namespaces: Record<string, number>;
  ttlConfigSeconds?: Record<string, number>;
}

export interface AdminUserItem {
  id: string;
  fullName: string;
  email: string;
  userType: string;
  role?: string;
  accountStatus?: string;
  organisation?: string;
  emailVerified?: boolean;
  whatsappVerified?: boolean;
  createdAt?: string;
  lastActivityAt?: string;
  suspendedAt?: string;
  suspensionReason?: string;
}

export interface AuditLogItem {
  id: string;
  timestamp: string;
  actorId: string;
  actorEmail: string;
  actorRole: string;
  category?: string;
  action: string;
  targetType: string;
  targetId: string;
  outcome: string;
  result?: string;
  correlationId?: string;
  ipAddress?: string;
  userAgent?: string;
  eventHash?: string;
  details?: Record<string, unknown>;
}

export interface AuditLogPageResponse {
  logs: AuditLogItem[];
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  retentionDays?: number;
  summary?: {
    totalEvents: number;
    successCount: number;
    failureCount: number;
    deniedCount: number;
    activeActors24h: number;
    activeActors7d: number;
  };
}

export interface AdminOverview {
  summary: {
    totalUsers: number;
    activeUsers: number;
    suspendedUsers: number;
    totalApplications: number;
    applicationsByStatus: Record<string, number>;
    totalDocuments: number;
    pendingReviewDocuments: number;
    verifiedDocuments: number;
    rejectedDocuments: number;
  };
  recentUsers: AdminUserItem[];
  recentActivity: Array<{
    id: string;
    applicationId?: string;
    title: string;
    description?: string;
    timestamp?: string;
  }>;
  applications: Array<{
    id: string;
    productName: string;
    productCategory: string;
    standardCode?: string;
    version?: number;
    status: string;
    readinessScore: number;
    ownerName: string;
    ownerEmail: string;
    organisation?: string;
    updatedAt?: string;
  }>;
  documents: Array<{
    id: string;
    applicationId: string;
    requirementId?: string;
    name: string;
    fileName?: string;
    status: string;
    needsReReview?: boolean;
    uploadedAt?: string;
    verifiedBy?: string;
    verifiedAt?: string;
    reviewerNotes?: string;
    productName: string;
    standardCode?: string;
    ownerName: string;
    ownerEmail: string;
  }>;
  users: AdminUserItem[];
  systemHealth: {
    backend: string;
    storageJsonExists: boolean;
    uploadsDirExists: boolean;
    activeSessions: number;
    api4xxCount: number;
    api5xxCount: number;
  };
  cache: CacheStats;
}

export const adminApi = {
  getOverview: async (): Promise<AdminOverview> => {
    const response = await apiClient.get<AdminOverview>('/api/admin/overview');
    return response.data;
  },

  suspendUser: async (userId: string, reason?: string): Promise<void> => {
    await apiClient.post(`/api/admin/users/${userId}/suspend`, { reason });
  },

  reactivateUser: async (userId: string): Promise<void> => {
    await apiClient.post(`/api/admin/users/${userId}/reactivate`);
  },

  updateUserRole: async (userId: string, role: 'Manufacturer' | 'Reviewer'): Promise<void> => {
    await apiClient.post(`/api/admin/users/${userId}/role`, { role });
  },

  getAuditLogs: async (params?: {
    page?: number;
    pageSize?: number;
    role?: string;
    category?: string;
    result?: string;
    dateFrom?: string;
    dateTo?: string;
    search?: string;
  }): Promise<AuditLogPageResponse> => {
    const response = await apiClient.get<AuditLogPageResponse>(
      '/api/admin/audit-logs',
      {
        params: {
          page: params?.page || 1,
          page_size: params?.pageSize || 25,
          role: params?.role && params.role !== 'all' ? params.role : undefined,
          category: params?.category && params.category !== 'all' ? params.category : undefined,
          result: params?.result && params.result !== 'all' ? params.result : undefined,
          date_from: params?.dateFrom || undefined,
          date_to: params?.dateTo || undefined,
          search: params?.search || undefined,
        },
      }
    );
    return response.data;
  },

  exportAuditLogsCsv: async (params?: {
    role?: string;
    category?: string;
    result?: string;
    dateFrom?: string;
    dateTo?: string;
    search?: string;
  }): Promise<Blob> => {
    const response = await apiClient.get('/api/admin/audit-logs/export', {
      params: {
        role: params?.role && params.role !== 'all' ? params.role : undefined,
        category: params?.category && params.category !== 'all' ? params.category : undefined,
        result: params?.result && params.result !== 'all' ? params.result : undefined,
        date_from: params?.dateFrom || undefined,
        date_to: params?.dateTo || undefined,
        search: params?.search || undefined,
      },
      responseType: 'blob',
    });
    return response.data;
  },

  clearBackendCache: async (namespace?: string): Promise<{ cleared: number; cache: CacheStats }> => {
    const response = await apiClient.post<{ cleared: number; cache: CacheStats }>(
      '/api/admin/cache/clear',
      null,
      { params: namespace ? { namespace } : undefined }
    );
    return response.data;
  },

  clearFrontendCache: (): void => {
    ttlCache.clear();
  },

  reviewDocument: async (
    docId: string,
    status: 'Verified' | 'Rejected' | 'Resubmission Required',
    notes?: string
  ): Promise<any> => {
    const response = await apiClient.patch(`/api/documents/${docId}`, {
      status,
      notes: notes || undefined,
    });
    ttlCache.invalidate('apps:');
    return response.data;
  },

  getBusinessAudit: async (params: Record<string, string | number | undefined>) => {
    const response = await apiClient.get<{
      events: CentralAuditEvent[];
      total: number;
      page: number;
      pageSize: number;
      totalPages: number;
      retentionPolicy: { businessRetentionDays: number; securityRetentionDays: number };
    }>('/api/admin/audit/business', { params });
    return response.data;
  },

  getSecurityAudit: async (params: Record<string, string | number | undefined>) => {
    const response = await apiClient.get<{
      events: CentralAuditEvent[];
      total: number;
      page: number;
      pageSize: number;
      totalPages: number;
      retentionPolicy: { businessRetentionDays: number; securityRetentionDays: number };
    }>('/api/admin/audit/security', { params });
    return response.data;
  },

  verifyAuditIntegrity: async () => {
    const response = await apiClient.get<{
      valid: boolean;
      chains: Record<string, { valid: boolean; checked: number; brokenAtEventId: string | null }>;
    }>('/api/admin/audit/integrity');
    return response.data;
  },

  getSecurityAlerts: async () => {
    const response = await apiClient.get<{ alerts: SecurityAlertItem[] }>('/api/admin/audit/alerts');
    return response.data;
  },

  exportCentralAuditCsv: async (payload: Record<string, string | undefined>): Promise<Blob> => {
    const response = await apiClient.post('/api/admin/audit/export', payload, {
      responseType: 'blob',
    });
    return response.data;
  },

  // Stage 2.12 Centralised Admin Operations
  getDashboard: async () => {
    const response = await apiClient.get<{
      metrics: Record<string, number>;
      recentAdminActivities: CentralAuditEvent[];
      systemHealth: Record<string, any>;
    }>('/api/admin/dashboard');
    return response.data;
  },

  getUsers: async (params: Record<string, string | number | undefined>) => {
    const response = await apiClient.get<{
      users: any[];
      total: number;
      page: number;
      pageSize: number;
      totalPages: number;
    }>('/api/admin/users', { params });
    return response.data;
  },

  getUserDetail: async (userId: string) => {
    const response = await apiClient.get<any>(`/api/admin/users/${encodeURIComponent(userId)}`);
    return response.data;
  },

  revokeUserSessions: async (userId: string) => {
    const response = await apiClient.post<{ revokedSessions: number }>(
      `/api/admin/users/${encodeURIComponent(userId)}/revoke-sessions`
    );
    return response.data;
  },

  getReviewers: async (params?: { search?: string; status?: string }) => {
    const response = await apiClient.get<{ reviewers: any[]; assignments: any[] }>('/api/admin/reviewers', { params });
    return response.data;
  },

  createAssignment: async (reviewerId: string, applicationId: string, note?: string) => {
    const response = await apiClient.post('/api/admin/assignments', { reviewerId, applicationId, note });
    return response.data;
  },

  reassignAssignment: async (assignmentId: string, reviewerId: string, note?: string) => {
    const response = await apiClient.patch(`/api/admin/assignments/${encodeURIComponent(assignmentId)}`, { reviewerId, note });
    return response.data;
  },

  removeAssignment: async (assignmentId: string) => {
    const response = await apiClient.delete(`/api/admin/assignments/${encodeURIComponent(assignmentId)}`);
    return response.data;
  },

  getRoles: async () => {
    const response = await apiClient.get<{ roles: Array<{ role: string; label: string; permissions: string[]; userCount: number }> }>('/api/admin/roles');
    return response.data;
  },

  getPermissions: async () => {
    const response = await apiClient.get<{ permissions: Array<{ id: string; description: string }>; matrix: Record<string, string[]> }>('/api/admin/permissions');
    return response.data;
  },

  assignGranularRole: async (userId: string, role: string, reason: string, confirmed: boolean) => {
    const response = await apiClient.post(`/api/admin/roles/assign`, { role, reason, confirmed }, { params: { user_id: userId } });
    return response.data;
  },

  getRegulatorySources: async () => {
    const response = await apiClient.get<{ sources: any[]; total: number }>('/api/admin/regulatory/sources');
    return response.data;
  },

  createRegulatorySource: async (payload: Record<string, any>) => {
    const response = await apiClient.post('/api/admin/regulatory/sources', payload);
    return response.data;
  },

  updateRegulatorySource: async (sourceId: string, payload: Record<string, any>) => {
    const response = await apiClient.patch(`/api/admin/regulatory/sources/${encodeURIComponent(sourceId)}`, payload);
    return response.data;
  },

  getRegulatorySchemes: async () => {
    const response = await apiClient.get<{ schemes: any[] }>('/api/admin/regulatory/schemes');
    return response.data;
  },

  updateRegulatoryScheme: async (schemeId: string, payload: Record<string, any>) => {
    const response = await apiClient.patch(`/api/admin/regulatory/schemes/${encodeURIComponent(schemeId)}`, payload);
    return response.data;
  },

  getSecurityAlertsV2: async (params?: Record<string, string | number | undefined>) => {
    const response = await apiClient.get<{ alerts: SecurityAlertItem[] }>('/api/admin/security/alerts', { params });
    return response.data;
  },

  acknowledgeAlert: async (alertId: string, note?: string) => {
    const response = await apiClient.post(`/api/admin/security/alerts/${encodeURIComponent(alertId)}/acknowledge`, { note });
    return response.data;
  },

  assignAlert: async (alertId: string, assignedTo: string, note?: string) => {
    const response = await apiClient.post(`/api/admin/security/alerts/${encodeURIComponent(alertId)}/assign`, { assignedTo, note });
    return response.data;
  },

  resolveAlert: async (alertId: string, note: string) => {
    const response = await apiClient.post(`/api/admin/security/alerts/${encodeURIComponent(alertId)}/resolve`, { note });
    return response.data;
  },

  reopenAlert: async (alertId: string, note?: string) => {
    const response = await apiClient.post(`/api/admin/security/alerts/${encodeURIComponent(alertId)}/reopen`, { note });
    return response.data;
  },

  getSecurityNotifications: async () => {
    const response = await apiClient.get<{ notifications: any[] }>('/api/admin/security/notifications');
    return response.data;
  },

  getSystemHealth: async () => {
    const response = await apiClient.get<any>('/api/admin/system/health');
    return response.data;
  },

  getSystemStorage: async () => {
    const response = await apiClient.get<any>('/api/admin/system/storage');
    return response.data;
  },

  getSystemIntegrations: async () => {
    const response = await apiClient.get<{ integrations: Array<{ name: string; status: string }> }>('/api/admin/system/integrations');
    return response.data;
  },
};

export interface CentralAuditEvent {
  eventId: string;
  eventType: string;
  eventCategory: 'BUSINESS' | 'SECURITY';
  timestamp: string;
  actorId: string;
  actorRole: string;
  targetType: string;
  targetId: string;
  applicationId?: string | null;
  documentId?: string | null;
  action: string;
  outcome: 'SUCCESS' | 'FAILURE' | 'DENIED' | 'BLOCKED';
  severity: 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  source: string;
  correlationId: string;
  ipAddress: string;
  userAgent: string;
  changeSummary: string;
  beforeState: any;
  afterState: any;
  metadata: Record<string, any>;
  retentionCategory: string;
  prevHash: string;
  eventHash: string;
}

export interface SecurityAlertItem {
  id: string;
  alertType: string;
  title: string;
  severity: string;
  actorId: string;
  correlationId?: string;
  details: Record<string, any>;
  createdAt: string;
  acknowledged: boolean;
}

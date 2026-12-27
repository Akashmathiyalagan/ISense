import { apiClient } from './api';

export interface UserNotificationItem {
  id: string;
  recipientUserId: string;
  eventType: string;
  title: string;
  message: string;
  linkUrl: string;
  applicationId?: string | null;
  documentId?: string | null;
  priority?: 'critical' | 'important' | 'routine';
  desktopEligible?: boolean;
  isRead: boolean;
  readAt?: string | null;
  createdAt: string;
}

export interface NotificationCapabilities {
  inAppSupported: boolean;
  desktopForegroundSupported: boolean;
  emailConfigured: boolean;
  whatsappConfigured: boolean;
  whatsappTemplateConfigured: boolean;
  webPushConfigured: boolean;
  vapidPublicKey?: string | null;
}

export interface NotificationDeliveryItem {
  id: string;
  notificationId?: string | null;
  recipientUserId: string;
  eventId: string;
  eventType: string;
  priority: string;
  channel: string;
  status: string;
  attemptCount: number;
  maxAttempts: number;
  nextRetryAt?: string | null;
  lastAttemptAt?: string | null;
  providerRef?: string | null;
  providerResponseCategory?: string | null;
  failureCategory?: string | null;
  errorSummary?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export const notificationApi = {
  list: async (limit = 30): Promise<{ notifications: UserNotificationItem[]; unreadCount: number }> => {
    const res = await apiClient.get<{ notifications: UserNotificationItem[]; unreadCount: number }>('/api/notifications', {
      params: { limit },
    });
    return res.data;
  },

  markRead: async (notificationId: string): Promise<UserNotificationItem> => {
    const res = await apiClient.post<UserNotificationItem>(
      `/api/notifications/${encodeURIComponent(notificationId)}/read`,
    );
    return res.data;
  },

  markAllRead: async (): Promise<{ markedRead: number }> => {
    const res = await apiClient.post<{ markedRead: number }>('/api/notifications/read-all');
    return res.data;
  },

  getCapabilities: async (): Promise<NotificationCapabilities> => {
    const res = await apiClient.get<NotificationCapabilities>('/api/notifications/capabilities');
    return res.data;
  },

  registerPushSubscription: async (subscription: {
    endpoint: string;
    keys: { p256dh: string; auth: string };
    userAgent?: string;
  }): Promise<{ subscription: { id: string; active: boolean; lastSeenAt?: string } }> => {
    const res = await apiClient.post('/api/notifications/push-subscriptions', subscription);
    return res.data;
  },

  removePushSubscription: async (endpoint?: string): Promise<{ deactivated: number }> => {
    const res = await apiClient.delete<{ deactivated: number }>('/api/notifications/push-subscriptions', {
      params: endpoint ? { endpoint } : undefined,
    });
    return res.data;
  },

  listAdminDeliveries: async (params?: {
    channel?: string;
    status?: string;
    limit?: number;
  }): Promise<{ deliveries: NotificationDeliveryItem[]; capabilities: NotificationCapabilities }> => {
    const res = await apiClient.get('/api/admin/notifications/deliveries', { params });
    return res.data;
  },
};

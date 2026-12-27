import React, {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  ReactNode
} from 'react';

import { useAuth } from './AuthContext';

export interface RealtimeEvent {
  type: string;
  data?: any;
  timestamp?: string;
}

export interface ToastMessage {
  id: string;
  title: string;
  description: string;
  type: 'success' | 'info' | 'warning';
  timestamp: string;
}

interface RealtimeContextType {
  isConnected: boolean;
  lastEvent: RealtimeEvent | null;
  toasts: ToastMessage[];
  dismissToast: (id: string) => void;
  triggerManualRefresh: () => void;
  refreshTrigger: number;
}

const RealtimeContext = createContext<RealtimeContextType | undefined>(undefined);

export const RealtimeProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const { currentUser, isAuthenticated, isLoading } = useAuth();
  const shownDesktopNotifIds = useRef<Set<string>>(new Set());

  const [isConnected, setIsConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<RealtimeEvent | null>(null);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [refreshTrigger, setRefreshTrigger] = useState(0);

  const addToast = (
    title: string,
    description: string,
    type: 'success' | 'info' | 'warning' = 'info'
  ) => {
    const newToast: ToastMessage = {
      id: `toast-${Date.now()}-${Math.random()}`,
      title,
      description,
      type,
      timestamp: new Date().toLocaleTimeString()
    };

    setToasts(prev => [newToast, ...prev.slice(0, 4)]);

    setTimeout(() => {
      setToasts(prev => prev.filter(t => t.id !== newToast.id));
    }, 5000);
  };

  const dismissToast = (id: string) => {
    setToasts(prev => prev.filter(t => t.id !== id));
  };

  const triggerManualRefresh = () => {
    setRefreshTrigger(prev => prev + 1);
  };

  useEffect(() => {
    if (isLoading || !isAuthenticated) {
      setIsConnected(false);
      setLastEvent(null);
      return;
    }

    let ws: WebSocket | null = null;
    let reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
    let active = true;

    const connect = () => {
      if (!active) return;

      const token = localStorage.getItem('isense_auth_token');

      if (!token) {
        setIsConnected(false);
        return;
      }

      try {
        const base = import.meta.env.VITE_API_BASE_URL || window.location.origin;
        const url = new URL(base);

        url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
        url.pathname = '/ws/live';
        url.search = '';

        ws = new WebSocket(url.toString());

        ws.onopen = () => {
          ws?.send(JSON.stringify({
            type: 'auth',
            token
          }));
        };

        ws.onmessage = (message) => {
          try {
            const event: RealtimeEvent = JSON.parse(message.data);

            if (event.type === 'authenticated') {
              setIsConnected(true);
              return;
            }

            if (event.type === 'pong') return;

            setLastEvent(event);
            setRefreshTrigger(prev => prev + 1);

            switch (event.type) {
              case 'application_created':
                addToast(
                  'New Application Synced',
                  `Dossier for ${event.data?.application?.productName || 'Product'} created.`,
                  'success'
                );
                break;

              case 'document_uploaded':
                addToast(
                  'Document Uploaded',
                  `${event.data?.document?.name || 'File'} uploaded.`,
                  'info'
                );
                break;

              case 'document_deleted':
                addToast(
                  'Document Removed',
                  'Dossier index recalculated.',
                  'warning'
                );
                break;

              case 'requirement_updated':
                addToast(
                  'Requirement Verified',
                  `Checklist updated for ${event.data?.applicationId}.`,
                  'success'
                );
                break;

              case 'notification_created':
                setRefreshTrigger(prev => prev + 1);
                if (event.data?.notification) {
                  const notif = event.data.notification;
                  const targetUserId = event.data?.userId || notif.recipientUserId;
                  if (!currentUser || !targetUserId || targetUserId === currentUser.id) {
                    addToast(
                      notif.title || 'New Notification',
                      notif.message || '',
                      'info'
                    );
                    const notifId = String(notif.id || '');
                    const desktopAllowed = notif.desktopEligible !== false;
                    if (
                      desktopAllowed &&
                      notifId &&
                      !shownDesktopNotifIds.current.has(notifId) &&
                      typeof window !== 'undefined' &&
                      'Notification' in window &&
                      Notification.permission === 'granted'
                    ) {
                      shownDesktopNotifIds.current.add(notifId);
                      try {
                        const browserNotif = new Notification(notif.title || 'ISense Notification', {
                          body: notif.message || '',
                          icon: '/favicon.svg',
                          tag: `isense-${notifId}`,
                        });
                        browserNotif.onclick = () => {
                          window.focus();
                          if (notif.linkUrl) {
                            window.location.assign(notif.linkUrl);
                          }
                          browserNotif.close();
                        };
                      } catch {
                        // Ignore browser Notification constructor errors in restricted contexts
                      }
                    }
                  }
                }
                break;
            }
          } catch {
            // Ignore invalid messages.
          }
        };

        ws.onclose = () => {
          setIsConnected(false);

          if (active) {
            reconnectTimeout = setTimeout(connect, 4000);
          }
        };

        ws.onerror = () => {
          setIsConnected(false);
        };

      } catch {
        setIsConnected(false);
      }
    };

    connect();

    return () => {
      active = false;

      if (reconnectTimeout) {
        clearTimeout(reconnectTimeout);
      }

      if (ws) {
        ws.onclose = null;
        ws.close();
      }

      setIsConnected(false);
    };
  }, [isAuthenticated, isLoading]);

  return (
    <RealtimeContext.Provider
      value={{
        isConnected,
        lastEvent,
        toasts,
        dismissToast,
        triggerManualRefresh,
        refreshTrigger
      }}
    >
      {children}
    </RealtimeContext.Provider>
  );
};

export const useRealtime = (): RealtimeContextType => {
  const context = useContext(RealtimeContext);

  if (!context) {
    throw new Error('useRealtime must be used within a RealtimeProvider');
  }

  return context;
};

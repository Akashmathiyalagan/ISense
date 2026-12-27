import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Bell,
  Search,
  MessageCircle,
  Menu,
} from 'lucide-react';
import { apiClient } from '../../services/api';
import { notificationApi, UserNotificationItem } from '../../services/notificationApi';
import { useRealtime } from '../../context/RealtimeContext';
import { useAuth } from '../../hooks/useAuth';

interface NavbarProps {
  onToggleMobileMenu?: () => void;
}

type WhatsAppIntegrationState = 'checking' | 'ready' | 'unavailable';

export const Navbar: React.FC<NavbarProps> = ({ onToggleMobileMenu }) => {
  const navigate = useNavigate();
  const { isAuthenticated } = useAuth();
  const { isConnected, refreshTrigger } = useRealtime();
  const [whatsappState, setWhatsappState] = useState<WhatsAppIntegrationState>('checking');
  const [notifOpen, setNotifOpen] = useState(false);
  const [notifications, setNotifications] = useState<UserNotificationItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [notifLoading, setNotifLoading] = useState(false);
  const [notifError, setNotifError] = useState<string | null>(null);

  const loadNotifications = async (showSpinner = false) => {
    if (!isAuthenticated) return;
    if (showSpinner) setNotifLoading(true);
    setNotifError(null);
    try {
      const res = await notificationApi.list(25);
      setNotifications(res.notifications || []);
      setUnreadCount(res.unreadCount || 0);
    } catch {
      setNotifError('Unable to load notifications.');
    } finally {
      if (showSpinner) setNotifLoading(false);
    }
  };

  useEffect(() => {
    if (!isAuthenticated) {
      setNotifications([]);
      setUnreadCount(0);
      setNotifError(null);
      return;
    }
    void loadNotifications();
    const timer = window.setInterval(() => {
      void loadNotifications();
    }, 15000);
    const onFocus = () => void loadNotifications();
    const onVis = () => {
      if (document.visibilityState === 'visible') void loadNotifications();
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [isAuthenticated, refreshTrigger]);

  const handleNotificationClick = async (item: UserNotificationItem) => {
    if (!item.isRead) {
      try {
        await notificationApi.markRead(item.id);
        setNotifications((prev) => prev.map((n) => (n.id === item.id ? { ...n, isRead: true } : n)));
        setUnreadCount((c) => Math.max(0, c - 1));
      } catch {
        // Still allow navigation
      }
    }
    setNotifOpen(false);
    if (item.linkUrl) {
      navigate(item.linkUrl);
    }
  };

  const handleMarkAllRead = async () => {
    try {
      await notificationApi.markAllRead();
      setNotifications((prev) => prev.map((n) => ({ ...n, isRead: true })));
      setUnreadCount(0);
    } catch {
      // Ignore
    }
  };

  useEffect(() => {
    let active = true;

    const checkWhatsAppStatus = async () => {
      try {
        const res = await apiClient.get<{
          status?: string;
          readiness?: { configured?: boolean };
        }>('/api/whatsapp/status');

        if (!active) return;

        const isReady =
          res.data?.status === 'ready' && Boolean(res.data?.readiness?.configured);
        setWhatsappState(isReady ? 'ready' : 'unavailable');
      } catch {
        if (active) {
          setWhatsappState('unavailable');
        }
      }
    };

    void checkWhatsAppStatus();

    return () => {
      active = false;
    };
  }, []);

  const whatsappBadge =
    whatsappState === 'ready'
      ? {
          label: 'WhatsApp Ready',
          classes: 'bg-emerald-50 text-emerald-800 border-emerald-200',
          iconClass: 'text-emerald-600',
        }
      : whatsappState === 'checking'
      ? {
          label: 'WhatsApp Checking',
          classes: 'bg-slate-50 text-slate-600 border-slate-200',
          iconClass: 'text-slate-400',
        }
      : {
          label: 'WhatsApp Unavailable',
          classes: 'bg-slate-50 text-slate-600 border-slate-200',
          iconClass: 'text-slate-400',
        };

  return (
    <header className="h-16 bg-white border-b border-slate-200 px-4 sm:px-6 flex items-center justify-between sticky top-0 z-30">
      {/* Left: Mobile Menu Toggle & Search */}
      <div className="flex items-center gap-3 sm:gap-4 flex-1 max-w-md">
        <button
          onClick={onToggleMobileMenu}
          className="lg:hidden p-2 text-slate-500 hover:text-slate-800 hover:bg-slate-100 rounded-lg focus:outline-none"
          aria-label="Toggle Navigation"
        >
          <Menu className="w-5 h-5" />
        </button>

        {/* Global Search Bar */}
        <div className="relative w-full">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            placeholder="Search IS standards, products, or documents..."
            onClick={() => navigate('/standards')}
            readOnly
            className="w-full bg-slate-50 border border-slate-200 rounded-lg pl-9 pr-4 py-1.5 text-xs sm:text-sm text-slate-800 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:bg-white transition-all cursor-pointer"
          />
        </div>
      </div>

      {/* Right: Status indicators & Notifications */}
      <div className="flex items-center gap-2 sm:gap-3">
        {/* Real-Time Connection Indicator */}
        <div
          className={`hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-[11px] font-medium ${
            isConnected
              ? 'bg-slate-50 text-slate-700 border-slate-200'
              : 'bg-slate-50 text-slate-500 border-slate-200'
          }`}
        >
          <span
            className={`inline-block h-2 w-2 rounded-full ${
              isConnected ? 'bg-emerald-500' : 'bg-slate-400'
            }`}
          />
          <span>{isConnected ? 'Live Sync' : 'Sync Offline'}</span>
        </div>

        {/* Consolidated WhatsApp Status Indicator */}
        <div
          className={`hidden md:flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-medium ${whatsappBadge.classes}`}
        >
          <MessageCircle className={`w-3.5 h-3.5 ${whatsappBadge.iconClass}`} />
          <span>{whatsappBadge.label}</span>
        </div>

        {/* Notifications */}
        <div className="relative">
          <button
            type="button"
            onClick={() => {
              const next = !notifOpen;
              setNotifOpen(next);
              if (next) void loadNotifications(true);
            }}
            className="p-2 text-slate-500 hover:text-slate-700 hover:bg-slate-100 rounded-lg transition-colors relative"
            aria-label="Notifications"
          >
            <Bell className="w-4 h-4" />
            {unreadCount > 0 && (
              <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-blue-600 text-white text-[10px] font-bold flex items-center justify-center">
                {unreadCount > 9 ? '9+' : unreadCount}
              </span>
            )}
          </button>

          {notifOpen && (
            <div className="absolute right-0 mt-2 w-80 sm:w-96 bg-white rounded-xl border border-slate-200 shadow-lg z-50 overflow-hidden">
              <div className="px-3.5 py-2.5 border-b border-slate-100 flex items-center justify-between">
                <span className="text-xs font-semibold text-slate-900">Notifications</span>
                {unreadCount > 0 && (
                  <button
                    type="button"
                    onClick={handleMarkAllRead}
                    className="text-[11px] font-medium text-blue-600 hover:text-blue-700"
                  >
                    Mark all read
                  </button>
                )}
              </div>
              <div className="max-h-80 overflow-y-auto divide-y divide-slate-100">
                {notifLoading && notifications.length === 0 ? (
                  <div className="p-6 text-center text-xs text-slate-500">
                    Loading notifications...
                  </div>
                ) : notifError ? (
                  <div className="p-4 text-center text-xs text-rose-600">
                    {notifError}
                  </div>
                ) : notifications.length === 0 ? (
                  <div className="p-6 text-center text-xs text-slate-500">
                    No notifications yet.
                  </div>
                ) : (
                  notifications.map((n) => (
                    <button
                      key={n.id}
                      type="button"
                      onClick={() => void handleNotificationClick(n)}
                      className={`w-full text-left px-3.5 py-2.5 hover:bg-slate-50 transition-colors flex items-start gap-2.5 ${
                        n.isRead ? 'bg-white' : 'bg-blue-50/40'
                      }`}
                    >
                      <span
                        className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${
                          n.isRead ? 'bg-slate-300' : 'bg-blue-600'
                        }`}
                      />
                      <div className="min-w-0 flex-1">
                        <p className="text-xs font-semibold text-slate-900 truncate">{n.title}</p>
                        <p className="text-[11px] text-slate-600 mt-0.5 line-clamp-2">{n.message}</p>
                        <p className="text-[10px] text-slate-400 mt-1">
                          {new Date(n.createdAt).toLocaleString()}
                        </p>
                      </div>
                    </button>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </header>
  );
};

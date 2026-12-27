import React, { useEffect, useState } from 'react';
import { ShieldAlert, CheckCircle2, RotateCcw } from 'lucide-react';
import { adminApi, SecurityAlertItem } from '../../services/adminApi';
import { notificationApi, NotificationCapabilities, NotificationDeliveryItem } from '../../services/notificationApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const SecurityOperations: React.FC = () => {
  const [alerts, setAlerts] = useState<SecurityAlertItem[]>([]);
  const [notifications, setNotifications] = useState<any[]>([]);
  const [channelDeliveries, setChannelDeliveries] = useState<NotificationDeliveryItem[]>([]);
  const [channelCaps, setChannelCaps] = useState<NotificationCapabilities | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [severityFilter, setSeverityFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [aRes, nRes, dRes] = await Promise.all([
        adminApi.getSecurityAlertsV2({
          severity: severityFilter !== 'all' ? severityFilter : undefined,
          status: statusFilter !== 'all' ? statusFilter : undefined,
        }),
        adminApi.getSecurityNotifications(),
        notificationApi.listAdminDeliveries({ limit: 50 }).catch(() => ({ deliveries: [], capabilities: null as any })),
      ]);
      setAlerts(aRes.alerts);
      setNotifications(nRes.notifications);
      setChannelDeliveries(dRes.deliveries || []);
      if (dRes.capabilities) {
        setChannelCaps(dRes.capabilities);
      }
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [severityFilter, statusFilter]);

  const handleAck = async (id: string) => {
    setError(null);
    try {
      await adminApi.acknowledgeAlert(id, 'Acknowledged for investigation');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleResolve = async (id: string) => {
    const note = window.prompt('Enter resolution explanation (min 5 characters):');
    if (!note || note.trim().length < 5) return;
    setError(null);
    try {
      await adminApi.resolveAlert(id, note.trim());
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleReopen = async (id: string) => {
    setError(null);
    try {
      await adminApi.reopenAlert(id, 'Reopened by security operations');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="Security Operations & Alerts"
        description="Investigate, assign, and resolve threshold-triggered security alerts with full history."
      />

      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      <div className="flex flex-wrap gap-2.5 text-xs">
        <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)} className="border border-slate-300 rounded-lg px-3 py-1.5 bg-white">
          <option value="all">All Severities</option>
          <option value="CRITICAL">CRITICAL</option>
          <option value="HIGH">HIGH</option>
          <option value="MEDIUM">MEDIUM</option>
        </select>
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="border border-slate-300 rounded-lg px-3 py-1.5 bg-white">
          <option value="all">All Statuses</option>
          <option value="OPEN">OPEN</option>
          <option value="ACKNOWLEDGED">ACKNOWLEDGED</option>
          <option value="RESOLVED">RESOLVED</option>
        </select>
      </div>

      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-6 text-xs text-slate-500">Loading security alerts...</div>
        ) : alerts.length === 0 ? (
          <div className="p-6 text-xs text-slate-500">No security alerts match the current filters.</div>
        ) : (
          <div className="divide-y divide-slate-100 text-xs">
            {alerts.map((a) => (
              <div key={a.id} className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <ShieldAlert className="w-4 h-4 text-amber-600" />
                    <span className="font-semibold text-slate-900">{a.title}</span>
                    <span className="px-2 py-0.5 rounded bg-slate-100 font-semibold text-[10px]">{a.severity}</span>
                    <span className="px-2 py-0.5 rounded bg-blue-50 text-blue-700 font-semibold text-[10px]">{a.status || 'OPEN'}</span>
                  </div>
                  <p className="text-slate-500">
                    ID: {a.id} • Actor: {a.actorId} • {new Date(a.createdAt).toLocaleString()}
                  </p>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {a.status === 'OPEN' && (
                    <Button size="sm" variant="outline" onClick={() => handleAck(a.id)}>Acknowledge</Button>
                  )}
                  {a.status !== 'RESOLVED' ? (
                    <Button size="sm" variant="primary" onClick={() => handleResolve(a.id)} icon={<CheckCircle2 className="w-3.5 h-3.5" />}>
                      Resolve
                    </Button>
                  ) : (
                    <Button size="sm" variant="outline" onClick={() => handleReopen(a.id)} icon={<RotateCcw className="w-3.5 h-3.5" />}>
                      Reopen
                    </Button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="bg-white rounded-xl border border-slate-200 p-4 text-xs space-y-2">
        <h3 className="font-semibold text-slate-900">Alert Notification Delivery Log ({notifications.length})</h3>
        {notifications.length === 0 ? (
          <p className="text-slate-500">No alert notifications dispatched.</p>
        ) : (
          <div className="divide-y divide-slate-100">
            {notifications.map((n) => (
              <div key={n.id} className="py-1.5 flex justify-between">
                <span>{n.alertId} → {n.recipient} ({n.channel})</span>
                <span className="font-semibold">{n.status} ({n.attempts} attempt(s))</span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="bg-white rounded-xl border border-slate-200 p-4 text-xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-semibold text-slate-900">Multi-Channel Notification Delivery Diagnostics ({channelDeliveries.length})</h3>
          {channelCaps && (
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              <span className={`px-2 py-0.5 rounded ${channelCaps.emailConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
                Email: {channelCaps.emailConfigured ? 'Configured' : 'Not Configured'}
              </span>
              <span className={`px-2 py-0.5 rounded ${channelCaps.whatsappTemplateConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
                WhatsApp Template: {channelCaps.whatsappTemplateConfigured ? 'Configured' : 'Not Configured'}
              </span>
              <span className={`px-2 py-0.5 rounded ${channelCaps.webPushConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
                Web Push VAPID: {channelCaps.webPushConfigured ? 'Configured' : 'Not Configured'}
              </span>
            </div>
          )}
        </div>
        {channelDeliveries.length === 0 ? (
          <p className="text-slate-500">No multi-channel outbox deliveries recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-1.5 pr-3">Event</th>
                  <th className="py-1.5 pr-3">Channel</th>
                  <th className="py-1.5 pr-3">Priority</th>
                  <th className="py-1.5 pr-3">Status</th>
                  <th className="py-1.5 pr-3">Attempts</th>
                  <th className="py-1.5 pr-3">Outcome / Failure</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {channelDeliveries.map((d) => (
                  <tr key={d.id}>
                    <td className="py-1.5 pr-3 font-medium text-slate-800">{d.eventType}</td>
                    <td className="py-1.5 pr-3">{d.channel}</td>
                    <td className="py-1.5 pr-3 uppercase">{d.priority}</td>
                    <td className="py-1.5 pr-3 font-semibold">{d.status}</td>
                    <td className="py-1.5 pr-3">{d.attemptCount}/{d.maxAttempts}</td>
                    <td className="py-1.5 pr-3 text-slate-500">{d.failureCategory || d.providerResponseCategory || '-'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};

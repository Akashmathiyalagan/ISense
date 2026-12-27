import React, { useEffect, useState } from 'react';
import { RefreshCw, AlertCircle } from 'lucide-react';
import { adminApi, CentralAuditEvent } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const AdminDashboard: React.FC = () => {
  const [metrics, setMetrics] = useState<Record<string, number> | null>(null);
  const [recent, setRecent] = useState<CentralAuditEvent[]>([]);
  const [health, setHealth] = useState<Record<string, any> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await adminApi.getDashboard();
      setMetrics(data.metrics);
      setRecent(data.recentAdminActivities);
      setHealth(data.systemHealth);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const statRows = metrics
    ? [
        { label: 'Total Manufacturers', value: metrics.totalManufacturers },
        { label: 'Active Manufacturers', value: metrics.activeManufacturers },
        { label: 'Suspended Accounts', value: metrics.suspendedAccounts },
        { label: 'Indian Manufacturers', value: metrics.indianManufacturers },
        { label: 'Foreign Manufacturers', value: metrics.foreignManufacturers },
        { label: 'Total Reviewers', value: metrics.totalReviewers },
        { label: 'Active Reviewers', value: metrics.activeReviewers },
        { label: 'Applications Awaiting Review', value: metrics.applicationsAwaitingReview },
        { label: 'Applications Under Review', value: metrics.applicationsUnderReview },
        { label: 'Documents Awaiting Verification', value: metrics.documentsAwaitingVerification },
        { label: 'Documents Requiring Correction', value: metrics.documentsRequiringCorrection },
        { label: 'Open Security Alerts', value: metrics.securityAlertsRequiringAttention },
      ]
    : [];

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <PageHeader
          title="Admin Operations Overview"
          description="Live platform operational metrics, review queue status, and system health."
        />
        <Button size="sm" variant="outline" onClick={load} icon={<RefreshCw className="w-3.5 h-3.5" />}>
          Refresh
        </Button>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="p-8 bg-white rounded-xl border border-slate-200 text-xs text-slate-500">
          Loading operational metrics...
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
            {statRows.map((s) => (
              <div key={s.label} className="bg-white rounded-xl border border-slate-200 p-4">
                <span className="text-[11px] font-medium text-slate-500 block">{s.label}</span>
                <span className="text-xl font-bold text-slate-900 mt-1 block">{s.value}</span>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2 bg-white rounded-xl border border-slate-200 p-5 space-y-3">
              <h2 className="text-sm font-semibold text-slate-900">Recent Administrative &amp; Business Activity</h2>
              {recent.length === 0 ? (
                <p className="text-xs text-slate-500">No recent activity recorded.</p>
              ) : (
                <div className="divide-y divide-slate-100 text-xs">
                  {recent.map((ev) => (
                    <div key={ev.eventId} className="py-2 flex items-center justify-between gap-2">
                      <div>
                        <span className="font-semibold text-slate-800">{ev.eventType}</span>
                        <span className="text-slate-500 ml-2">{ev.targetType}:{ev.targetId}</span>
                      </div>
                      <span className="text-slate-400 whitespace-nowrap">{new Date(ev.timestamp).toLocaleString()}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-5 space-y-3 text-xs">
              <h2 className="text-sm font-semibold text-slate-900">System Health Summary</h2>
              <div className="space-y-2">
                <div className="flex justify-between">
                  <span className="text-slate-500">Backend API:</span>
                  <span className="font-semibold text-emerald-700">{health?.backend || 'unknown'}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Audit Database:</span>
                  <span className="font-semibold text-slate-900">{health?.auditDb || 'unknown'}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Open Alerts:</span>
                  <span className="font-semibold text-slate-900">{health?.openSecurityAlerts ?? 0}</span>
                </div>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
};

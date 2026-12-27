import React, { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { adminApi } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const SystemHealth: React.FC = () => {
  const [health, setHealth] = useState<any | null>(null);
  const [storage, setStorage] = useState<any | null>(null);
  const [integrations, setIntegrations] = useState<Array<{ name: string; status: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [h, s, i] = await Promise.all([
        adminApi.getSystemHealth(),
        adminApi.getSystemStorage(),
        adminApi.getSystemIntegrations(),
      ]);
      setHealth(h);
      setStorage(s);
      setIntegrations(i.integrations);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <PageHeader
          title="System Health & Monitoring"
          description="Platform liveness, readiness, storage aggregates, and integration status."
        />
        <Button size="sm" variant="outline" onClick={load} icon={<RefreshCw className="w-3.5 h-3.5" />}>
          Refresh
        </Button>
      </div>

      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      {loading ? (
        <div className="p-6 bg-white rounded-xl border border-slate-200 text-xs text-slate-500">Checking system health...</div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
          <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2">
            <h3 className="font-semibold text-slate-900">Core Services</h3>
            <p>Liveness: <strong>{health?.liveness}</strong></p>
            <p>Readiness: <strong>{health?.readiness}</strong></p>
            {Object.entries(health?.components || {}).map(([k, v]) => (
              <div key={k} className="flex justify-between text-slate-600">
                <span>{k}</span>
                <span className="font-semibold text-slate-900">{String(v)}</span>
              </div>
            ))}
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2">
            <h3 className="font-semibold text-slate-900">Storage &amp; Sessions</h3>
            <div className="flex justify-between"><span>Users</span><strong>{storage?.usersCount}</strong></div>
            <div className="flex justify-between"><span>Applications</span><strong>{storage?.applicationsCount}</strong></div>
            <div className="flex justify-between"><span>Documents</span><strong>{storage?.documentsCount}</strong></div>
            <div className="flex justify-between"><span>Uploaded Volume</span><strong>{storage?.uploadedDocumentsTotalMb} MB</strong></div>
            <div className="flex justify-between"><span>Active Sessions</span><strong>{storage?.activeSessionsCount}</strong></div>
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2">
            <h3 className="font-semibold text-slate-900">External Integrations</h3>
            {integrations.map((intg) => (
              <div key={intg.name} className="flex justify-between text-slate-600">
                <span>{intg.name}</span>
                <span className="font-semibold text-slate-900">{intg.status}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};

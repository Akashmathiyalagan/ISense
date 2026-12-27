import React, { useEffect, useState } from 'react';
import {
  ShieldAlert,
  FileText,
  Download,
  RefreshCw,
  CheckCircle2,
  AlertTriangle,
  Search,
  ShieldCheck,
  X,
} from 'lucide-react';
import { useAuth } from '../../hooks/useAuth';
import { adminApi, CentralAuditEvent, SecurityAlertItem } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const AuditLogs: React.FC = () => {
  const { currentUser } = useAuth();
  const roleValue = String(currentUser?.role || currentUser?.userType || '').toLowerCase();
  const isAdmin = ['admin', 'security_admin', 'security administrator', 'super_admin', 'super administrator'].includes(roleValue);

  const [activeTab, setActiveTab] = useState<'BUSINESS' | 'SECURITY'>('BUSINESS');
  const [events, setEvents] = useState<CentralAuditEvent[]>([]);
  const [alerts, setAlerts] = useState<SecurityAlertItem[]>([]);
  const [integrity, setIntegrity] = useState<{ valid: boolean; chains: Record<string, { valid: boolean; checked: number }> } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);

  // Filters
  const [eventType, setEventType] = useState('');
  const [severity, setSeverity] = useState('all');
  const [outcome, setOutcome] = useState('all');
  const [actorId, setActorId] = useState('');
  const [applicationId, setApplicationId] = useState('');
  const [documentId, setDocumentId] = useState('');
  const [eventId, setEventId] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');

  const [selectedEvent, setSelectedEvent] = useState<CentralAuditEvent | null>(null);

  const loadData = async (targetPage = page) => {
    if (!isAdmin) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const params = {
        page: targetPage,
        page_size: 25,
        event_type: eventType.trim() || undefined,
        severity: severity !== 'all' ? severity : undefined,
        outcome: outcome !== 'all' ? outcome : undefined,
        actor_id: actorId.trim() || undefined,
        application_id: applicationId.trim() || undefined,
        document_id: documentId.trim() || undefined,
        event_id: eventId.trim() || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      };
      const [res, alertsRes] = await Promise.all([
        activeTab === 'BUSINESS' ? adminApi.getBusinessAudit(params) : adminApi.getSecurityAudit(params),
        adminApi.getSecurityAlerts(),
      ]);
      setEvents(res.events);
      setPage(res.page);
      setTotalPages(res.totalPages);
      setTotal(res.total);
      setAlerts(alertsRes.alerts);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadData(1);
  }, [activeTab]);

  const handleVerifyIntegrity = async () => {
    setError(null);
    try {
      const res = await adminApi.verifyAuditIntegrity();
      setIntegrity(res);
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleExportCsv = async () => {
    setError(null);
    try {
      const blob = await adminApi.exportCentralAuditCsv({
        eventCategory: activeTab,
        eventType: eventType.trim() || undefined,
        severity: severity !== 'all' ? severity : undefined,
        outcome: outcome !== 'all' ? outcome : undefined,
        actorId: actorId.trim() || undefined,
        applicationId: applicationId.trim() || undefined,
        documentId: documentId.trim() || undefined,
        dateFrom: dateFrom || undefined,
        dateTo: dateTo || undefined,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `isense_${activeTab.toLowerCase()}_audit.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  if (!isAdmin) {
    return (
      <div className="bg-white rounded-xl border border-rose-200 p-8 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-rose-600 mx-auto" />
        <h2 className="text-base font-semibold text-slate-900">Administrator Access Required</h2>
        <p className="text-xs text-slate-500">You do not have permission to view centralised audit and security event logs.</p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <PageHeader
          title="Audit Trail & Security Events"
          description="Tamper-evident business activity audit trail and security operations log."
        />
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={handleVerifyIntegrity} icon={<ShieldCheck className="w-3.5 h-3.5" />}>
            Verify Hash Chain
          </Button>
          <Button size="sm" variant="outline" onClick={handleExportCsv} icon={<Download className="w-3.5 h-3.5" />}>
            Export CSV
          </Button>
        </div>
      </div>

      {integrity && (
        <div className={`p-3 rounded-lg border text-xs flex items-center gap-2 ${
          integrity.valid ? 'bg-emerald-50 border-emerald-200 text-emerald-800' : 'bg-rose-50 border-rose-200 text-rose-800'
        }`}>
          {integrity.valid ? <CheckCircle2 className="w-4 h-4 shrink-0" /> : <AlertTriangle className="w-4 h-4 shrink-0" />}
          <span>
            Hash-chain integrity: <strong>{integrity.valid ? 'VALID' : 'FAILED'}</strong> (Business:{' '}
            {integrity.chains.BUSINESS?.checked || 0} events, Security: {integrity.chains.SECURITY?.checked || 0} events)
          </span>
        </div>
      )}

      {alerts.length > 0 && (
        <div className="bg-amber-50 border border-amber-200 rounded-xl p-3.5 text-xs space-y-1.5">
          <div className="font-semibold text-amber-900 flex items-center gap-1.5">
            <AlertTriangle className="w-4 h-4 text-amber-600" />
            <span>Recent Security Alerts ({alerts.length})</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {alerts.slice(0, 4).map((a) => (
              <div key={a.id} className="bg-white rounded-lg border border-amber-200/80 p-2 flex items-center justify-between gap-2">
                <div>
                  <span className="font-semibold text-slate-900">{a.title}</span>
                  <span className="block text-[11px] text-slate-500">Actor: {a.actorId} • {new Date(a.createdAt).toLocaleString()}</span>
                </div>
                <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-amber-100 text-amber-900">{a.severity}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-200 pb-2">
        <button
          type="button"
          onClick={() => setActiveTab('BUSINESS')}
          className={`px-3.5 py-2 rounded-lg text-xs font-semibold inline-flex items-center gap-1.5 ${
            activeTab === 'BUSINESS' ? 'bg-blue-50 text-blue-700 border border-blue-200' : 'text-slate-600 hover:bg-slate-100'
          }`}
        >
          <FileText className="w-3.5 h-3.5" />
          Business Audit Trail
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('SECURITY')}
          className={`px-3.5 py-2 rounded-lg text-xs font-semibold inline-flex items-center gap-1.5 ${
            activeTab === 'SECURITY' ? 'bg-blue-50 text-blue-700 border border-blue-200' : 'text-slate-600 hover:bg-slate-100'
          }`}
        >
          <ShieldAlert className="w-3.5 h-3.5" />
          Security Events
        </button>
      </div>

      {/* Filters */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5 text-xs">
        <input type="text" value={eventType} onChange={(e) => setEventType(e.target.value)} placeholder="Event Type" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="text" value={actorId} onChange={(e) => setActorId(e.target.value)} placeholder="Actor ID" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="text" value={applicationId} onChange={(e) => setApplicationId(e.target.value)} placeholder="Application ID" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="text" value={documentId} onChange={(e) => setDocumentId(e.target.value)} placeholder="Document ID" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="text" value={eventId} onChange={(e) => setEventId(e.target.value)} placeholder="Event ID" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <select value={severity} onChange={(e) => setSeverity(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Severities</option>
          <option value="INFO">INFO</option>
          <option value="LOW">LOW</option>
          <option value="MEDIUM">MEDIUM</option>
          <option value="HIGH">HIGH</option>
          <option value="CRITICAL">CRITICAL</option>
        </select>
        <select value={outcome} onChange={(e) => setOutcome(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Outcomes</option>
          <option value="SUCCESS">SUCCESS</option>
          <option value="FAILURE">FAILURE</option>
          <option value="DENIED">DENIED</option>
          <option value="BLOCKED">BLOCKED</option>
        </select>
        <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <Button size="sm" variant="primary" onClick={() => loadData(1)} icon={<Search className="w-3.5 h-3.5" />}>
          Apply Filters
        </Button>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">
          {error}
        </div>
      )}

      {/* Table */}
      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-xs text-slate-500 inline-flex items-center justify-center w-full gap-2">
            <RefreshCw className="w-4 h-4 animate-spin" /> Loading audit events...
          </div>
        ) : events.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">
            No audit events match your current filters.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-slate-600">
              <thead className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold uppercase text-slate-700">
                <tr>
                  <th className="px-4 py-3">Timestamp</th>
                  <th className="px-4 py-3">Event Type</th>
                  <th className="px-4 py-3">Actor</th>
                  <th className="px-4 py-3">Target</th>
                  <th className="px-4 py-3">Outcome</th>
                  <th className="px-4 py-3">Severity</th>
                  <th className="px-4 py-3">Correlation ID</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {events.map((ev) => (
                  <tr
                    key={ev.eventId}
                    onClick={() => setSelectedEvent(ev)}
                    className="hover:bg-slate-50 cursor-pointer"
                  >
                    <td className="px-4 py-3 whitespace-nowrap">{new Date(ev.timestamp).toLocaleString()}</td>
                    <td className="px-4 py-3 font-medium text-slate-900">{ev.eventType}</td>
                    <td className="px-4 py-3">{ev.actorId} ({ev.actorRole})</td>
                    <td className="px-4 py-3">{ev.targetType}:{ev.targetId}</td>
                    <td className="px-4 py-3 font-semibold">{ev.outcome}</td>
                    <td className="px-4 py-3">{ev.severity}</td>
                    <td className="px-4 py-3 font-mono text-[11px]">{ev.correlationId}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="px-4 py-3 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
          <span>Total: {total} event(s)</span>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => loadData(page - 1)}>
              Previous
            </Button>
            <span>Page {page} of {totalPages}</span>
            <Button size="sm" variant="outline" disabled={page >= totalPages} onClick={() => loadData(page + 1)}>
              Next
            </Button>
          </div>
        </div>
      </div>

      {/* Event Details Modal */}
      {selectedEvent && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-2xl bg-white rounded-2xl border border-slate-200 shadow-xl p-6 space-y-4 max-h-[85vh] overflow-y-auto text-xs">
            <div className="flex items-start justify-between">
              <div>
                <h3 className="text-base font-semibold text-slate-900">{selectedEvent.eventType}</h3>
                <p className="text-slate-500 font-mono">{selectedEvent.eventId} • {selectedEvent.correlationId}</p>
              </div>
              <button type="button" onClick={() => setSelectedEvent(null)} className="text-slate-400 hover:text-slate-600 p-1">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2 bg-slate-50 p-3 rounded-lg border border-slate-200">
              <div><strong>Category:</strong> {selectedEvent.eventCategory}</div>
              <div><strong>Outcome / Severity:</strong> {selectedEvent.outcome} / {selectedEvent.severity}</div>
              <div><strong>Actor:</strong> {selectedEvent.actorId} ({selectedEvent.actorRole})</div>
              <div><strong>Retention:</strong> {selectedEvent.retentionCategory}</div>
              <div><strong>Application ID:</strong> {selectedEvent.applicationId || 'N/A'}</div>
              <div><strong>Document ID:</strong> {selectedEvent.documentId || 'N/A'}</div>
            </div>
            {(selectedEvent.beforeState || selectedEvent.afterState) && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                  <p className="font-semibold text-slate-800 mb-1">Before State</p>
                  <pre className="text-[11px] overflow-x-auto">{JSON.stringify(selectedEvent.beforeState, null, 2)}</pre>
                </div>
                <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                  <p className="font-semibold text-slate-800 mb-1">After State</p>
                  <pre className="text-[11px] overflow-x-auto">{JSON.stringify(selectedEvent.afterState, null, 2)}</pre>
                </div>
              </div>
            )}
            <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
              <p className="font-semibold text-slate-800 mb-1">Metadata &amp; Hash</p>
              <pre className="text-[11px] overflow-x-auto">{JSON.stringify(selectedEvent.metadata, null, 2)}</pre>
              <p className="mt-2 font-mono text-[10px] text-slate-500 break-all">Hash: {selectedEvent.eventHash}</p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

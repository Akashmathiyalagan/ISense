import React, { useEffect, useState } from 'react';
import {
  ShieldCheck,
  FileCheck2,
  XCircle,
  RotateCcw,
  Users,
  FileText,
  Database,
  Trash2,
  RefreshCw,
  AlertTriangle,
  CheckCircle2,
  FolderOpen,
  Activity,
  Search,
  UserX,
  UserCheck,
  Shield,
} from 'lucide-react';
import { useAuth } from '../hooks/useAuth';
import { AdminOverview, AdminUserItem, AuditLogItem, adminApi } from '../services/adminApi';
import { isAdminRole } from '../utils/roles';
import { ttlCache } from '../utils/cache';
import { Button } from '../components/common/Button';

type AdminTab = 'overview' | 'users' | 'documents' | 'applications' | 'audit' | 'system';
type DocFilter = 'all' | 'pending' | 'verified' | 'rejected' | 'rereview';

interface PendingAction {
  type: 'suspend' | 'reactivate' | 'role';
  user: AdminUserItem;
  nextRole?: 'Manufacturer' | 'Reviewer';
}

export const Admin: React.FC = () => {
  const { currentUser } = useAuth();
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<AdminTab>('overview');
  const [docFilter, setDocFilter] = useState<DocFilter>('pending');
  const [notesByDoc, setNotesByDoc] = useState<Record<string, string>>({});
  const [actionDocId, setActionDocId] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [frontendCacheStats, setFrontendCacheStats] = useState(() => ttlCache.stats());

  // Filters
  const [userSearch, setUserSearch] = useState('');
  const [userRoleFilter, setUserRoleFilter] = useState('all');
  const [userStatusFilter, setUserStatusFilter] = useState('all');
  const [appSearch, setAppSearch] = useState('');
  const [appStatusFilter, setAppStatusFilter] = useState('all');
  const [auditSearch, setAuditSearch] = useState('');
  const [auditRoleFilter, setAuditRoleFilter] = useState('all');
  const [auditCategoryFilter, setAuditCategoryFilter] = useState('all');
  const [auditResultFilter, setAuditResultFilter] = useState('all');
  const [auditDateFrom, setAuditDateFrom] = useState('');
  const [auditDateTo, setAuditDateTo] = useState('');
  const [auditPage, setAuditPage] = useState(1);
  const [auditTotalPages, setAuditTotalPages] = useState(1);
  const [auditTotal, setAuditTotal] = useState(0);
  const [auditSummary, setAuditSummary] = useState<{
    totalEvents: number;
    successCount: number;
    failureCount: number;
    deniedCount: number;
    activeActors24h: number;
    activeActors7d: number;
  } | null>(null);
  const [selectedAuditEvent, setSelectedAuditEvent] = useState<AuditLogItem | null>(null);

  // Confirmation dialog state
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [pendingCacheClear, setPendingCacheClear] = useState<{ scope: 'backend' | 'frontend'; namespace?: string; label: string } | null>(null);
  const [suspendReason, setSuspendReason] = useState('');
  const [confirmBusy, setConfirmBusy] = useState(false);

  const isAdmin = isAdminRole(currentUser);

  const loadAuditPage = async (targetPage = auditPage) => {
    try {
      const auditData = await adminApi.getAuditLogs({
        page: targetPage,
        pageSize: 25,
        role: auditRoleFilter,
        category: auditCategoryFilter,
        result: auditResultFilter,
        dateFrom: auditDateFrom,
        dateTo: auditDateTo,
        search: auditSearch,
      });
      setAuditLogs(auditData.logs);
      setAuditPage(auditData.page);
      setAuditTotalPages(auditData.totalPages);
      setAuditTotal(auditData.total);
      if (auditData.summary) setAuditSummary(auditData.summary);
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Failed to load audit logs.');
    }
  };

  const handleExportAuditCsv = async () => {
    try {
      const blob = await adminApi.exportAuditLogsCsv({
        role: auditRoleFilter,
        category: auditCategoryFilter,
        result: auditResultFilter,
        dateFrom: auditDateFrom,
        dateTo: auditDateTo,
        search: auditSearch,
      });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'isense_audit_logs.csv';
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Failed to export audit logs.');
    }
  };

  const loadAll = async () => {
    setLoading(true);
    setError(null);
    try {
      const [ovData, auditData] = await Promise.all([
        adminApi.getOverview(),
        adminApi.getAuditLogs({
          page: auditPage,
          pageSize: 25,
          role: auditRoleFilter,
          category: auditCategoryFilter,
          result: auditResultFilter,
          dateFrom: auditDateFrom,
          dateTo: auditDateTo,
          search: auditSearch,
        }),
      ]);
      setOverview(ovData);
      setAuditLogs(auditData.logs);
      setAuditPage(auditData.page);
      setAuditTotalPages(auditData.totalPages);
      setAuditTotal(auditData.total);
      if (auditData.summary) setAuditSummary(auditData.summary);
      setFrontendCacheStats(ttlCache.stats());
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Failed to load admin console.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isAdmin) {
      void loadAll();
    } else {
      setLoading(false);
    }
  }, [isAdmin]);

  const handleReviewDocument = async (
    docId: string,
    status: 'Verified' | 'Rejected' | 'Resubmission Required'
  ) => {
    setActionDocId(docId);
    setBanner(null);
    setError(null);
    try {
      await adminApi.reviewDocument(docId, status, notesByDoc[docId]);
      setBanner(`Document updated to ${status}.`);
      await loadAll();
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Failed to update document status.');
    } finally {
      setActionDocId(null);
    }
  };

  const handleConfirmUserAction = async () => {
    if (!pendingAction) return;
    setConfirmBusy(true);
    setBanner(null);
    setError(null);
    try {
      if (pendingAction.type === 'suspend') {
        await adminApi.suspendUser(
          pendingAction.user.id,
          suspendReason.trim() || 'Suspended by administrator'
        );
        setBanner(`Suspended account ${pendingAction.user.email} and revoked active sessions.`);
      } else if (pendingAction.type === 'reactivate') {
        await adminApi.reactivateUser(pendingAction.user.id);
        setBanner(`Reactivated account ${pendingAction.user.email}.`);
      } else if (pendingAction.type === 'role' && pendingAction.nextRole) {
        await adminApi.updateUserRole(pendingAction.user.id, pendingAction.nextRole);
        setBanner(`Updated role for ${pendingAction.user.email} to ${pendingAction.nextRole}.`);
      }
      setPendingAction(null);
      setSuspendReason('');
      await loadAll();
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Administrative action failed.');
    } finally {
      setConfirmBusy(false);
    }
  };

  const handleClearBackendCache = async (namespace?: string) => {
    setBanner(null);
    setError(null);
    try {
      const res = await adminApi.clearBackendCache(namespace);
      setBanner(`Cleared ${res.cleared} backend cache entr${res.cleared === 1 ? 'y' : 'ies'}.`);
      await loadAll();
    } catch (err: any) {
      setError(err?.response?.data?.detail || err?.message || 'Failed to clear backend cache.');
    }
  };

  const handleClearFrontendCache = () => {
    adminApi.clearFrontendCache();
    setFrontendCacheStats(ttlCache.stats());
    setBanner('Cleared frontend TTL cache.');
  };

  if (!isAdmin) {
    return (
      <div className="max-w-2xl mx-auto mt-10 bg-white border border-slate-200 rounded-xl p-8 text-center">
        <ShieldCheck className="w-10 h-10 text-slate-400 mx-auto mb-3" />
        <h1 className="text-lg font-bold text-slate-900">Administrator Access Required</h1>
        <p className="text-sm text-slate-600 mt-1">
          Only authorised ISense administrators can access the Admin Dashboard.
        </p>
      </div>
    );
  }

  const filteredDocs = (overview?.documents || []).filter((doc) => {
    if (docFilter === 'all') return true;
    if (docFilter === 'pending') {
      return ['Uploaded', 'Under Review', 'Resubmission Required'].includes(doc.status);
    }
    if (docFilter === 'verified') return doc.status === 'Verified';
    if (docFilter === 'rejected') return doc.status === 'Rejected';
    if (docFilter === 'rereview') return Boolean(doc.needsReReview);
    return true;
  });

  const filteredUsers = (overview?.users || []).filter((u) => {
    const q = userSearch.trim().toLowerCase();
    const matchesSearch =
      !q ||
      u.fullName.toLowerCase().includes(q) ||
      u.email.toLowerCase().includes(q) ||
      (u.organisation || '').toLowerCase().includes(q);
    const r = String(u.role || u.userType || '').toLowerCase();
    const matchesRole = userRoleFilter === 'all' || r === userRoleFilter;
    const st = (u.accountStatus || 'active').toLowerCase();
    const matchesStatus = userStatusFilter === 'all' || st === userStatusFilter;
    return matchesSearch && matchesRole && matchesStatus;
  });

  const filteredApps = (overview?.applications || []).filter((a) => {
    const q = appSearch.trim().toLowerCase();
    const matchesSearch =
      !q ||
      a.id.toLowerCase().includes(q) ||
      a.productName.toLowerCase().includes(q) ||
      a.ownerEmail.toLowerCase().includes(q);
    const matchesStatus =
      appStatusFilter === 'all' || a.status.toLowerCase() === appStatusFilter.toLowerCase();
    return matchesSearch && matchesStatus;
  });

  const filteredLogs = auditLogs.filter((l) => {
    const q = auditSearch.trim().toLowerCase();
    if (!q) return true;
    return (
      l.actorEmail.toLowerCase().includes(q) ||
      l.action.toLowerCase().includes(q) ||
      l.targetId.toLowerCase().includes(q) ||
      l.outcome.toLowerCase().includes(q)
    );
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <div className="inline-flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-blue-700 mb-1">
            <ShieldCheck className="w-4 h-4" /> Admin Console
          </div>
          <h1 className="text-2xl font-bold text-slate-900">ISense Administration</h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Manage users, reviewer roles, applications, document verification, audit logs, and caches.
          </p>
        </div>
        <Button variant="secondary" onClick={loadAll} isLoading={loading}>
          <RefreshCw className="w-4 h-4 mr-1.5" /> Refresh
        </Button>
      </div>

      {banner && (
        <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-medium flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{banner}</span>
        </div>
      )}

      {error && (
        <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-800 text-xs font-medium flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* KPIs */}
      {overview && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="bg-white border border-slate-200 rounded-xl p-4">
            <div className="flex items-center justify-between text-xs text-slate-500 font-medium">
              <span>Registered Users</span>
              <Users className="w-4 h-4 text-indigo-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900 mt-1">{overview.summary.totalUsers}</p>
            <p className="text-[11px] text-slate-400 mt-0.5">
              {overview.summary.activeUsers} active · {overview.summary.suspendedUsers} suspended
            </p>
          </div>
          <div className="bg-white border border-slate-200 rounded-xl p-4">
            <div className="flex items-center justify-between text-xs text-slate-500 font-medium">
              <span>Applications</span>
              <FileText className="w-4 h-4 text-blue-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900 mt-1">
              {overview.summary.totalApplications}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">Across all manufacturers</p>
          </div>
          <div className="bg-white border border-slate-200 rounded-xl p-4">
            <div className="flex items-center justify-between text-xs text-slate-500 font-medium">
              <span>Pending Doc Reviews</span>
              <FolderOpen className="w-4 h-4 text-amber-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900 mt-1">
              {overview.summary.pendingReviewDocuments}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">
              {overview.summary.verifiedDocuments} verified · {overview.summary.rejectedDocuments} rejected
            </p>
          </div>
          <div className="bg-white border border-slate-200 rounded-xl p-4">
            <div className="flex items-center justify-between text-xs text-slate-500 font-medium">
              <span>System &amp; Cache</span>
              <Activity className="w-4 h-4 text-emerald-600" />
            </div>
            <p className="text-2xl font-bold text-slate-900 mt-1 capitalize">
              {overview.systemHealth.backend}
            </p>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Cache hit rate: {overview.cache.hitRatePercent}%
            </p>
          </div>
        </div>
      )}

      {/* Tabs */}
      <div className="border-b border-slate-200 flex flex-wrap gap-6 text-sm font-medium">
        {(
          [
            { id: 'overview', label: 'Overview' },
            { id: 'users', label: 'Users & Roles' },
            { id: 'documents', label: 'Document Verification' },
            { id: 'applications', label: 'Applications' },
            { id: 'audit', label: 'Audit Logs' },
            { id: 'system', label: 'System & Cache' },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveTab(tab.id)}
            className={`pb-2.5 border-b-2 transition-colors ${
              activeTab === tab.id
                ? 'border-blue-600 text-blue-700 font-semibold'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Overview Tab */}
      {activeTab === 'overview' && overview && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-3">
            <h2 className="text-sm font-bold text-slate-900">Recent Account Registrations</h2>
            {overview.recentUsers.length === 0 ? (
              <p className="text-xs text-slate-400">No users registered.</p>
            ) : (
              <div className="divide-y divide-slate-100 text-xs">
                {overview.recentUsers.map((u) => (
                  <div key={u.id} className="py-2 flex items-center justify-between gap-2">
                    <div>
                      <div className="font-semibold text-slate-800">{u.fullName}</div>
                      <div className="text-slate-500">{u.email}</div>
                    </div>
                    <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-medium">
                      {u.role || u.userType}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-3">
            <h2 className="text-sm font-bold text-slate-900">Recent Application Activity</h2>
            {overview.recentActivity.length === 0 ? (
              <p className="text-xs text-slate-400">No recent activity.</p>
            ) : (
              <div className="divide-y divide-slate-100 text-xs">
                {overview.recentActivity.map((act) => (
                  <div key={act.id} className="py-2">
                    <div className="font-semibold text-slate-800">{act.title}</div>
                    {act.description && <div className="text-slate-500">{act.description}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Users & Roles Tab */}
      {activeTab === 'users' && overview && (
        <div className="space-y-4">
          <div className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={userSearch}
                onChange={(e) => setUserSearch(e.target.value)}
                placeholder="Search by name, email, or organisation..."
                className="w-full bg-white border border-slate-300 rounded-lg pl-9 pr-3 py-2 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
            <select
              value={userRoleFilter}
              onChange={(e) => setUserRoleFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs text-slate-700"
            >
              <option value="all">All Roles</option>
              <option value="manufacturer">Manufacturer</option>
              <option value="reviewer">Reviewer</option>
              <option value="admin">Admin</option>
            </select>
            <select
              value={userStatusFilter}
              onChange={(e) => setUserStatusFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs text-slate-700"
            >
              <option value="all">All Statuses</option>
              <option value="active">Active</option>
              <option value="suspended">Suspended</option>
            </select>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-semibold">
                <tr>
                  <th className="px-4 py-3">User</th>
                  <th className="px-4 py-3">Role</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3">Verification</th>
                  <th className="px-4 py-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredUsers.map((u) => {
                  const r = String(u.role || u.userType || '').toLowerCase();
                  const isTargetAdmin = r === 'admin';
                  const isSuspended = u.accountStatus === 'suspended';
                  const isSelf = u.id === currentUser?.id;
                  return (
                    <tr key={u.id} className="hover:bg-slate-50">
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-900">{u.fullName}</div>
                        <div className="text-slate-500">{u.email}</div>
                        {u.organisation && (
                          <div className="text-[11px] text-slate-400">{u.organisation}</div>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <span className="px-2 py-0.5 rounded bg-blue-50 text-blue-700 font-medium">
                          {u.role || u.userType}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`px-2 py-0.5 rounded font-medium ${
                            isSuspended
                              ? 'bg-rose-100 text-rose-800'
                              : 'bg-emerald-100 text-emerald-800'
                          }`}
                        >
                          {isSuspended ? 'Suspended' : 'Active'}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-600">
                        Email: {u.emailVerified === false ? 'Pending' : 'Verified'} · WA:{' '}
                        {u.whatsappVerified === false ? 'Pending' : 'Verified'}
                      </td>
                      <td className="px-4 py-3 text-right">
                        {!isSelf && !isTargetAdmin && (
                          <div className="inline-flex items-center gap-2">
                            <button
                              type="button"
                              onClick={() =>
                                setPendingAction({
                                  type: 'role',
                                  user: u,
                                  nextRole: r === 'reviewer' ? 'Manufacturer' : 'Reviewer',
                                })
                              }
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-slate-200 hover:bg-slate-100 text-slate-700 font-medium"
                            >
                              <Shield className="w-3 h-3" />
                              {r === 'reviewer' ? 'Revoke Reviewer' : 'Make Reviewer'}
                            </button>
                            {isSuspended ? (
                              <button
                                type="button"
                                onClick={() => setPendingAction({ type: 'reactivate', user: u })}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-700 text-white font-medium"
                              >
                                <UserCheck className="w-3 h-3" /> Reactivate
                              </button>
                            ) : (
                              <button
                                type="button"
                                onClick={() => setPendingAction({ type: 'suspend', user: u })}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-rose-600 hover:bg-rose-700 text-white font-medium"
                              >
                                <UserX className="w-3 h-3" /> Suspend
                              </button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Document Verification Tab */}
      {activeTab === 'documents' && overview && (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {(
              [
                { id: 'pending', label: 'Pending Review' },
                { id: 'rereview', label: 'Needs Re-review' },
                { id: 'verified', label: 'Verified' },
                { id: 'rejected', label: 'Rejected' },
                { id: 'all', label: 'All' },
              ] as const
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => setDocFilter(f.id)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium border ${
                  docFilter === f.id
                    ? 'bg-blue-50 border-blue-200 text-blue-700'
                    : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                {f.label}
              </button>
            ))}
          </div>

          {filteredDocs.length === 0 ? (
            <div className="bg-white border border-slate-200 rounded-xl p-8 text-center text-sm text-slate-500">
              No documents match the selected filter.
            </div>
          ) : (
            <div className="space-y-3">
              {filteredDocs.map((doc) => (
                <div
                  key={doc.id}
                  className="bg-white border border-slate-200 rounded-xl p-4 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm text-slate-900">
                        {doc.fileName || doc.name}
                      </span>
                      <span className="text-[11px] font-medium px-2 py-0.5 rounded bg-slate-100 text-slate-700">
                        {doc.status}
                      </span>
                      {doc.needsReReview && (
                        <span className="text-[11px] font-medium px-2 py-0.5 rounded bg-amber-100 text-amber-800">
                          Re-review needed
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-600">
                      App: <span className="font-medium">{doc.applicationId}</span> — {doc.productName}{' '}
                      {doc.standardCode ? `(${doc.standardCode})` : ''}
                    </p>
                    <p className="text-[11px] text-slate-400">
                      Owner: {doc.ownerName} ({doc.ownerEmail})
                    </p>
                  </div>

                  <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
                    <input
                      type="text"
                      placeholder="Reviewer notes (optional)"
                      value={notesByDoc[doc.id] || ''}
                      onChange={(e) =>
                        setNotesByDoc((prev) => ({ ...prev, [doc.id]: e.target.value }))
                      }
                      className="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={actionDocId === doc.id}
                        onClick={() => handleReviewDocument(doc.id, 'Verified')}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium disabled:opacity-50"
                      >
                        <FileCheck2 className="w-3.5 h-3.5" /> Verify
                      </button>
                      <button
                        type="button"
                        disabled={actionDocId === doc.id}
                        onClick={() => handleReviewDocument(doc.id, 'Resubmission Required')}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-xs font-medium disabled:opacity-50"
                      >
                        <RotateCcw className="w-3.5 h-3.5" /> Resubmit
                      </button>
                      <button
                        type="button"
                        disabled={actionDocId === doc.id}
                        onClick={() => handleReviewDocument(doc.id, 'Rejected')}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-medium disabled:opacity-50"
                      >
                        <XCircle className="w-3.5 h-3.5" /> Reject
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Applications Tab */}
      {activeTab === 'applications' && overview && (
        <div className="space-y-4">
          <div className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={appSearch}
                onChange={(e) => setAppSearch(e.target.value)}
                placeholder="Search by application ID, product, or owner email..."
                className="w-full bg-white border border-slate-300 rounded-lg pl-9 pr-3 py-2 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
            <select
              value={appStatusFilter}
              onChange={(e) => setAppStatusFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs text-slate-700"
            >
              <option value="all">All Statuses</option>
              {Object.keys(overview.summary.applicationsByStatus || {}).map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
            </select>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-semibold">
                <tr>
                  <th className="px-4 py-3">ID</th>
                  <th className="px-4 py-3">Product</th>
                  <th className="px-4 py-3">Standard</th>
                  <th className="px-4 py-3">Version</th>
                  <th className="px-4 py-3">Owner</th>
                  <th className="px-4 py-3">Readiness</th>
                  <th className="px-4 py-3">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredApps.map((app) => (
                  <tr key={app.id} className="hover:bg-slate-50">
                    <td className="px-4 py-3 font-mono text-slate-700">{app.id}</td>
                    <td className="px-4 py-3 font-medium text-slate-900">{app.productName}</td>
                    <td className="px-4 py-3 text-slate-600">{app.standardCode || '—'}</td>
                    <td className="px-4 py-3 text-slate-600">v{app.version || 1}</td>
                    <td className="px-4 py-3 text-slate-600">
                      {app.ownerName}
                      <div className="text-[11px] text-slate-400">{app.ownerEmail}</div>
                    </td>
                    <td className="px-4 py-3 text-slate-700 font-medium">{app.readinessScore}%</td>
                    <td className="px-4 py-3">
                      <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-medium">
                        {app.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Audit Logs Tab */}
      {activeTab === 'audit' && (
        <div className="space-y-4">
          {auditSummary && (
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
              <div className="bg-white border border-slate-200 rounded-xl p-3">
                <div className="text-slate-500">Total Events</div>
                <div className="text-lg font-bold text-slate-900">{auditSummary.totalEvents}</div>
              </div>
              <div className="bg-white border border-slate-200 rounded-xl p-3">
                <div className="text-slate-500">Success</div>
                <div className="text-lg font-bold text-emerald-700">{auditSummary.successCount}</div>
              </div>
              <div className="bg-white border border-slate-200 rounded-xl p-3">
                <div className="text-slate-500">Failures</div>
                <div className="text-lg font-bold text-rose-700">{auditSummary.failureCount}</div>
              </div>
              <div className="bg-white border border-slate-200 rounded-xl p-3">
                <div className="text-slate-500">Denied</div>
                <div className="text-lg font-bold text-amber-700">{auditSummary.deniedCount}</div>
              </div>
              <div className="bg-white border border-slate-200 rounded-xl p-3">
                <div className="text-slate-500">Active (24h / 7d)</div>
                <div className="text-lg font-bold text-slate-900">
                  {auditSummary.activeActors24h} / {auditSummary.activeActors7d}
                </div>
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5">
            <div className="relative lg:col-span-2">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={auditSearch}
                onChange={(e) => setAuditSearch(e.target.value)}
                placeholder="Search user, action, target..."
                className="w-full bg-white border border-slate-300 rounded-lg pl-9 pr-3 py-2 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
            <select
              value={auditRoleFilter}
              onChange={(e) => setAuditRoleFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-2.5 py-2 text-xs text-slate-700"
            >
              <option value="all">All Roles</option>
              <option value="manufacturer">Manufacturer</option>
              <option value="reviewer">Reviewer</option>
              <option value="admin">Admin</option>
              <option value="anonymous">Anonymous</option>
            </select>
            <select
              value={auditCategoryFilter}
              onChange={(e) => setAuditCategoryFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-2.5 py-2 text-xs text-slate-700"
            >
              <option value="all">All Categories</option>
              <option value="auth">Auth &amp; Security</option>
              <option value="application">Application</option>
              <option value="document">Document</option>
              <option value="reviewer">Reviewer</option>
              <option value="admin">Admin</option>
              <option value="privacy">Privacy</option>
            </select>
            <select
              value={auditResultFilter}
              onChange={(e) => setAuditResultFilter(e.target.value)}
              className="bg-white border border-slate-300 rounded-lg px-2.5 py-2 text-xs text-slate-700"
            >
              <option value="all">All Results</option>
              <option value="SUCCESS">SUCCESS</option>
              <option value="FAILURE">FAILURE</option>
              <option value="DENIED">DENIED</option>
            </select>
            <div className="flex gap-2">
              <Button type="button" variant="primary" size="sm" onClick={() => loadAuditPage(1)}>
                Apply
              </Button>
              <Button type="button" variant="secondary" size="sm" onClick={handleExportAuditCsv}>
                Export CSV
              </Button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600">
            <label className="flex items-center gap-1.5">
              <span>From:</span>
              <input
                type="date"
                value={auditDateFrom}
                onChange={(e) => setAuditDateFrom(e.target.value)}
                className="border border-slate-300 rounded px-2 py-1 text-xs"
              />
            </label>
            <label className="flex items-center gap-1.5">
              <span>To:</span>
              <input
                type="date"
                value={auditDateTo}
                onChange={(e) => setAuditDateTo(e.target.value)}
                className="border border-slate-300 rounded px-2 py-1 text-xs"
              />
            </label>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-semibold">
                <tr>
                  <th className="px-4 py-3">Timestamp</th>
                  <th className="px-4 py-3">User</th>
                  <th className="px-4 py-3">Role</th>
                  <th className="px-4 py-3">Category</th>
                  <th className="px-4 py-3">Action</th>
                  <th className="px-4 py-3">Target</th>
                  <th className="px-4 py-3">Result</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {auditLogs.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-6 text-center text-slate-400">
                      No audit log entries found.
                    </td>
                  </tr>
                ) : (
                  auditLogs.map((log) => (
                    <tr
                      key={log.id}
                      onClick={() => setSelectedAuditEvent(log)}
                      className="hover:bg-blue-50/40 cursor-pointer"
                    >
                      <td className="px-4 py-2.5 text-slate-500 whitespace-nowrap">
                        {new Date(log.timestamp).toLocaleString()}
                      </td>
                      <td className="px-4 py-2.5 text-slate-700">
                        {log.actorEmail || log.actorId}
                      </td>
                      <td className="px-4 py-2.5 text-slate-600">{log.actorRole}</td>
                      <td className="px-4 py-2.5 text-slate-600">{log.category || 'admin'}</td>
                      <td className="px-4 py-2.5 font-mono text-slate-800">{log.action}</td>
                      <td className="px-4 py-2.5 text-slate-600">
                        {log.targetType}:{log.targetId}
                      </td>
                      <td className="px-4 py-2.5">
                        <span
                          className={`px-2 py-0.5 rounded font-medium ${
                            (log.result || log.outcome).toUpperCase() === 'SUCCESS'
                              ? 'bg-emerald-100 text-emerald-800'
                              : (log.result || log.outcome).toUpperCase() === 'DENIED'
                              ? 'bg-amber-100 text-amber-800'
                              : 'bg-rose-100 text-rose-800'
                          }`}
                        >
                          {(log.result || log.outcome).toUpperCase()}
                        </span>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between text-xs text-slate-600">
            <span>
              Page {auditPage} of {auditTotalPages} ({auditTotal} matching events)
            </span>
            <div className="flex gap-2">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={auditPage <= 1}
                onClick={() => loadAuditPage(auditPage - 1)}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={auditPage >= auditTotalPages}
                onClick={() => loadAuditPage(auditPage + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* System & Cache Tab */}
      {activeTab === 'system' && overview && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Database className="w-5 h-5 text-blue-600" />
                <div>
                  <h2 className="text-sm font-bold text-slate-900">Backend TTL Cache</h2>
                  <p className="text-[11px] text-slate-500">Status: {overview.cache.status || 'active'}</p>
                </div>
              </div>
              <Button
                variant="secondary"
                onClick={() =>
                  setPendingCacheClear({
                    scope: 'backend',
                    namespace: 'all',
                    label: 'all eligible backend reference caches',
                  })
                }
              >
                <Trash2 className="w-3.5 h-3.5 mr-1.5" /> Clear All
              </Button>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 text-xs">
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Cached Entries</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.cache.entries} / {overview.cache.maxEntries}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Hit Rate</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.cache.hitRatePercent}%
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Evictions</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.cache.evictions}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Approx. Memory</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.cache.approxBytes ? `${Math.round(overview.cache.approxBytes / 1024)} KB` : '0 KB'}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200 col-span-2">
                <div className="text-slate-500">Hits / Misses</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.cache.hits} / {overview.cache.misses}
                </div>
              </div>
            </div>

            {overview.cache.ttlConfigSeconds && (
              <div className="text-xs text-slate-600">
                <div className="font-semibold mb-1.5">Configured TTLs</div>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(overview.cache.ttlConfigSeconds).map(([ns, sec]) => (
                    <span key={ns} className="px-2 py-1 rounded bg-blue-50 text-blue-700 font-medium">
                      {ns}: {sec}s
                    </span>
                  ))}
                </div>
              </div>
            )}

            <div className="text-xs text-slate-600 space-y-2">
              <div className="font-semibold">Controlled Cache Actions</div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() =>
                    setPendingCacheClear({
                      scope: 'backend',
                      namespace: 'bis_search',
                      label: 'BIS standards catalogue cache (bis_search)',
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-rose-50 hover:text-rose-700 text-slate-700 font-medium"
                >
                  Clear BIS Catalogue Cache
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setPendingCacheClear({
                      scope: 'backend',
                      namespace: 'autocomplete',
                      label: 'product autocomplete cache (autocomplete)',
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-rose-50 hover:text-rose-700 text-slate-700 font-medium"
                >
                  Clear Autocomplete Cache
                </button>
                {Object.entries(overview.cache.namespaces).map(([ns, count]) => (
                  <button
                    key={ns}
                    type="button"
                    onClick={() =>
                      setPendingCacheClear({
                        scope: 'backend',
                        namespace: ns,
                        label: `${ns} cache (${count} entries)`,
                      })
                    }
                    className="px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-rose-50 hover:text-rose-700 text-slate-700 font-medium"
                  >
                    {ns}: {count} ×
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-5 space-y-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Activity className="w-5 h-5 text-emerald-600" />
                <h2 className="text-sm font-bold text-slate-900">System &amp; Frontend Cache</h2>
              </div>
              <Button
                variant="secondary"
                onClick={() =>
                  setPendingCacheClear({
                    scope: 'frontend',
                    label: 'frontend session TTL cache',
                  })
                }
              >
                <Trash2 className="w-3.5 h-3.5 mr-1.5" /> Clear Frontend
              </Button>
            </div>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Storage &amp; Uploads</div>
                <div className="text-sm font-bold text-slate-900 mt-1">
                  {overview.systemHealth.storageJsonExists && overview.systemHealth.uploadsDirExists
                    ? 'Healthy'
                    : 'Degraded'}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Active Sessions</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.systemHealth.activeSessions}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">API Errors (4xx / 5xx)</div>
                <div className="text-lg font-bold text-slate-900">
                  {overview.systemHealth.api4xxCount} / {overview.systemHealth.api5xxCount}
                </div>
              </div>
              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200">
                <div className="text-slate-500">Frontend Cache</div>
                <div className="text-lg font-bold text-slate-900">
                  {frontendCacheStats.entries} entries
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Audit Event Details Modal */}
      {selectedAuditEvent && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 bg-slate-900/40 flex items-center justify-center p-4"
        >
          <div className="bg-white rounded-xl border border-slate-200 max-w-lg w-full p-6 space-y-3 shadow-lg text-xs">
            <h3 className="text-base font-bold text-slate-900">Audit Event Details</h3>
            <div className="grid grid-cols-2 gap-2 text-slate-600">
              <div><span className="font-semibold">Event ID:</span> {selectedAuditEvent.id}</div>
              <div><span className="font-semibold">Result:</span> {selectedAuditEvent.result || selectedAuditEvent.outcome}</div>
              <div><span className="font-semibold">Actor:</span> {selectedAuditEvent.actorEmail || selectedAuditEvent.actorId}</div>
              <div><span className="font-semibold">Role:</span> {selectedAuditEvent.actorRole}</div>
              <div><span className="font-semibold">Action:</span> {selectedAuditEvent.action}</div>
              <div><span className="font-semibold">Target:</span> {selectedAuditEvent.targetType}:{selectedAuditEvent.targetId}</div>
              <div><span className="font-semibold">Correlation ID:</span> {selectedAuditEvent.correlationId || '—'}</div>
              <div><span className="font-semibold">Sanitised IP:</span> {selectedAuditEvent.ipAddress || '—'}</div>
            </div>
            <div>
              <div className="font-semibold text-slate-700 mb-1">Sanitised Metadata</div>
              <pre className="bg-slate-50 border border-slate-200 rounded-lg p-2.5 overflow-x-auto text-[11px] text-slate-700">
                {JSON.stringify(selectedAuditEvent.details || {}, null, 2)}
              </pre>
            </div>
            {selectedAuditEvent.eventHash && (
              <div className="text-[11px] text-slate-400 break-all">
                Chain Hash: {selectedAuditEvent.eventHash}
              </div>
            )}
            <div className="flex justify-end pt-2">
              <Button variant="secondary" onClick={() => setSelectedAuditEvent(null)}>
                Close
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Dialog: Cache Clear */}
      {pendingCacheClear && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 bg-slate-900/40 flex items-center justify-center p-4"
        >
          <div className="bg-white rounded-xl border border-slate-200 max-w-md w-full p-6 space-y-4 shadow-lg">
            <h3 className="text-base font-bold text-slate-900">Confirm Cache Clear</h3>
            <p className="text-xs text-slate-600">
              Clear <span className="font-semibold">{pendingCacheClear.label}</span>? Subsequent requests will recompute fresh data from storage.
            </p>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="secondary" onClick={() => setPendingCacheClear(null)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                onClick={async () => {
                  const target = pendingCacheClear;
                  setPendingCacheClear(null);
                  if (target.scope === 'frontend') {
                    handleClearFrontendCache();
                  } else {
                    await handleClearBackendCache(target.namespace);
                  }
                }}
              >
                Confirm Clear
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Dialog */}
      {pendingAction && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 bg-slate-900/40 flex items-center justify-center p-4"
        >
          <div className="bg-white rounded-xl border border-slate-200 max-w-md w-full p-6 space-y-4 shadow-lg">
            <h3 className="text-base font-bold text-slate-900">
              {pendingAction.type === 'suspend'
                ? 'Suspend User Account'
                : pendingAction.type === 'reactivate'
                ? 'Reactivate User Account'
                : `Change Role to ${pendingAction.nextRole}`}
            </h3>
            <p className="text-xs text-slate-600">
              Target account: <span className="font-semibold">{pendingAction.user.email}</span>
              {pendingAction.type === 'suspend' &&
                '. All active sessions for this user will be immediately revoked.'}
            </p>
            {pendingAction.type === 'suspend' && (
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Suspension Reason
                </label>
                <input
                  type="text"
                  value={suspendReason}
                  onChange={(e) => setSuspendReason(e.target.value)}
                  placeholder="Optional reason for audit log..."
                  className="w-full border border-slate-300 rounded-lg px-3 py-2 text-xs text-slate-800"
                />
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <Button
                variant="secondary"
                onClick={() => {
                  setPendingAction(null);
                  setSuspendReason('');
                }}
              >
                Cancel
              </Button>
              <Button
                variant="primary"
                isLoading={confirmBusy}
                onClick={handleConfirmUserAction}
              >
                Confirm
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

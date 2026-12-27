import React, { useEffect, useState } from 'react';
import { Search, UserX, UserCheck, ShieldOff } from 'lucide-react';
import { adminApi } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const UserManagement: React.FC = () => {
  const [users, setUsers] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [search, setSearch] = useState('');
  const [roleFilter, setRoleFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [originFilter, setOriginFilter] = useState('all');
  const [verifiedFilter, setVerifiedFilter] = useState('all');
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [selectedUser, setSelectedUser] = useState<any | null>(null);

  const loadUsers = async (targetPage = page) => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getUsers({
        search: search || undefined,
        role: roleFilter !== 'all' ? roleFilter : undefined,
        status: statusFilter !== 'all' ? statusFilter : undefined,
        origin: originFilter !== 'all' ? originFilter : undefined,
        verified: verifiedFilter !== 'all' ? verifiedFilter : undefined,
        page: targetPage,
        page_size: 20,
      });
      setUsers(res.users);
      setPage(res.page);
      setTotalPages(res.totalPages);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadUsers(1);
  }, []);

  const handleSuspend = async (uid: string) => {
    const reason = window.prompt('Enter suspension reason (required):');
    if (!reason || reason.trim().length < 3) return;
    setError(null);
    try {
      await adminApi.suspendUser(uid, reason.trim());
      setMsg('User suspended and active sessions revoked.');
      await loadUsers();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleReactivate = async (uid: string) => {
    setError(null);
    try {
      await adminApi.reactivateUser(uid);
      setMsg('User reactivated.');
      await loadUsers();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleRevokeSessions = async (uid: string) => {
    setError(null);
    try {
      const res = await adminApi.revokeUserSessions(uid);
      setMsg(`Revoked ${res.revokedSessions} active session(s).`);
      await loadUsers();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="Users & Manufacturers"
        description="Manage Indian and foreign manufacturer accounts, verification status, and active sessions."
      />

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">{msg}</div>}
      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      <div className="bg-white rounded-xl border border-slate-200 p-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5 text-xs">
        <input type="text" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search name, email, org" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Roles</option>
          <option value="manufacturer">Manufacturer</option>
          <option value="reviewer">Reviewer</option>
          <option value="admin">Admin</option>
          <option value="security_admin">Security Admin</option>
        </select>
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Statuses</option>
          <option value="active">Active</option>
          <option value="suspended">Suspended</option>
        </select>
        <select value={originFilter} onChange={(e) => setOriginFilter(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Origins</option>
          <option value="indian">Indian</option>
          <option value="foreign">Foreign</option>
        </select>
        <select value={verifiedFilter} onChange={(e) => setVerifiedFilter(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="all">All Verification</option>
          <option value="verified">Verified</option>
          <option value="unverified">Unverified</option>
        </select>
        <Button size="sm" variant="primary" onClick={() => loadUsers(1)} icon={<Search className="w-3.5 h-3.5" />}>
          Filter
        </Button>
      </div>

      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-xs text-slate-500">Loading users...</div>
        ) : users.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500">No users match the selected filters.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-slate-600">
              <thead className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold uppercase text-slate-700">
                <tr>
                  <th className="px-4 py-3">User / Organisation</th>
                  <th className="px-4 py-3">Role</th>
                  <th className="px-4 py-3">Origin / Country</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3">Apps / Sessions</th>
                  <th className="px-4 py-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {users.map((u) => (
                  <tr key={u.id} className="hover:bg-slate-50">
                    <td className="px-4 py-3">
                      <button type="button" onClick={async () => setSelectedUser(await adminApi.getUserDetail(u.id))} className="text-left hover:underline font-semibold text-slate-900 block">
                        {u.fullName}
                      </button>
                      <span className="text-slate-500">{u.email} • {u.organisation || 'N/A'}</span>
                    </td>
                    <td className="px-4 py-3">{u.userType}</td>
                    <td className="px-4 py-3">{u.country} ({u.isForeignManufacturer ? 'Foreign' : 'Indian'})</td>
                    <td className="px-4 py-3 font-semibold">{u.accountStatus || 'active'}</td>
                    <td className="px-4 py-3">{u.applicationCount} apps / {u.activeSessions} sess</td>
                    <td className="px-4 py-3 text-right space-x-1">
                      <Button size="sm" variant="outline" onClick={() => handleRevokeSessions(u.id)} icon={<ShieldOff className="w-3 h-3" />}>
                        Revoke
                      </Button>
                      {u.accountStatus === 'suspended' ? (
                        <Button size="sm" variant="outline" onClick={() => handleReactivate(u.id)} icon={<UserCheck className="w-3 h-3" />}>
                          Reactivate
                        </Button>
                      ) : (
                        <Button size="sm" variant="outline" onClick={() => handleSuspend(u.id)} icon={<UserX className="w-3 h-3" />}>
                          Suspend
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="px-4 py-3 border-t border-slate-100 flex justify-between items-center text-xs text-slate-500">
          <span>Page {page} of {totalPages}</span>
          <div className="space-x-2">
            <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => loadUsers(page - 1)}>Prev</Button>
            <Button size="sm" variant="outline" disabled={page >= totalPages} onClick={() => loadUsers(page + 1)}>Next</Button>
          </div>
        </div>
      </div>

      {selectedUser && (
        <div className="bg-white rounded-xl border border-slate-200 p-5 text-xs space-y-2">
          <div className="flex justify-between items-center">
            <h3 className="font-semibold text-slate-900">User Detail: {selectedUser.user.fullName}</h3>
            <Button size="sm" variant="outline" onClick={() => setSelectedUser(null)}>Close</Button>
          </div>
          <p className="text-slate-600">ID: {selectedUser.user.id} • Role: {selectedUser.canonicalRole} • Applications: {selectedUser.applications.length}</p>
        </div>
      )}
    </div>
  );
};

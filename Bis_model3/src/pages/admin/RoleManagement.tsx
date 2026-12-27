import React, { useEffect, useState } from 'react';
import { Shield } from 'lucide-react';
import { adminApi } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const RoleManagement: React.FC = () => {
  const [roles, setRoles] = useState<any[]>([]);
  const [permissions, setPermissions] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [targetUserId, setTargetUserId] = useState('');
  const [targetRole, setTargetRole] = useState('reviewer');
  const [reason, setReason] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [rRes, pRes] = await Promise.all([adminApi.getRoles(), adminApi.getPermissions()]);
      setRoles(rRes.roles);
      setPermissions(pRes.permissions);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleAssignRole = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setMsg(null);
    if (!window.confirm(`Confirm changing user ${targetUserId} to role '${targetRole}'? Active sessions will be revoked.`)) {
      return;
    }
    try {
      await adminApi.assignGranularRole(targetUserId.trim(), targetRole, reason.trim(), true);
      setTargetUserId('');
      setReason('');
      setMsg('Role updated and affected user sessions revoked.');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="Roles & Permissions"
        description="Inspect platform permission boundaries and manage authorised role assignments."
      />

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">{msg}</div>}
      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      <form onSubmit={handleAssignRole} className="bg-white rounded-xl border border-slate-200 p-4 grid grid-cols-1 sm:grid-cols-4 gap-2.5 text-xs">
        <input required value={targetUserId} onChange={(e) => setTargetUserId(e.target.value)} placeholder="User ID (e.g. usr-...)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <select value={targetRole} onChange={(e) => setTargetRole(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="manufacturer">Manufacturer</option>
          <option value="reviewer">Reviewer</option>
          <option value="admin">Admin</option>
          <option value="security_admin">Security Administrator</option>
          <option value="super_admin">Super Administrator</option>
        </select>
        <input required minLength={5} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason for change (min 5 chars)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <Button type="submit" size="sm" variant="primary" icon={<Shield className="w-3.5 h-3.5" />}>
          Assign Role
        </Button>
      </form>

      {loading ? (
        <div className="p-6 bg-white rounded-xl border border-slate-200 text-xs text-slate-500">Loading role matrix...</div>
      ) : (
        <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
          <table className="w-full text-left text-xs text-slate-600">
            <thead className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold uppercase text-slate-700">
              <tr>
                <th className="px-4 py-3">Permission</th>
                {roles.map((r) => (
                  <th key={r.role} className="px-3 py-3 text-center">
                    {r.label} ({r.userCount})
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {permissions.map((p) => (
                <tr key={p.id}>
                  <td className="px-4 py-2.5">
                    <span className="font-semibold text-slate-800 block">{p.id}</span>
                    <span className="text-[11px] text-slate-500">{p.description}</span>
                  </td>
                  {roles.map((r) => (
                    <td key={r.role} className="px-3 py-2.5 text-center font-semibold">
                      {r.permissions.includes(p.id) ? (
                        <span className="text-emerald-700">Yes</span>
                      ) : (
                        <span className="text-slate-300">—</span>
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

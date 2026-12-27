import React, { useEffect, useState } from 'react';
import { UserCheck, Trash2, Plus } from 'lucide-react';
import { adminApi } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const ReviewerManagement: React.FC = () => {
  const [reviewers, setReviewers] = useState<any[]>([]);
  const [assignments, setAssignments] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [reviewerId, setReviewerId] = useState('');
  const [applicationId, setApplicationId] = useState('');
  const [note, setNote] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getReviewers();
      setReviewers(res.reviewers);
      setAssignments(res.assignments);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleAssign = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setMsg(null);
    try {
      await adminApi.createAssignment(reviewerId.trim(), applicationId.trim(), note.trim() || undefined);
      setApplicationId('');
      setNote('');
      setMsg('Application assigned to reviewer.');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleRemove = async (id: string) => {
    setError(null);
    try {
      await adminApi.removeAssignment(id);
      setMsg('Assignment removed.');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="Reviewer Management & Assignments"
        description="Manage reviewer workload and authorise application review assignments."
      />

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">{msg}</div>}
      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      <form onSubmit={handleAssign} className="bg-white rounded-xl border border-slate-200 p-4 grid grid-cols-1 sm:grid-cols-4 gap-2.5 text-xs">
        <select required value={reviewerId} onChange={(e) => setReviewerId(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5">
          <option value="">Select Reviewer...</option>
          {reviewers.map((r) => (
            <option key={r.id} value={r.id}>{r.fullName} ({r.accountStatus || 'active'})</option>
          ))}
        </select>
        <input required value={applicationId} onChange={(e) => setApplicationId(e.target.value)} placeholder="Application ID (e.g. APP-...)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Assignment note (optional)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <Button type="submit" size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />}>
          Assign Application
        </Button>
      </form>

      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-6 text-xs text-slate-500">Loading reviewers...</div>
        ) : reviewers.length === 0 ? (
          <div className="p-6 text-xs text-slate-500">No reviewers registered.</div>
        ) : (
          <table className="w-full text-left text-xs text-slate-600">
            <thead className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold uppercase text-slate-700">
              <tr>
                <th className="px-4 py-3">Reviewer</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Active Assignments</th>
                <th className="px-4 py-3">Completed Reviews</th>
                <th className="px-4 py-3">Pending Reviews</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {reviewers.map((r) => (
                <tr key={r.id}>
                  <td className="px-4 py-3 font-semibold text-slate-900">{r.fullName} <span className="font-normal text-slate-500">({r.email})</span></td>
                  <td className="px-4 py-3">{r.accountStatus || 'active'}</td>
                  <td className="px-4 py-3">{r.activeAssignments}</td>
                  <td className="px-4 py-3">{r.completedReviews}</td>
                  <td className="px-4 py-3">{r.pendingReviews}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2 text-xs">
        <h3 className="font-semibold text-slate-900 flex items-center gap-1.5">
          <UserCheck className="w-4 h-4 text-blue-600" /> Active &amp; Historical Assignments ({assignments.length})
        </h3>
        {assignments.length === 0 ? (
          <p className="text-slate-500">No assignments recorded yet.</p>
        ) : (
          <div className="divide-y divide-slate-100">
            {assignments.map((a) => (
              <div key={a.id} className="py-2 flex items-center justify-between gap-2">
                <div>
                  <span className="font-semibold text-slate-800">{a.applicationId}</span> → <span>{a.reviewerId}</span>{' '}
                  <span className="text-slate-400">({a.status})</span>
                </div>
                {a.status === 'active' && (
                  <Button size="sm" variant="outline" onClick={() => handleRemove(a.id)} icon={<Trash2 className="w-3 h-3" />}>
                    Remove
                  </Button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

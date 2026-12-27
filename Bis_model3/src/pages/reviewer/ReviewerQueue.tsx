import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { RefreshCw, AlertCircle, FileCheck2, ArrowRight } from 'lucide-react';
import { reviewerApi, ReviewerQueueItem } from '../../services/reviewerApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

const FILTER_TABS = [
  { key: 'all', label: 'All Assigned' },
  { key: 'pending_review', label: 'Pending Review' },
  { key: 'in_progress', label: 'In Progress' },
  { key: 'changes_requested', label: 'Changes Requested' },
  { key: 'review_completed', label: 'Completed' },
];

function badgeClass(status: string): string {
  const s = status.toLowerCase();
  if (s.includes('completed')) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (s.includes('changes')) return 'bg-rose-50 text-rose-700 border-rose-200';
  if (s.includes('progress')) return 'bg-blue-50 text-blue-700 border-blue-200';
  return 'bg-amber-50 text-amber-700 border-amber-200';
}

export const ReviewerQueue: React.FC = () => {
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState('all');
  const [items, setItems] = useState<ReviewerQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = async (filter = statusFilter) => {
    setLoading(true);
    setError(null);
    try {
      const res = await reviewerApi.getReviewQueue(filter);
      setItems(res.applications || []);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load(statusFilter);
  }, [statusFilter]);

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between gap-3">
        <PageHeader
          title="My Review Queue"
          description="Inspect BIS compliance applications assigned to you and review submitted documents."
        />
        <Button size="sm" variant="outline" onClick={() => load(statusFilter)} icon={<RefreshCw className="w-3.5 h-3.5" />}>
          Refresh
        </Button>
      </div>

      <div className="flex flex-wrap gap-2">
        {FILTER_TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setStatusFilter(t.key)}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
              statusFilter === t.key
                ? 'bg-blue-600 text-white border-blue-600'
                : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="bg-white rounded-xl border border-slate-200 overflow-x-auto">
        {loading ? (
          <div className="p-8 text-xs text-slate-500">Loading assigned applications...</div>
        ) : items.length === 0 ? (
          <div className="p-10 text-center space-y-2">
            <FileCheck2 className="w-8 h-8 text-slate-300 mx-auto" />
            <p className="text-sm font-medium text-slate-700">No applications assigned in this queue</p>
            <p className="text-xs text-slate-500">
              Assigned manufacturer applications will appear here once allocated by an Administrator.
            </p>
          </div>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-slate-500 uppercase tracking-wider border-b border-slate-200">
              <tr>
                <th className="px-4 py-3">Application</th>
                <th className="px-4 py-3">Manufacturer</th>
                <th className="px-4 py-3">Product &amp; Type</th>
                <th className="px-4 py-3">Submitted / Assigned</th>
                <th className="px-4 py-3">Documents</th>
                <th className="px-4 py-3">Review Status</th>
                <th className="px-4 py-3 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item) => (
                <tr key={item.applicationId} className="hover:bg-slate-50">
                  <td className="px-4 py-3 font-semibold text-slate-900">{item.applicationId}</td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-slate-800">{item.manufacturerName}</div>
                    {item.manufacturerEmail && <div className="text-[11px] text-slate-500">{item.manufacturerEmail}</div>}
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-slate-800">{item.productName}</div>
                    <div className="text-[11px] text-slate-500">{item.applicationType}</div>
                  </td>
                  <td className="px-4 py-3 text-slate-600">
                    <div>Sub: {item.submittedAt ? new Date(item.submittedAt).toLocaleDateString() : '—'}</div>
                    <div className="text-[11px] text-slate-400">
                      Asg: {item.assignedAt ? new Date(item.assignedAt).toLocaleDateString() : '—'}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-slate-700">
                    <div>{item.submittedDocumentsCount} submitted</div>
                    <div className="text-[11px] text-amber-700">{item.pendingReviewsCount} pending review</div>
                  </td>
                  <td className="px-4 py-3">
                    <span className={`inline-flex px-2 py-0.5 rounded-full border text-[11px] font-medium ${badgeClass(item.reviewStatus)}`}>
                      {item.reviewStatus}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Button
                      size="sm"
                      onClick={() => navigate(`/reviewer/applications/${encodeURIComponent(item.applicationId)}`)}
                      icon={<ArrowRight className="w-3.5 h-3.5" />}
                    >
                      Open Review
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};

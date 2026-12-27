import React, { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ArrowLeft,
  CheckCircle2,
  XCircle,
  RotateCcw,
  Download,
  Eye,
  AlertCircle,
  History,
} from 'lucide-react';
import {
  reviewerApi,
  ReviewerApplicationDetail,
  ReviewerDocumentItem,
} from '../../services/reviewerApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

function docStatusBadge(status: string): string {
  if (status === 'Verified') return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (status === 'Rejected') return 'bg-rose-50 text-rose-700 border-rose-200';
  if (status === 'Resubmission Required') return 'bg-amber-50 text-amber-800 border-amber-200';
  if (status === 'Replaced') return 'bg-slate-100 text-slate-500 border-slate-200';
  return 'bg-blue-50 text-blue-700 border-blue-200';
}

export const ReviewerApplicationDetail: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();

  const [detail, setDetail] = useState<ReviewerApplicationDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const [previewDoc, setPreviewDoc] = useState<{ doc: ReviewerDocumentItem; url: string; contentType: string } | null>(null);
  const [decisionModal, setDecisionModal] = useState<{
    doc: ReviewerDocumentItem;
    decision: 'accept' | 'reject' | 'request_correction';
  } | null>(null);
  const [remarks, setRemarks] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const load = async () => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const res = await reviewerApi.getApplicationDetail(id);
      setDetail(res);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    return () => {
      if (previewDoc?.url) URL.revokeObjectURL(previewDoc.url);
    };
  }, [id]);

  const handleDownload = async (doc: ReviewerDocumentItem) => {
    setError(null);
    try {
      const { blob } = await reviewerApi.fetchDocumentBlob(doc.id, false);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = doc.fileName || `${doc.id}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handlePreview = async (doc: ReviewerDocumentItem) => {
    setError(null);
    try {
      if (previewDoc?.url) URL.revokeObjectURL(previewDoc.url);
      const { blob, contentType } = await reviewerApi.fetchDocumentBlob(doc.id, true);
      const url = URL.createObjectURL(blob);
      setPreviewDoc({ doc, url, contentType });
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  const handleSubmitDecision = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!decisionModal) return;
    setSubmitting(true);
    setError(null);
    setBanner(null);
    try {
      await reviewerApi.submitDocumentDecision(decisionModal.doc.id, decisionModal.decision, remarks.trim() || undefined);
      setBanner(`Document ${decisionModal.doc.fileName} updated (${decisionModal.decision.replace('_', ' ')}).`);
      setDecisionModal(null);
      setRemarks('');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return <div className="p-8 text-xs text-slate-500">Loading application for review...</div>;
  }

  if (error && !detail) {
    return (
      <div className="space-y-4">
        <Button size="sm" variant="outline" onClick={() => navigate('/reviewer')} icon={<ArrowLeft className="w-3.5 h-3.5" />}>
          Back to Review Queue
        </Button>
        <div role="alert" className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      </div>
    );
  }

  if (!detail) return null;
  const { application, manufacturer, documents } = detail;

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Button size="sm" variant="outline" onClick={() => navigate('/reviewer')} icon={<ArrowLeft className="w-3.5 h-3.5" />}>
            Queue
          </Button>
          <PageHeader
            title={`Review: ${application.id} — ${application.productName}`}
            description={`Review status: ${application.reviewStatus} • Application status: ${application.status}`}
          />
        </div>
      </div>

      {banner && (
        <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{banner}</span>
        </div>
      )}

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
        <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-1.5">
          <h3 className="font-semibold text-slate-900">Manufacturer Information</h3>
          <p className="text-slate-700">{manufacturer.organisation || manufacturer.fullName}</p>
          <p className="text-slate-500">{manufacturer.email}</p>
          <p className="text-slate-500">Origin: {manufacturer.countryOfOrigin || application.countryOfOrigin || '—'}</p>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-1.5">
          <h3 className="font-semibold text-slate-900">Product &amp; BIS Standard</h3>
          <p className="text-slate-700">{application.productName} ({application.productCategory || 'General'})</p>
          <p className="text-slate-500">Standard: {application.applicableStandard || application.standardCode || 'Pending evaluation'}</p>
          <p className="text-slate-500">Scheme: {application.scheme || application.certificationScheme || 'BIS Certification'}</p>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-1.5">
          <h3 className="font-semibold text-slate-900">Review Progress</h3>
          <p className="text-slate-700">Submitted Docs: {application.submittedDocumentsCount}</p>
          <p className="text-amber-700">Pending Review: {application.pendingReviewsCount}</p>
          <p className="text-emerald-700">Verified: {application.verifiedDocumentsCount}</p>
        </div>
      </div>

      <div className="bg-white rounded-xl border border-slate-200 overflow-x-auto">
        <div className="px-4 py-3 border-b border-slate-200">
          <h2 className="text-sm font-semibold text-slate-900">Submitted Documents</h2>
        </div>
        {documents.length === 0 ? (
          <div className="p-8 text-xs text-slate-500">No documents have been submitted for this application yet.</div>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-slate-500 uppercase tracking-wider border-b border-slate-200">
              <tr>
                <th className="px-4 py-3">Document</th>
                <th className="px-4 py-3">Category</th>
                <th className="px-4 py-3">Version / Uploaded</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Remarks / History</th>
                <th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {documents.map((doc) => {
                const isReplaced = doc.status === 'Replaced';
                return (
                  <tr key={doc.id} className="hover:bg-slate-50 align-top">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-slate-900">{doc.fileName}</div>
                      <div className="text-[11px] text-slate-400">{doc.id}</div>
                    </td>
                    <td className="px-4 py-3 text-slate-700">{doc.category}</td>
                    <td className="px-4 py-3 text-slate-600">
                      <div>v{doc.version}</div>
                      <div className="text-[11px] text-slate-400">
                        {doc.uploadedAt ? new Date(doc.uploadedAt).toLocaleDateString() : '—'}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <span className={`inline-flex px-2 py-0.5 rounded-full border text-[11px] font-medium ${docStatusBadge(doc.status)}`}>
                        {doc.status}
                      </span>
                    </td>
                    <td className="px-4 py-3 max-w-xs">
                      <div className="text-slate-700">{doc.verificationNote || '—'}</div>
                      {doc.reviewHistory && doc.reviewHistory.length > 0 && (
                        <div className="mt-1.5 space-y-1 border-t border-slate-100 pt-1">
                          {doc.reviewHistory.map((h) => (
                            <div key={h.id} className="text-[11px] text-slate-500 flex items-start gap-1">
                              <History className="w-3 h-3 mt-0.5 shrink-0" />
                              <span>
                                <strong>{h.decision}</strong> by {h.reviewerName} ({new Date(h.timestamp).toLocaleDateString()}): {h.remarks || 'No remarks'}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex flex-wrap justify-end gap-1.5">
                        <Button size="sm" variant="outline" disabled={!doc.fileAvailable} onClick={() => handlePreview(doc)} icon={<Eye className="w-3 h-3" />}>
                          Preview
                        </Button>
                        <Button size="sm" variant="outline" disabled={!doc.fileAvailable} onClick={() => handleDownload(doc)} icon={<Download className="w-3 h-3" />}>
                          Download
                        </Button>
                        {!isReplaced && (
                          <>
                            <Button
                              size="sm"
                              onClick={() => { setRemarks(''); setDecisionModal({ doc, decision: 'accept' }); }}
                              icon={<CheckCircle2 className="w-3 h-3" />}
                            >
                              Accept
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => { setRemarks(''); setDecisionModal({ doc, decision: 'request_correction' }); }}
                              icon={<RotateCcw className="w-3 h-3" />}
                            >
                              Request Correction
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => { setRemarks(''); setDecisionModal({ doc, decision: 'reject' }); }}
                              icon={<XCircle className="w-3 h-3" />}
                            >
                              Reject
                            </Button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {previewDoc && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4">
          <div className="bg-white rounded-xl border border-slate-200 w-full max-w-4xl h-[80vh] flex flex-col overflow-hidden">
            <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
              <span className="text-sm font-semibold text-slate-900">Preview: {previewDoc.doc.fileName}</span>
              <Button size="sm" variant="outline" onClick={() => { URL.revokeObjectURL(previewDoc.url); setPreviewDoc(null); }}>
                Close
              </Button>
            </div>
            <div className="flex-1 bg-slate-100">
              {previewDoc.contentType.startsWith('image/') ? (
                <img src={previewDoc.url} alt={previewDoc.doc.fileName} className="w-full h-full object-contain" />
              ) : (
                <iframe title={previewDoc.doc.fileName} src={previewDoc.url} className="w-full h-full border-0" />
              )}
            </div>
          </div>
        </div>
      )}

      {decisionModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <form onSubmit={handleSubmitDecision} className="bg-white rounded-xl border border-slate-200 max-w-md w-full p-5 space-y-4">
            <h3 className="text-sm font-semibold text-slate-900">
              {decisionModal.decision === 'accept'
                ? 'Accept Document'
                : decisionModal.decision === 'reject'
                ? 'Reject Document'
                : 'Request Document Correction'}
            </h3>
            <p className="text-xs text-slate-600">
              Document: <strong>{decisionModal.doc.fileName}</strong>
            </p>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                Reviewer Remarks {decisionModal.decision === 'accept' ? '(optional)' : '(required, min 5 characters)'}
              </label>
              <textarea
                rows={3}
                required={decisionModal.decision !== 'accept'}
                minLength={decisionModal.decision !== 'accept' ? 5 : undefined}
                value={remarks}
                onChange={(e) => setRemarks(e.target.value)}
                placeholder="Enter review findings or correction instructions..."
                className="w-full border border-slate-300 rounded-lg p-2.5 text-xs"
              />
            </div>
            <div className="flex justify-end gap-2">
              <Button type="button" size="sm" variant="outline" onClick={() => setDecisionModal(null)}>
                Cancel
              </Button>
              <Button type="submit" size="sm" isLoading={submitting}>
                Confirm Decision
              </Button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};

import React, { useState, useEffect } from 'react';
import { useParams, Link } from 'react-router-dom';
import {
  FileText,
  CheckSquare,
  FolderOpen,
  Bot,
  Clock,
  ArrowLeft,
  Upload,
  ShieldCheck,
  Pencil,
  History,
  RefreshCw,
  AlertTriangle,
  CheckCircle2,
} from 'lucide-react';
import { applicationApi } from '../services/applicationApi';
import { documentApi } from '../services/documentApi';
import { handleApiError } from '../services/api';
import {
  Application,
  ApplicationRequirement,
  ApplicationActivity,
  ApplicationRevision,
  ApplicationResearchRecord,
} from '../types/application';
import { BIS_STANDARDS_CATALOG } from '../utils/bisMatcher';
import { DocumentItem } from '../types/document';
import { PageHeader } from '../components/layout/PageHeader';
import { Badge } from '../components/common/Badge';
import { Button } from '../components/common/Button';
import { ProgressBar } from '../components/common/ProgressBar';
import { ApplicationStatus } from '../components/applications/ApplicationStatus';
import { ApplicationTimeline } from '../components/applications/ApplicationTimeline';
import { RequirementChecklist } from '../components/applications/RequirementChecklist';

import { DocumentTable } from '../components/documents/DocumentTable';

import { DocumentUpload } from '../components/documents/DocumentUpload';
import { Modal } from '../components/common/Modal';
import { AIChat } from '../components/ai/AIChat';
import { Loading } from '../components/common/Loading';
import { EmptyState } from '../components/common/EmptyState';

export const ApplicationDetails: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const [activeTab, setActiveTab] = useState<'overview' | 'requirements' | 'documents' | 'ai' | 'history' | 'activity'>('overview');
  const [application, setApplication] = useState<Application | null>(null);
  const [requirements, setRequirements] = useState<ApplicationRequirement[]>([]);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [activities, setActivities] = useState<ApplicationActivity[]>([]);
  const [revisions, setRevisions] = useState<ApplicationRevision[]>([]);
  const [researchHistory, setResearchHistory] = useState<ApplicationResearchRecord[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isUploadModalOpen, setIsUploadModalOpen] = useState<boolean>(false);
  const [uploadRequirementId, setUploadRequirementId] = useState<string | undefined>(undefined);
  const [uploadReplaceDocId, setUploadReplaceDocId] = useState<string | undefined>(undefined);
  const [uploadInitialCategory, setUploadInitialCategory] = useState<string>('Product Specification');
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  // Edit Application Modal State
  const [isEditModalOpen, setIsEditModalOpen] = useState<boolean>(false);
  const [editSaving, setEditSaving] = useState<boolean>(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [editConflict, setEditConflict] = useState<boolean>(false);
  const [refreshingResearch, setRefreshingResearch] = useState<boolean>(false);
  const [regeneratingReqs, setRegeneratingReqs] = useState<boolean>(false);
  const [editForm, setEditForm] = useState({
    productName: '',
    productCategory: '',
    manufacturer: '',
    countryOfOrigin: '',
    description: '',
    standardCode: '',
    standardTitle: '',
    changeReason: '',
  });
  const activeRequestIdRef = React.useRef(0);

  const loadData = async (targetId?: string) => {
    const appId = (targetId ?? id ?? '').trim();
    const requestId = ++activeRequestIdRef.current;

    setApplication(null);
    setRequirements([]);
    setDocuments([]);
    setActivities([]);
    setRevisions([]);
    setResearchHistory([]);
    setLoadError(null);
    setActionError(null);

    if (!appId) {
      setIsLoading(false);
      return;
    }

    setIsLoading(true);
    try {
      const app = await applicationApi.getApplicationById(appId);
      if (activeRequestIdRef.current !== requestId) return;

      if (!app) {
        setApplication(null);
        return;
      }

      const [reqs, docs, acts, revs, resHist] = await Promise.all([
        applicationApi.getRequirements(app.id),
        documentApi.getDocuments(app.id),
        applicationApi.getActivities(app.id),
        applicationApi.getRevisions(app.id),
        applicationApi.getResearchHistory(app.id),
      ]);
      if (activeRequestIdRef.current !== requestId) return;

      setApplication(app);
      setRequirements(reqs);
      setDocuments(docs);
      setActivities(acts);
      setRevisions(revs);
      setResearchHistory(resHist.history || []);
    } catch (err: any) {
      if (activeRequestIdRef.current !== requestId) return;
      const status = err?.response?.status;
      if (status === 403 || status === 404) {
        setApplication(null);
        setLoadError(null);
      } else {
        setApplication(null);
        setLoadError('Unable to load application details right now. Please try again.');
      }
    } finally {
      if (activeRequestIdRef.current === requestId) {
        setIsLoading(false);
      }
    }
  };

  useEffect(() => {
    loadData(id);
    return () => {
      activeRequestIdRef.current += 1;
    };
  }, [id]);

  if (isLoading) {
    return <Loading message="Loading application details..." />;
  }

  if (loadError) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Application Overview"
          description="View detailed BIS certification dossier progress and requirements."
        />
        <EmptyState
          title="Unable to Load Application"
          description={loadError}
          action={
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => loadData(id)}>
                Retry
              </Button>
              <Link to="/applications">
                <Button size="sm" variant="primary">
                  Return to My Applications
                </Button>
              </Link>
            </div>
          }
        />
      </div>
    );
  }

  if (!application) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Application Overview"
          description="View detailed BIS certification dossier progress and requirements."
        />
        <EmptyState
          title="Application Not Accessible"
          description="The requested application could not be found or is not accessible with your account."
          action={
            <Link to="/applications">
              <Button size="sm" variant="primary">
                Return to My Applications
              </Button>
            </Link>
          }
        />
      </div>
    );
  }

const handleUploadSuccess = async (file: File, category: string) => {
  try {
    setActionError(null);

    const newDoc = await documentApi.uploadDocument(
      application.id,
      file,
      category,
      uploadRequirementId,
      uploadReplaceDocId
    );

    setDocuments((prev) => [newDoc, ...prev]);

    const [refreshedApp, refreshedReqs, acts] = await Promise.all([
      applicationApi.getApplicationById(application.id),
      applicationApi.getRequirements(application.id),
      applicationApi.getActivities(application.id),
    ]);
    if (refreshedApp) setApplication(refreshedApp);
    setRequirements(refreshedReqs);
    setActivities(acts);

    setUploadRequirementId(undefined);
    setUploadReplaceDocId(undefined);
    setIsUploadModalOpen(false);
  } catch (error) {
    setActionError(handleApiError(error));
    throw error;
  }
};

const handleDeleteDoc = async (doc: DocumentItem) => {
  try {
    setActionError(null);

    await documentApi.deleteDocument(doc.id);

    setDocuments((prev) => prev.filter((d) => d.id !== doc.id));

    const [refreshedApp, refreshedReqs] = await Promise.all([
      applicationApi.getApplicationById(application.id),
      applicationApi.getRequirements(application.id),
    ]);
    if (refreshedApp) setApplication(refreshedApp);
    setRequirements(refreshedReqs);
  } catch (error) {
    setActionError(
      error instanceof Error ? error.message : 'Document deletion failed.'
    );
  }
};

const handleDownloadDoc = async (doc: DocumentItem) => {
  try {
    setActionError(null);

    const blob = await documentApi.downloadDocument(doc.id);
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');

    link.href = objectUrl;
    link.download = doc.fileName || doc.name;
    document.body.appendChild(link);
    link.click();
    link.remove();

    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  } catch (error) {
    setActionError(
      error instanceof Error ? error.message : 'Document download failed.'
    );
  }
};
const openEditModal = () => {
  if (!application) return;
  setEditForm({
    productName: application.productName || '',
    productCategory: application.productCategory || '',
    manufacturer: application.manufacturer || '',
    countryOfOrigin: application.countryOfOrigin || '',
    description: application.description || '',
    standardCode: application.standardCode || '',
    standardTitle: application.standardTitle || '',
    changeReason: '',
  });
  setEditError(null);
  setEditConflict(false);
  setIsEditModalOpen(true);
};

const isEditDirty = Boolean(
  application && (
    editForm.productName !== (application.productName || '') ||
    editForm.productCategory !== (application.productCategory || '') ||
    editForm.manufacturer !== (application.manufacturer || '') ||
    editForm.countryOfOrigin !== (application.countryOfOrigin || '') ||
    editForm.description !== (application.description || '') ||
    editForm.standardCode !== (application.standardCode || '') ||
    editForm.changeReason.trim() !== ''
  )
);

const handleCloseEditModal = () => {
  if (editSaving) return;
  if (isEditDirty && !window.confirm('Discard unsaved application changes?')) {
    return;
  }
  setIsEditModalOpen(false);
};

const handleSaveEdit = async (e: React.FormEvent) => {
  e.preventDefault();
  if (!application) return;
  if (!editForm.productName.trim() || !editForm.productCategory.trim() || !editForm.countryOfOrigin.trim() || !editForm.description.trim()) {
    setEditError('Product name, category, country of origin, and description are required.');
    return;
  }
  setEditError(null);
  setEditConflict(false);
  setEditSaving(true);
  try {
    const updated = await applicationApi.updateApplication(application.id, {
      version: application.version || 1,
      productName: editForm.productName.trim(),
      productCategory: editForm.productCategory.trim(),
      manufacturer: editForm.manufacturer.trim(),
      countryOfOrigin: editForm.countryOfOrigin.trim(),
      description: editForm.description.trim(),
      standardCode: editForm.standardCode.trim(),
      standardTitle: editForm.standardTitle.trim(),
      changeReason: editForm.changeReason.trim() || undefined,
    });
    setApplication(updated);
    setIsEditModalOpen(false);
    setActionSuccess(`Application updated to v${updated.version || 1}.`);
    const [reqs, docs, acts, revs, resHist] = await Promise.all([
      applicationApi.getRequirements(updated.id),
      documentApi.getDocuments(updated.id),
      applicationApi.getActivities(updated.id),
      applicationApi.getRevisions(updated.id),
      applicationApi.getResearchHistory(updated.id),
    ]);
    setRequirements(reqs);
    setDocuments(docs);
    setActivities(acts);
    setRevisions(revs);
    setResearchHistory(resHist.history || []);
  } catch (err: any) {
    if (err?.response?.status === 409) {
      setEditConflict(true);
      setEditError(err.response?.data?.detail || 'Another update occurred. Reload the latest version and try again.');
    } else {
      setEditError(err?.response?.data?.detail || err?.message || 'Unable to save application changes.');
    }
  } finally {
    setEditSaving(false);
  }
};

const handleRefreshResearch = async () => {
  if (!application) return;
  setActionError(null);
  setActionSuccess(null);
  setRefreshingResearch(true);
  try {
    const res = await applicationApi.refreshResearch(application.id);
    setResearchHistory(res.history || []);
    setApplication((prev) => (prev ? { ...prev, aiResearchStatus: 'current' } : prev));
    const acts = await applicationApi.getActivities(application.id);
    setActivities(acts);
    setActionSuccess(`AI research refreshed for v${application.version || 1}.`);
  } catch (err: any) {
    setActionError(err?.response?.data?.detail || err?.message || 'AI research refresh failed.');
  } finally {
    setRefreshingResearch(false);
  }
};

const handleRegenerateRequirements = async () => {
  if (!application) return;
  setActionError(null);
  setActionSuccess(null);
  setRegeneratingReqs(true);
  try {
    const reqs = await applicationApi.regenerateRequirements(application.id);
    setRequirements(reqs);
    const [refreshedApp, acts] = await Promise.all([
      applicationApi.getApplicationById(application.id),
      applicationApi.getActivities(application.id),
    ]);
    if (refreshedApp) setApplication(refreshedApp);
    setActivities(acts);
    setActionSuccess(`Requirements synchronized for v${application.version || 1}.`);
  } catch (err: any) {
    setActionError(err?.response?.data?.detail || err?.message || 'Unable to regenerate requirements.');
  } finally {
    setRegeneratingReqs(false);
  }
};

const tabs = [
    { key: 'overview', label: 'Overview', icon: FileText },
    { key: 'requirements', label: `Requirements (${requirements.filter(r => r.status === 'completed').length}/${requirements.length})`, icon: CheckSquare },
    { key: 'documents', label: `Documents (${documents.filter(d => d.status === 'Verified').length}/${documents.length} verified)`, icon: FolderOpen },
    { key: 'ai', label: 'AI Assistant', icon: Bot },
    { key: 'history', label: `Versions (${revisions.length})`, icon: History },
    { key: 'activity', label: 'Activity', icon: Clock },
  ];

  return (
    <div className="space-y-6">
      {actionError && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {actionError}
        </div>
      )}
      {actionSuccess && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
          <span>{actionSuccess}</span>
        </div>
      )}
      {/* Back button & Breadcrumb */}
      <div className="flex items-center gap-2 text-xs text-slate-500">
        <Link to="/applications" className="hover:text-blue-600 flex items-center gap-1 font-medium">
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>Back to Applications</span>
        </Link>
        <span>/</span>
        <span className="font-mono text-slate-800 font-semibold">{application.id}</span>
      </div>

      {/* Main Header Card */}
      <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-5 border-b border-slate-100">
          <div>
            <div className="flex items-center gap-2.5 flex-wrap">
              <h1 className="text-2xl font-bold text-slate-900">{application.productName}</h1>
              <span className="font-mono font-semibold text-xs bg-slate-100 text-slate-600 px-2 py-0.5 rounded">
                {application.id}
              </span>
              <span className="font-mono font-semibold text-xs bg-blue-50 text-blue-700 border border-blue-200 px-2 py-0.5 rounded">
                v{application.version || 1}
              </span>
              <Badge variant={application.status === 'Completed' || application.status === 'Dossier Prepared' ? 'success' : 'blue'}>
                {application.status}
              </Badge>
            </div>
            <p className="text-xs text-slate-500 mt-1">
              {application.productCategory} • Manufacturer: {application.manufacturer} • Origin: {application.countryOfOrigin}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              variant="outline"
              size="sm"
              icon={<Pencil className="w-4 h-4" />}
              onClick={openEditModal}
            >
              Edit Application
            </Button>
            <Button
              variant="outline"
              size="sm"
              icon={<Upload className="w-4 h-4" />}
              onClick={() => setIsUploadModalOpen(true)}
            >
              Upload Document
            </Button>
            <Button
              variant="primary"
              size="sm"
              icon={<ShieldCheck className="w-4 h-4" />}
              onClick={() => setActiveTab('ai')}
            >
              Ask AI About App
            </Button>
          </div>
        </div>

        {/* Progress summary bar */}
        <div className="pt-4 grid grid-cols-1 sm:grid-cols-3 gap-4 text-xs">
          <div>
            <span className="text-slate-400 block mb-1">Standard Reference:</span>
            <span className="font-semibold text-slate-800">{application.standardCode || 'Standard Under Assignment'}</span>
          </div>
          <div>
            <span className="text-slate-400 block mb-1">Current Milestone:</span>
            <span className="font-semibold text-slate-800">{application.currentStage}</span>
          </div>
          <div>
            <span className="text-slate-400 block mb-1">Readiness Completion:</span>
            <ProgressBar progress={application.progress} showLabel size="sm" />
          </div>
        </div>
      </div>

      {/* Navigation Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-200 overflow-x-auto pb-1">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.key;
          return (
            <button
              key={tab.key}
              onClick={() => setActiveTab(tab.key as any)}
              className={`flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-semibold transition-all shrink-0 cursor-pointer ${
                isActive
                  ? 'bg-blue-50 text-blue-700 border border-blue-200'
                  : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* TAB CONTENT */}

      {/* 1. Overview */}
      {activeTab === 'overview' && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-6">
            <ApplicationStatus
              status={application.status}
              progress={application.progress}
              currentStage={application.currentStage}
              totalDocuments={application.totalDocuments}
              completedDocuments={application.completedDocuments}
              onContinueAction={() => setActiveTab('documents')}
            />

            <RequirementChecklist
              requirements={requirements}
              onActionClick={() => setActiveTab('requirements')}
            />
          </div>

          <div className="space-y-6">
            <ApplicationTimeline
              currentStageIndex={application.status === 'Completed' ? 7 : application.status === 'Dossier Prepared' ? 3 : 2}
              totalDocuments={application.totalDocuments}
              completedDocuments={application.completedDocuments}
            />
          </div>
        </div>
      )}

      {/* 2. Requirements */}
      {activeTab === 'requirements' && (
        <div className="space-y-4">
          {application.requirementsStatus === 'refresh_required' && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 flex flex-wrap items-center justify-between gap-3 text-xs text-amber-900">
              <div className="flex items-start gap-2.5">
                <AlertTriangle className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
                <div>
                  <p className="font-semibold">Requirements Refresh Recommended (v{application.version || 1})</p>
                  <p className="text-amber-800 mt-0.5">
                    Product details or selected BIS standard changed. Existing uploaded/completed requirements are preserved.
                  </p>
                </div>
              </div>
              <Button
                size="sm"
                variant="primary"
                isLoading={regeneratingReqs}
                icon={<RefreshCw className="w-3.5 h-3.5" />}
                onClick={handleRegenerateRequirements}
              >
                Regenerate Requirements
              </Button>
            </div>
          )}
          <RequirementChecklist
            requirements={requirements}
            onActionClick={(req) => {
              setUploadRequirementId(req?.id);
              setUploadReplaceDocId(undefined);
              setUploadInitialCategory(req?.category || 'Product Specification');
              setIsUploadModalOpen(true);
            }}
          />
        </div>
      )}

      {/* 3. Documents */}
      {activeTab === 'documents' && (
        <div className="space-y-4">
          {documents.some((d: any) => d.needsReReview) && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900 flex items-start gap-2.5">
              <AlertTriangle className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
              <div>
                <strong>Re-review Flagged:</strong> One or more uploaded documents are flagged for re-review due to recent product or standard edits. Original files, SHA-256 hashes, and verification history remain intact.
              </div>
            </div>
          )}
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-base font-semibold text-slate-900">Application Documents</h3>
              <p className="text-xs text-slate-500">Technical test reports and factory compliance records</p>
            </div>
            <Button
              size="sm"
              variant="primary"
              icon={<Upload className="w-4 h-4" />}
              onClick={() => setIsUploadModalOpen(true)}
            >
              Upload Document
            </Button>
          </div>
          <DocumentTable
            documents={documents}
            onReplace={(doc) => {
              setUploadReplaceDocId(doc?.id);
              setUploadRequirementId(doc?.requirementId);
              setUploadInitialCategory(doc?.category || 'Product Specification');
              setIsUploadModalOpen(true);
            }}
            onDelete={handleDeleteDoc}
            onDownload={handleDownloadDoc}
            onView={(doc) => alert(`Viewing metadata for ${doc.name}\nStatus: ${doc.status}\nNote: ${doc.verificationNote || 'N/A'}`)}
          />
        </div>
      )}

      {/* 4. AI Assistant & Research History */}
      {activeTab === 'ai' && (
        <div className="space-y-4">
          <div className="rounded-xl border border-slate-200 bg-white p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs">
              <p className="font-semibold text-slate-900">
                Application AI Research Status:{' '}
                <span className={application.aiResearchStatus === 'outdated' ? 'text-amber-700' : 'text-blue-700'}>
                  {application.aiResearchStatus === 'outdated'
                    ? 'Outdated (edits made since last refresh)'
                    : application.aiResearchStatus === 'current'
                    ? `Current (v${application.version || 1})`
                    : 'Not yet refreshed for this record'}
                </span>
              </p>
              <p className="text-slate-500 mt-0.5">
                AI research is preliminary guidance and does not constitute an official BIS decision.
              </p>
            </div>
            <Button
              size="sm"
              variant="primary"
              isLoading={refreshingResearch}
              icon={<RefreshCw className="w-3.5 h-3.5" />}
              onClick={handleRefreshResearch}
            >
              Refresh AI Research
            </Button>
          </div>

          {researchHistory.length > 0 && (
            <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-3">
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-600">
                Versioned Research History ({researchHistory.length})
              </h4>
              <div className="space-y-2.5 max-h-64 overflow-y-auto">
                {researchHistory.map((rec) => (
                  <div key={rec.id} className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-slate-800">
                        v{rec.applicationVersion} · {rec.standardCode || 'Under Determination'}
                      </span>
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-semibold border ${
                          rec.isOutdated
                            ? 'bg-amber-50 text-amber-800 border-amber-200'
                            : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                        }`}
                      >
                        {rec.isOutdated ? 'Outdated' : 'Current'}
                      </span>
                    </div>
                    <p className="text-slate-700 whitespace-pre-wrap line-clamp-4">{rec.content}</p>
                    <p className="text-[10px] text-slate-400">
                      {rec.classification} · Sources: {rec.sources?.length || 0} · {new Date(rec.createdAt).toLocaleString()}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="h-[600px]">
            <AIChat
              applicationId={application.id}
              onAttachDocument={() => setIsUploadModalOpen(true)}
            />
          </div>
        </div>
      )}

      {/* 5. Version History */}
      {activeTab === 'history' && (
        <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs space-y-4">
          <div>
            <h3 className="font-semibold text-slate-900 text-base">Application Version History</h3>
            <p className="text-xs text-slate-500">
              Immutable audit log of edits to {application.id}. Current version: <strong>v{application.version || 1}</strong>.
            </p>
          </div>
          {revisions.length === 0 ? (
            <div className="p-4 rounded-lg bg-slate-50 border border-slate-200 text-xs text-slate-500">
              No edits recorded yet. Initial version is v{application.version || 1}.
            </div>
          ) : (
            <div className="space-y-3">
              {revisions.map((rev) => (
                <div key={rev.id} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 text-xs space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-bold text-blue-700 bg-blue-50 border border-blue-200 px-2 py-0.5 rounded">
                        v{rev.version}
                      </span>
                      <span className="font-semibold text-slate-800">{rev.actorName}</span>
                    </div>
                    <span className="text-[11px] text-slate-400">
                      {new Date(rev.timestamp).toLocaleString()}
                    </span>
                  </div>
                  {rev.changeReason && (
                    <p className="text-slate-600">
                      <strong>Reason:</strong> {rev.changeReason}
                    </p>
                  )}
                  <div className="space-y-1 pt-1 border-t border-slate-200">
                    {Object.entries(rev.changes || {}).map(([field, diff]) => (
                      <div key={field} className="flex flex-wrap gap-1.5 text-[11px]">
                        <span className="font-mono font-semibold text-slate-700">{field}:</span>
                        <span className="text-rose-700 line-through">{diff.previous || '(empty)'}</span>
                        <span className="text-slate-400">→</span>
                        <span className="text-emerald-700 font-medium">{diff.new || '(empty)'}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* 5. Activity */}
      {activeTab === 'activity' && (
        <div className="bg-white rounded-xl border border-slate-200 p-6 shadow-xs">
          <h3 className="font-semibold text-slate-900 text-base mb-4">Complete Audit &amp; Event Trail</h3>
          <div className="space-y-4">
            {activities.map((act) => (
              <div key={act.id} className="flex items-start gap-3 p-3 rounded-lg border border-slate-100 bg-slate-50/50">
                <div className="w-8 h-8 rounded-lg bg-blue-50 text-blue-600 flex items-center justify-center shrink-0">
                  <Clock className="w-4 h-4" />
                </div>
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-semibold text-slate-900">{act.title}</span>
                    <span className="text-[11px] text-slate-400">{act.timestamp}</span>
                  </div>
                  <p className="text-xs text-slate-600 mt-0.5">{act.description}</p>
                  <p className="text-[10px] text-slate-400 mt-1 font-mono">Actor: {act.actor}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Document Upload Modal */}
      <Modal
        isOpen={isUploadModalOpen}
        onClose={() => {
          setIsUploadModalOpen(false);
          setUploadRequirementId(undefined);
          setUploadReplaceDocId(undefined);
        }}
        title="Upload Application Document"
        description={`Attach document for ${application.productName} (${application.id})`}
      >
        <DocumentUpload
          applicationId={application.id}
          initialCategory={uploadInitialCategory}
          onUploadSuccess={handleUploadSuccess}
          onCancel={() => {
            setIsUploadModalOpen(false);
            setUploadRequirementId(undefined);
            setUploadReplaceDocId(undefined);
          }}
        />
      </Modal>

      {/* Edit Application Modal */}
      <Modal
        isOpen={isEditModalOpen}
        onClose={handleCloseEditModal}
        title={`Edit Application (${application.id} · v${application.version || 1})`}
        description="Update product details or BIS standard. Relevant edits record a new version and flag affected research, requirements, and documents."
      >
        <form onSubmit={handleSaveEdit} className="space-y-3 text-xs">
          {editError && (
            <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-800 space-y-2">
              <p>{editError}</p>
              {editConflict && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={async () => {
                    setIsEditModalOpen(false);
                    await loadData(application.id);
                  }}
                >
                  Reload Latest Version
                </Button>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="sm:col-span-2">
              <label className="block font-semibold text-slate-700 mb-1">Product Name *</label>
              <input
                type="text"
                required
                maxLength={120}
                value={editForm.productName}
                onChange={(e) => setEditForm({ ...editForm, productName: e.target.value })}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-800"
              />
            </div>

            <div>
              <label className="block font-semibold text-slate-700 mb-1">Product Category *</label>
              <input
                type="text"
                required
                maxLength={100}
                value={editForm.productCategory}
                onChange={(e) => setEditForm({ ...editForm, productCategory: e.target.value })}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-800"
              />
            </div>

            <div>
              <label className="block font-semibold text-slate-700 mb-1">Country of Origin *</label>
              <input
                type="text"
                required
                maxLength={100}
                value={editForm.countryOfOrigin}
                onChange={(e) => setEditForm({ ...editForm, countryOfOrigin: e.target.value })}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-800"
              />
            </div>

            <div className="sm:col-span-2">
              <label className="block font-semibold text-slate-700 mb-1">Manufacturer / Brand</label>
              <input
                type="text"
                maxLength={150}
                value={editForm.manufacturer}
                onChange={(e) => setEditForm({ ...editForm, manufacturer: e.target.value })}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-800"
              />
            </div>

            <div className="sm:col-span-2">
              <label className="block font-semibold text-slate-700 mb-1">Selected BIS Standard</label>
              <select
                value={editForm.standardCode}
                onChange={(e) => {
                  const found = BIS_STANDARDS_CATALOG.find((s) => s.standardCode === e.target.value);
                  setEditForm({
                    ...editForm,
                    standardCode: e.target.value,
                    standardTitle: found ? found.standardTitle : editForm.standardTitle,
                  });
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-800"
              >
                {!BIS_STANDARDS_CATALOG.some((s) => s.standardCode === editForm.standardCode) && editForm.standardCode && (
                  <option value={editForm.standardCode}>{editForm.standardCode}</option>
                )}
                {BIS_STANDARDS_CATALOG.map((std) => (
                  <option key={std.standardCode} value={std.standardCode}>
                    {std.standardCode} — {std.standardTitle}
                  </option>
                ))}
              </select>
            </div>

            <div className="sm:col-span-2">
              <label className="block font-semibold text-slate-700 mb-1">Technical Description &amp; Specifications *</label>
              <textarea
                rows={3}
                required
                maxLength={2000}
                value={editForm.description}
                onChange={(e) => setEditForm({ ...editForm, description: e.target.value })}
                className="w-full rounded-lg border border-slate-300 p-2.5 text-xs text-slate-800"
              />
            </div>

            <div className="sm:col-span-2">
              <label className="block font-semibold text-slate-700 mb-1">Reason for Change (Optional)</label>
              <input
                type="text"
                maxLength={300}
                value={editForm.changeReason}
                onChange={(e) => setEditForm({ ...editForm, changeReason: e.target.value })}
                placeholder="e.g. Updated rated wattage and applicable BIS standard"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-800"
              />
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <Button type="button" variant="outline" size="sm" onClick={handleCloseEditModal} disabled={editSaving}>
              Cancel Changes
            </Button>
            <Button type="submit" variant="primary" size="sm" isLoading={editSaving}>
              Save Changes
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  );
};

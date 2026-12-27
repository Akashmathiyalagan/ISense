
import React, { useState, useEffect } from 'react';
import { CheckSquare, AlertCircle, RefreshCw } from 'lucide-react';
import { applicationApi } from '../services/applicationApi';
import { documentApi } from '../services/documentApi';
import { Application, ApplicationRequirement } from '../types/application';
import { PageHeader } from '../components/layout/PageHeader';
import { RequirementChecklist } from '../components/applications/RequirementChecklist';
import { ProgressBar } from '../components/common/ProgressBar';
import { Loading } from '../components/common/Loading';
import { EmptyState } from '../components/common/EmptyState';
import { Button } from '../components/common/Button';
import { Modal } from '../components/common/Modal';
import { DocumentUpload } from '../components/documents/DocumentUpload';
import { Link } from 'react-router-dom';
import { handleApiError } from '../services/api';

export const Requirements: React.FC = () => {
  const [applications, setApplications] = useState<Application[]>([]);
  const [selectedAppId, setSelectedAppId] = useState('');
  const [requirements, setRequirements] = useState<ApplicationRequirement[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [uploadModalReq, setUploadModalReq] =
    useState<ApplicationRequirement | null>(null);

  const loadData = async (appId = selectedAppId) => {
    setIsLoading(true);
    setError(null);

    try {
      const apps = await applicationApi.getApplications();
      setApplications(apps);

      if (apps.length === 0) {
        setRequirements([]);
        setSelectedAppId('');
        return;
      }

      const currentId = apps.some((app) => app.id === appId)
        ? appId
        : apps[0].id;

      setSelectedAppId(currentId);

      const reqs = await applicationApi.getRequirements(currentId);
      setRequirements(reqs);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    let active = true;

    const fetchData = async () => {
      setIsLoading(true);
      setError(null);

      try {
        const apps = await applicationApi.getApplications();
        if (!active) return;

        setApplications(apps);

        if (apps.length === 0) {
          setRequirements([]);
          setSelectedAppId('');
          return;
        }

        const currentId = apps.some((app) => app.id === selectedAppId)
          ? selectedAppId
          : apps[0].id;

        setSelectedAppId(currentId);

        const reqs = await applicationApi.getRequirements(currentId);
        if (active) {
          setRequirements(reqs);
        }
      } catch (err) {
        if (active) {
          setError(handleApiError(err));
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    };

    void fetchData();

    return () => {
      active = false;
    };
  }, [selectedAppId]);

  const selectedApp =
    applications.find((app) => app.id === selectedAppId) || applications[0];

  const completedCount = requirements.filter(
    (requirement) =>
      requirement.documentStatus === 'VERIFIED' ||
      (requirement.status === 'completed' && Boolean(requirement.fileName))
  ).length;

  const totalCount = requirements.length;
  const percent =
    totalCount > 0
      ? Math.round((completedCount / totalCount) * 100)
      : 0;

  const handleRequirementUpload = async (file: File, category: string) => {
    if (!uploadModalReq || !selectedAppId) {
      throw new Error('Select an application before uploading a document.');
    }

    await documentApi.uploadDocument(
      selectedAppId,
      file,
      category || uploadModalReq.title,
      uploadModalReq.id
    );

    // Upload success sets UPLOADED (never automatically VERIFIED).
    setUploadModalReq(null);

    try {
      const updatedRequirements =
        await applicationApi.getRequirements(selectedAppId);

      setRequirements(updatedRequirements);
      setError(null);
    } catch (err) {
      setError(
        `Document uploaded successfully, but the checklist could not be refreshed: ${handleApiError(err)}`
      );
    }
  };

  const handleRequirementDelete = async (req: ApplicationRequirement) => {
    if (!req.documentId || !selectedAppId) return;
    try {
      await documentApi.deleteDocument(req.documentId);
      const updatedRequirements = await applicationApi.getRequirements(selectedAppId);
      setRequirements(updatedRequirements);
      setError(null);
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  if (isLoading && applications.length === 0) {
    return <Loading message="Loading requirements..." />;
  }

  if (error && applications.length === 0) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Requirements & Checklist"
          description="Review standard-specific compliance requirements."
        />

        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5">
          <div className="flex items-center gap-2 text-rose-700 font-semibold">
            <AlertCircle className="w-5 h-5" />
            Unable to load requirements
          </div>
          <p className="text-sm text-rose-700 mt-2">{error}</p>
          <Button
            size="sm"
            variant="primary"
            onClick={() => void loadData('')}
            className="mt-4"
          >
            <RefreshCw className="w-4 h-4 mr-2" />
            Retry
          </Button>
        </div>
      </div>
    );
  }

  if (!isLoading && applications.length === 0) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Requirements & Checklist"
          description="Review standard-specific compliance requirements extracted from the configured BIS knowledge base."
        />
        <EmptyState
          title="No applications registered yet"
          description="Create your first BIS application to generate standard-specific requirement checklists and documentation requirements."
          action={
            <Link to="/new-application">
              <Button size="sm" variant="primary">
                Create First Application
              </Button>
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Requirements & Checklist"
        description="Review standard-specific compliance requirements extracted from the configured BIS knowledge base."
      />

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4">
          <div className="flex items-center gap-2 text-rose-700 font-semibold">
            <AlertCircle className="w-5 h-5" />
            Unable to refresh requirements
          </div>
          <p className="text-sm text-rose-700 mt-2">{error}</p>
          <Button
            size="sm"
            variant="outline"
            onClick={() => void loadData(selectedAppId)}
            className="mt-3"
          >
            <RefreshCw className="w-4 h-4 mr-2" />
            Retry
          </Button>
        </div>
      )}

      <div className="bg-white p-5 rounded-xl border border-slate-200 shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <label className="block text-xs font-semibold text-slate-500 uppercase tracking-wider mb-1">
            Active Application Context
          </label>
          <div className="flex items-center gap-3">
            <select
              value={selectedAppId}
              onChange={(e) => setSelectedAppId(e.target.value)}
              disabled={isLoading}
              className="font-bold text-slate-900 bg-slate-50 border border-slate-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 cursor-pointer"
            >
              {applications.map((app) => (
                <option key={app.id} value={app.id}>
                  {app.productName} ({app.id})
                </option>
              ))}
            </select>
            <span className="text-xs text-slate-500 hidden sm:inline">
              Standard: <strong>{selectedApp?.standardCode || 'Standard Pending'}</strong>
            </span>
          </div>
        </div>

        <div className="w-full sm:w-64">
          <ProgressBar progress={percent} showLabel size="md" />
          <p className="text-[11px] text-slate-400 mt-1 text-right">
            {completedCount} of {totalCount} completed
          </p>
        </div>
      </div>

      {isLoading ? (
        <Loading message="Loading application requirements..." />
      ) : (
        <RequirementChecklist
          requirements={requirements}
          onActionClick={(req) => setUploadModalReq(req)}
          onDeleteClick={(req) => void handleRequirementDelete(req)}
        />
      )}

      {uploadModalReq && (
        <Modal
          isOpen={!!uploadModalReq}
          onClose={() => setUploadModalReq(null)}
          title={`Requirement Artifact: ${uploadModalReq.title}`}
          description={`Submit documentation for ${uploadModalReq.source}`}
        >
          <DocumentUpload
            applicationId={selectedAppId}
            initialCategory={uploadModalReq.title}
            onUploadSuccess={handleRequirementUpload}
            onCancel={() => setUploadModalReq(null)}
          />
        </Modal>
      )}
    </div>
  );
};


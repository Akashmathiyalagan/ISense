
import React, { useState, useEffect } from 'react';
import {
  Plus,
  Search,
  Table,
  LayoutGrid,
  AlertCircle,
  ShieldCheck,
  RefreshCw,
} from 'lucide-react';

import { documentApi } from '../services/documentApi';
import { applicationApi } from '../services/applicationApi';
import { handleApiError } from '../services/api';
import { DocumentItem } from '../types/document';
import { Application } from '../types/application';

import { PageHeader } from '../components/layout/PageHeader';
import { Button } from '../components/common/Button';
import { DocumentTable } from '../components/documents/DocumentTable';
import { DocumentCard } from '../components/documents/DocumentCard';
import { DocumentUpload } from '../components/documents/DocumentUpload';
import { DocumentIntelligencePanel } from '../components/documents/DocumentIntelligencePanel';
import { Modal } from '../components/common/Modal';
import { Loading } from '../components/common/Loading';
import { EmptyState } from '../components/common/EmptyState';

export const Documents: React.FC = () => {
  const [applications, setApplications] = useState<Application[]>([]);
  const [reloadKey, setReloadKey] = useState(0);
  const [selectedAppId, setSelectedAppId] = useState('');

  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [filter, setFilter] = useState('All');
  const [searchQuery, setSearchQuery] = useState('');
  const [viewMode, setViewMode] = useState<'table' | 'grid'>('table');

  const [isUploadModalOpen, setIsUploadModalOpen] = useState(false);
  const [viewingDoc, setViewingDoc] = useState<DocumentItem | null>(null);
  const [deletingDocId, setDeletingDocId] = useState<string | null>(null);

  const selectedApp = applications.find(
    (app) => app.id === selectedAppId
  );

  // Load only applications belonging to the authenticated user.
  const loadApplications = async () => {
    setIsLoading(true);
    setError(null);

    try {
      const apps = await applicationApi.getApplications();
      setApplications(apps);

      setSelectedAppId((currentId) =>
        apps.some((app) => app.id === currentId)
          ? currentId
          : apps[0]?.id || ''
      );
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    void loadApplications();
  }, []);

  // Fetch documents whenever the selected application changes.
  useEffect(() => {
    if (!selectedAppId) {
      setDocuments([]);
      return;
    }

    let active = true;

    const fetchDocuments = async () => {
      setIsLoading(true);
      setError(null);

      try {
        const docs = await documentApi.getDocuments(selectedAppId);

        if (active) {
          setDocuments(docs);
        }
      } catch (err) {
        if (active) {
          setError(handleApiError(err));
          setDocuments([]);
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    };

    void fetchDocuments();

    return () => {
      active = false;
    };
}, [selectedAppId, reloadKey]);
  const handleUploadSuccess = async (
    file: File,
    category: string
  ): Promise<void> => {
    if (!selectedAppId) {
      throw new Error('Select an application before uploading.');
    }

    await documentApi.uploadDocument(
      selectedAppId,
      file,
      category
    );

    setIsUploadModalOpen(false);
    setActionError(null);

    try {
      const updatedDocuments =
        await documentApi.getDocuments(selectedAppId);

      setDocuments(updatedDocuments);
    } catch (err) {
      setActionError(
        `Document uploaded successfully, but the document list could not be refreshed: ${handleApiError(err)}`
      );
    }
  };

  const handleDownload = async (doc: DocumentItem) => {
    setActionError(null);

    try {
      const blob = await documentApi.downloadDocument(doc.id);
      const objectUrl = URL.createObjectURL(blob);

      const link = document.createElement('a');
      link.href = objectUrl;
      link.download = doc.fileName || `${doc.name}.pdf`;

      document.body.appendChild(link);
      link.click();
      link.remove();

      URL.revokeObjectURL(objectUrl);
    } catch (err) {
      setActionError(
        `Unable to download document: ${handleApiError(err)}`
      );
    }
  };

  const handleDelete = async (doc: DocumentItem) => {
    setDeletingDocId(doc.id);
    setActionError(null);

    try {
      const deleted = await documentApi.deleteDocument(doc.id);

      if (!deleted) {
        throw new Error('The server did not confirm document deletion.');
      }

      setDocuments((prev) =>
        prev.filter((item) => item.id !== doc.id)
      );

      if (viewingDoc?.id === doc.id) {
        setViewingDoc(null);
      }
    } catch (err) {
      setActionError(
        `Unable to delete document: ${handleApiError(err)}`
      );
    } finally {
      setDeletingDocId(null);
    }
  };

  const filteredDocs = documents.filter((doc) => {
    const query = searchQuery.toLowerCase();

    const matchesSearch =
      doc.name.toLowerCase().includes(query) ||
      doc.category.toLowerCase().includes(query) ||
      (doc.fileName || '').toLowerCase().includes(query);

    if (!matchesSearch) return false;

    if (filter === 'All') return true;
    if (filter === 'Required') return doc.isRequired;
    if (filter === 'Uploaded') return doc.status === 'Uploaded';
    if (filter === 'Pending') {
      return doc.status === 'Pending' || doc.status === 'Missing';
    }
    if (filter === 'Under Validation') {
      return doc.status === 'Under Validation';
    }

    return true;
  });

  if (isLoading && applications.length === 0) {
    return <Loading message="Loading document repository..." />;
  }

  if (error && applications.length === 0) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Documents"
          description="Upload and track applicant documents."
        />

        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5">
          <div className="flex items-center gap-2 font-semibold text-rose-700">
            <AlertCircle className="w-5 h-5" />
            Unable to load applications
          </div>

          <p className="mt-2 text-sm text-rose-700">{error}</p>

          <Button
            size="sm"
            variant="primary"
            onClick={() => void loadApplications()}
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
          title="Documents"
          description="Upload and track applicant documents."
        />

        <EmptyState
          title="No applications available"
          description="Create an application before uploading its documents."
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Documents"
        description="Upload and track applicant documents undergoing automated pre-submission checks."
        actions={
          <Button
            variant="primary"
            size="sm"
            icon={<Plus className="w-4 h-4" />}
            disabled={!selectedAppId}
            onClick={() => setIsUploadModalOpen(true)}
          >
            Upload Document
          </Button>
        }
      />

      {actionError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4">
          <div className="flex items-center gap-2 font-semibold text-rose-700">
            <AlertCircle className="w-5 h-5" />
            Document operation failed
          </div>
          <p className="mt-2 text-sm text-rose-700">{actionError}</p>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4">
          <p className="text-sm text-rose-700">{error}</p>
          <Button
            size="sm"
            variant="outline"
            className="mt-3"
            onClick={() => setReloadKey((key) => key + 1)} 
            >
            Retry
          </Button>
        </div>
      )}

      <div className="bg-white p-4 rounded-xl border border-slate-200 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <label className="block text-xs font-semibold text-slate-500 uppercase tracking-wider mb-2">
            Application Context
          </label>

          <select
            value={selectedAppId}
            onChange={(e) => setSelectedAppId(e.target.value)}
            className="w-full sm:w-80 text-sm font-semibold text-slate-900 bg-slate-50 border border-slate-300 rounded-lg px-3 py-2"
          >
            {applications.map((app) => (
              <option key={app.id} value={app.id}>
                {app.productName} ({app.id})
              </option>
            ))}
          </select>

          {selectedApp?.standardCode && (
            <p className="mt-2 text-xs text-slate-500">
              Standard: {selectedApp.standardCode}
            </p>
          )}
        </div>

        <div className="flex items-center gap-2 text-xs text-slate-500">
          <ShieldCheck className="w-4 h-4 text-blue-600" />
          Documents are isolated by application ownership.
        </div>
      </div>

      <div className="p-4 rounded-xl bg-slate-100/80 border border-slate-200 text-xs text-slate-700 flex items-start gap-2.5">
        <ShieldCheck className="w-4 h-4 text-blue-600 shrink-0 mt-0.5" />
        <div className="leading-relaxed">
          <strong>Document Information Check Protocol:</strong>
          {' '}Statuses such as "Under Validation" describe automated
          pre-checks. ISense does not legally validate or approve
          documents. Official statutory verification is performed
          exclusively by the Bureau of Indian Standards.
        </div>
      </div>

      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-4 bg-white p-4 rounded-xl border border-slate-200">
        <div className="relative flex-1 max-w-md">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            placeholder="Search documents by name or category..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full bg-slate-50 border border-slate-200 rounded-lg pl-9 pr-4 py-2 text-sm"
          />
        </div>

        <div className="flex items-center gap-3 overflow-x-auto">
          <div className="flex items-center gap-1 bg-slate-100 p-1 rounded-lg">
            {['All', 'Required', 'Uploaded', 'Pending', 'Under Validation'].map((tab) => (
              <button
                key={tab}
                onClick={() => setFilter(tab)}
                className={`px-3 py-1.5 rounded-md text-xs font-semibold whitespace-nowrap ${
                  filter === tab
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {tab}
              </button>
            ))}
          </div>

          <div className="hidden md:flex items-center gap-1 border-l border-slate-200 pl-3">
            <button
              onClick={() => setViewMode('table')}
              className={`p-1.5 rounded-lg border ${
                viewMode === 'table'
                  ? 'bg-blue-50 text-blue-600 border-blue-200'
                  : 'text-slate-400 border-transparent'
              }`}
              title="Table view"
            >
              <Table className="w-4 h-4" />
            </button>

            <button
              onClick={() => setViewMode('grid')}
              className={`p-1.5 rounded-lg border ${
                viewMode === 'grid'
                  ? 'bg-blue-50 text-blue-600 border-blue-200'
                  : 'text-slate-400 border-transparent'
              }`}
              title="Grid view"
            >
              <LayoutGrid className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>

      {isLoading ? (
        <Loading message="Loading documents..." />
      ) : filteredDocs.length === 0 ? (
        <EmptyState
          title="No documents found"
          description="No documents match this application and filter selection."
          action={
            <Button
              size="sm"
              variant="primary"
              onClick={() => setIsUploadModalOpen(true)}
            >
              Upload New Document
            </Button>
          }
        />
      ) : viewMode === 'grid' ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {filteredDocs.map((doc) => (
            <DocumentCard
              key={doc.id}
              document={doc}
              onView={setViewingDoc}
              onDownload={handleDownload}
              onReplace={() => setIsUploadModalOpen(true)}
              onDelete={handleDelete}
            />
          ))}
        </div>
      ) : (
        <DocumentTable
          documents={filteredDocs}
          onView={setViewingDoc}
          onDownload={handleDownload}
          onReplace={() => setIsUploadModalOpen(true)}
          onDelete={handleDelete}
        />
      )}

      {deletingDocId && (
        <p className="text-xs text-slate-500">
          Deleting document {deletingDocId}...
        </p>
      )}

      <Modal
        isOpen={isUploadModalOpen}
        onClose={() => setIsUploadModalOpen(false)}
        title="Upload Document Artifact"
        description="Supports PDF, JPG and PNG files up to 15 MB."
      >
        {selectedAppId && (
          <DocumentUpload
            applicationId={selectedAppId}
            onUploadSuccess={handleUploadSuccess}
            onCancel={() => setIsUploadModalOpen(false)}
          />
        )}
      </Modal>

      {viewingDoc && (
        <Modal
          isOpen={!!viewingDoc}
          onClose={() => setViewingDoc(null)}
          title={viewingDoc.name}
          description={`Category: ${viewingDoc.category}`}
        >
          <div className="space-y-4 text-xs text-slate-700">
            <div className="bg-slate-50 p-4 rounded-xl border border-slate-200 space-y-2">
              <div className="flex justify-between">
                <span className="text-slate-500">File Name:</span>
                <span className="font-semibold text-slate-900">
                  {viewingDoc.fileName || 'N/A'}
                </span>
              </div>

              <div className="flex justify-between">
                <span className="text-slate-500">File Size:</span>
                <span className="font-semibold text-slate-900">
                  {viewingDoc.fileSize || 'N/A'}
                </span>
              </div>

              <div className="flex justify-between">
                <span className="text-slate-500">Status:</span>
                <span className="font-semibold text-slate-900">
                  {viewingDoc.status}
                </span>
              </div>

              <div className="flex justify-between">
                <span className="text-slate-500">Uploaded Date:</span>
                <span className="font-semibold text-slate-900">
                  {viewingDoc.uploadedAt
                    ? new Date(viewingDoc.uploadedAt).toLocaleString()
                    : 'N/A'}
                </span>
              </div>
            </div>

            {viewingDoc.verificationNote && (
              <div className="p-3 bg-blue-50/60 rounded-lg border border-blue-200 text-blue-900">
                <strong>Information Check Summary:</strong>
                <p className="mt-1 text-slate-700 leading-relaxed">
                  {viewingDoc.verificationNote}
                </p>
              </div>
            )}

            <DocumentIntelligencePanel
              document={viewingDoc}
              onUpdated={(updated) => {
                setViewingDoc(updated);
                setDocuments((prev) => prev.map((d) => (d.id === updated.id ? updated : d)));
              }}
            />
          </div>
        </Modal>
      )}
    </div>
  );
};


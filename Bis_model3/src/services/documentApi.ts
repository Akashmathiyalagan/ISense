
import { apiClient } from './api';
import { DocumentItem, DocumentStatusType } from '../types/document';

export const documentApi = {
  getDocuments: async (applicationId?: string): Promise<DocumentItem[]> => {
    const url = applicationId
      ? `/api/applications/${encodeURIComponent(applicationId)}/documents`
      : '/api/documents';

    const response = await apiClient.get<DocumentItem[]>(url);
    return response.data;
  },

  uploadDocument: async (
    applicationId: string,
    file: File,
    category: string,
    requirementId?: string,
    replaceDocumentId?: string
  ): Promise<DocumentItem> => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('applicationId', applicationId);
    formData.append('category', category);
    if (requirementId) {
      formData.append('requirementId', requirementId);
    }
    if (replaceDocumentId) {
      formData.append('replaceDocumentId', replaceDocumentId);
    }

    const response = await apiClient.post<DocumentItem>(
      '/api/documents/upload',
      formData
    );

    return response.data;
  },

  updateDocumentStatus: async (
    docId: string,
    status: DocumentStatusType,
    note?: string
  ): Promise<DocumentItem> => {
    const response = await apiClient.patch<DocumentItem>(
      `/api/documents/${encodeURIComponent(docId)}`,
      { status, note }
    );

    return response.data;
  },
downloadDocument: async (docId: string): Promise<Blob> => {
  const response = await apiClient.get(
    `/api/documents/${encodeURIComponent(docId)}/download`,
    {
      responseType: 'blob',
    }
  );

  return response.data;
},
  deleteDocument: async (docId: string): Promise<boolean> => {
    const response = await apiClient.delete<{
      success: boolean;
      docId: string;
    }>(`/api/documents/${encodeURIComponent(docId)}`);

    return response.data.success === true;
  },

  analyzeDocument: async (docId: string): Promise<DocumentItem> => {
    const response = await apiClient.post<DocumentItem>(
      `/api/documents/${encodeURIComponent(docId)}/analyze`
    );
    return response.data;
  },

  correctDocumentMetadata: async (
    docId: string,
    corrections: Record<string, string>,
    note?: string
  ): Promise<DocumentItem> => {
    const response = await apiClient.patch<DocumentItem>(
      `/api/documents/${encodeURIComponent(docId)}/metadata`,
      { corrections, note }
    );
    return response.data;
  },
};


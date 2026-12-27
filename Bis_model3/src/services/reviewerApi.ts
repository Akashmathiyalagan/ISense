import { apiClient } from './api';

export interface ReviewerQueueItem {
  applicationId: string;
  productName: string;
  productCategory?: string;
  applicationType?: string;
  manufacturerName: string;
  manufacturerEmail?: string;
  submittedAt?: string;
  assignedAt?: string;
  assignmentId?: string;
  applicationStatus?: string;
  submittedDocumentsCount: number;
  pendingReviewsCount: number;
  changesRequestedCount: number;
  verifiedDocumentsCount: number;
  reviewStatus: string;
}

export interface DocumentReviewEntry {
  id: string;
  decision: 'accept' | 'reject' | 'request_correction';
  previousStatus: string;
  newStatus: string;
  reviewerId: string;
  reviewerName: string;
  remarks?: string;
  timestamp: string;
}

export interface ReviewerDocumentItem {
  id: string;
  applicationId: string;
  requirementId?: string;
  name?: string;
  fileName: string;
  category: string;
  uploadedAt?: string;
  version: number;
  status: string;
  verificationNote?: string;
  verifiedBy?: string;
  verifiedAt?: string;
  fileType?: string;
  fileAvailable: boolean;
  reviewHistory: DocumentReviewEntry[];
}

export interface ReviewerApplicationDetail {
  application: Record<string, any>;
  manufacturer: {
    id?: string;
    fullName?: string;
    email?: string;
    organisation?: string;
    countryOfOrigin?: string;
  };
  assignment?: Record<string, any> | null;
  assignmentHistory: Array<Record<string, any>>;
  requirements: Array<Record<string, any>>;
  documents: ReviewerDocumentItem[];
}

export const reviewerApi = {
  getReviewQueue: async (status: string = 'all'): Promise<{ applications: ReviewerQueueItem[]; total: number }> => {
    const res = await apiClient.get<{ applications: ReviewerQueueItem[]; total: number }>('/api/reviewer/applications', {
      params: { status },
    });
    return res.data;
  },

  getApplicationDetail: async (appId: string): Promise<ReviewerApplicationDetail> => {
    const res = await apiClient.get<ReviewerApplicationDetail>(`/api/reviewer/applications/${encodeURIComponent(appId)}`);
    return res.data;
  },

  submitDocumentDecision: async (
    docId: string,
    decision: 'accept' | 'reject' | 'request_correction',
    remarks?: string,
  ) => {
    const res = await apiClient.post(`/api/reviewer/documents/${encodeURIComponent(docId)}/review`, {
      decision,
      remarks,
    });
    return res.data;
  },

  fetchDocumentBlob: async (docId: string, inline = true): Promise<{ blob: Blob; contentType: string }> => {
    const res = await apiClient.get(`/api/documents/${encodeURIComponent(docId)}/download`, {
      params: { inline },
      responseType: 'blob',
    });
    return {
      blob: res.data,
      contentType: (res.headers['content-type'] as string) || 'application/octet-stream',
    };
  },
};

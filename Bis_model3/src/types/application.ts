export type ApplicationStatusType = 
  | 'In Progress' 
  | 'Documents Pending' 
  | 'Under Review' 
  | 'Completed' 
  | 'Draft';

export type RequirementDocumentStatus =
  | 'NOT UPLOADED'
  | 'UPLOADED'
  | 'UNDER REVIEW'
  | 'VERIFIED'
  | 'REJECTED';

export interface ApplicationRequirement {
  id: string;
  applicationId: string;
  title: string;
  description: string;
  status: 'completed' | 'pending' | 'in_progress';
  documentStatus?: RequirementDocumentStatus;
  verificationStatus?: string;
  documentId?: string | null;
  fileName?: string | null;
  uploadedAt?: string | null;
  verificationNote?: string | null;
  source: string;
  actionLabel?: string;
  sectionRef?: string;
  isOutdated?: boolean;
  outdatedReason?: string;
  generatedAtVersion?: number;
  supersededByVersion?: number;
  rationale?: string;
}

export interface ApplicationTimelineStep {
  stepNumber: number;
  title: string;
  description: string;
  status: 'completed' | 'current' | 'upcoming';
  date?: string;
}

export interface ApplicationActivity {
  id: string;
  applicationId: string;
  title: string;
  description: string;
  timestamp: string;
  type: 'status_change' | 'document_upload' | 'ai_query' | 'system';
  actor: string;
}

export interface BISStandard {
  id: string;
  isNumber: string;
  title: string;
  description: string;
  source: string;
  category: string;
  relevantSections: string[];
  mandatoryStatus: string;
  lastUpdated: string;
}

export interface Application {
  id: string;
  productName: string;
  productCategory: string;
  manufacturer: string;
  countryOfOrigin: string;
  description: string;
  applicantName: string;
  applicantEmail?: string;
  status: ApplicationStatusType;
  progress: number;
  currentStage: string;
  standardCode?: string;
  standardTitle?: string;
  totalDocuments: number;
  completedDocuments: number;
  createdAt: string;
  updatedAt: string;
  version?: number;
  aiResearchStatus?: 'not_run' | 'current' | 'outdated';
  requirementsStatus?: 'current' | 'refresh_required';
  requirementsCount: {
    total: number;
    completed: number;
  };
}

export interface ApplicationRevision {
  id: string;
  applicationId: string;
  version: number;
  userId: string;
  actorName: string;
  timestamp: string;
  changedFields: string[];
  changes: Record<string, { previous: string; new: string }>;
  changeReason?: string | null;
  impacts?: {
    aiResearchInvalidated: boolean;
    requirementsInvalidated: boolean;
    documentsFlaggedForReReview: number;
  };
}

export interface ApplicationResearchRecord {
  id: string;
  applicationId: string;
  applicationVersion: number;
  createdAt: string;
  isOutdated: boolean;
  productName?: string;
  standardCode?: string;
  content: string;
  sources: Array<{ title?: string; documentRef?: string; sourceUrl?: string; clause?: string }>;
  confidence: number;
  insufficientEvidence: boolean;
  warnings: string[];
  classification: string;
}

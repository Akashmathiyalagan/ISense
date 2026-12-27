export type DocumentStatusType =
  | 'Uploaded'
  | 'Pending'
  | 'Under Validation'
  | 'Under Review'
  | 'Verified'
  | 'Rejected'
  | 'Resubmission Required'
  | 'Replaced'
  | 'Missing';

export type ValidationDecisionStatus =
  | 'PROCESSING'
  | 'VALIDATION_PASSED'
  | 'VALIDATION_PASSED_WITH_WARNINGS'
  | 'ACTION_REQUIRED'
  | 'REJECTED_AS_UNSUITABLE'
  | 'MANUAL_REVIEW_REQUIRED'
  | 'AUTHENTICITY_NOT_VERIFIED'
  | 'EXTRACTION_FAILED';

export interface ExtractedFieldValue {
  value: string | null;
  sourcePage: number | null;
  supportingText: string | null;
  boundingLocation?: string | null;
  confidence: number;
  validationStatus: 'EXTRACTED' | 'MISSING';
}

export interface DocumentCorrectionEntry {
  field: string;
  originalExtractedValue: string | null;
  previousValue: string | null;
  correctedValue: string;
  correctedBy?: string;
  correctedAt: string;
  note?: string | null;
}

export interface DocumentIntelligence {
  pipelineVersion: string;
  processedAt: string;
  extraction: {
    extractionStatus: 'SUCCESS' | 'PARTIAL' | 'FAILED';
    pageCount: number;
    unreadablePages: number[];
    extractionLimitations: string[];
    securityWarnings: string[];
    ocrUsed: boolean;
  };
  classification: {
    predictedType: string;
    detectedSubType?: string | null;
    confidence: number;
    supportingEvidence: Array<{ signal: string; snippet: string }>;
    alternativeClassifications: Array<{ type: string; confidence: number }>;
    warnings: string[];
    isUnsuitable: boolean;
    unsuitableReason?: string | null;
    selectedCategory: string;
    categoryMatchesSelection: boolean;
  };
  extractedFields: Record<string, ExtractedFieldValue>;
  userCorrectedFields?: Record<string, string>;
  correctionHistory?: DocumentCorrectionEntry[];
  requirementMatch: {
    documentId?: string;
    applicationId?: string;
    requirementId?: string | null;
    requirementTitle?: string | null;
    isMatch: boolean;
    matchScore: number;
    matchedCriteria: string[];
    mismatches: string[];
    supportingEvidence: string[];
  };
  crossDocumentConsistency: {
    hasMaterialConflict: boolean;
    findings: Array<{
      field: string;
      status: string;
      severity: string;
      documentIds: string[];
      message: string;
    }>;
  };
  regulatoryValidation: {
    status: string;
    claimedStandards: string[];
    sources: Array<{
      sourceId: string;
      title?: string;
      version?: string;
      verificationStatus?: string;
      effectiveDate?: string;
      lastVerifiedDate?: string;
      isCatalogueMetadataOnly?: boolean;
      officialSourceUrl?: string;
    }>;
    note: string;
  };
  authenticityVerification: {
    authenticityStatus: string;
    contentValidation: string;
    digitalSignatureValidation: string;
    issuerVerification: string;
    officialRecordVerification: string;
    note: string;
  };
  decision: {
    validationStatus: ValidationDecisionStatus;
    canSatisfyRequirement: boolean;
    failedChecks: string[];
    warnings: string[];
    recommendedAction: string;
  };
}

export interface DocumentItem {
  id: string;
  applicationId: string;
  requirementId?: string | null;
  name: string;
  category: string;
  status: DocumentStatusType;
  uploadedAt?: string;
  fileName?: string;
  fileSize?: string;
  fileType?: string;
  verificationNote?: string;
  classificationWarning?: string | null;
  validationStatus?: ValidationDecisionStatus;
  detectedType?: string;
  intelligence?: DocumentIntelligence;
  isRequired: boolean;
}

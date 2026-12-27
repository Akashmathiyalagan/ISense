import React from 'react';
import { CheckCircle2, Clock, AlertTriangle, XCircle } from 'lucide-react';
import { DocumentStatusType, ValidationDecisionStatus } from '../../types/document';
import { Badge } from '../common/Badge';

interface DocumentStatusProps {
  status: DocumentStatusType;
  validationStatus?: ValidationDecisionStatus;
}

export const DocumentStatus: React.FC<DocumentStatusProps> = ({ status, validationStatus }) => {
  const renderPrimary = () => {
    switch (status) {
      case 'Verified':
        return (
          <Badge variant="success" icon={<CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />}>
            Verified
          </Badge>
        );
      case 'Uploaded':
        return (
          <Badge variant="blue" icon={<Clock className="w-3.5 h-3.5 text-blue-600" />}>
            Uploaded
          </Badge>
        );
      case 'Under Validation':
      case 'Under Review':
        return (
          <Badge variant="warning" icon={<Clock className="w-3.5 h-3.5 text-amber-600" />}>
            Under Review
          </Badge>
        );
      case 'Pending':
        return (
          <Badge variant="warning" icon={<Clock className="w-3.5 h-3.5 text-amber-600" />}>
            Pending
          </Badge>
        );
      case 'Rejected':
      case 'Resubmission Required':
      case 'Missing':
        return (
          <Badge variant="danger" icon={<XCircle className="w-3.5 h-3.5 text-rose-600" />}>
            {status}
          </Badge>
        );
      default:
        return <Badge variant="neutral">{status}</Badge>;
    }
  };

  const renderValidationBadge = () => {
    if (!validationStatus) return null;
    switch (validationStatus) {
      case 'VALIDATION_PASSED':
        return <Badge variant="success" size="sm">Checks Passed</Badge>;
      case 'VALIDATION_PASSED_WITH_WARNINGS':
        return <Badge variant="warning" size="sm">Passed w/ Warnings</Badge>;
      case 'REJECTED_AS_UNSUITABLE':
        return <Badge variant="danger" size="sm">Unsuitable</Badge>;
      case 'EXTRACTION_FAILED':
        return <Badge variant="danger" size="sm">Extraction Failed</Badge>;
      case 'ACTION_REQUIRED':
        return <Badge variant="danger" size="sm">Action Required</Badge>;
      case 'MANUAL_REVIEW_REQUIRED':
        return <Badge variant="warning" size="sm">Manual Review</Badge>;
      case 'AUTHENTICITY_NOT_VERIFIED':
        return <Badge variant="neutral" size="sm">Authenticity Unverified</Badge>;
      default:
        return <Badge variant="info" size="sm">{validationStatus}</Badge>;
    }
  };

  return (
    <div className="flex flex-col items-start gap-1">
      {renderPrimary()}
      {renderValidationBadge()}
    </div>
  );
};

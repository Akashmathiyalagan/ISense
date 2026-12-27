import React from 'react';
import { CheckCircle2, Circle, Clock, Upload, RefreshCw, XCircle, Trash2, FileText } from 'lucide-react';
import { ApplicationRequirement, RequirementDocumentStatus } from '../../types/application';
import { Badge } from '../common/Badge';

interface RequirementChecklistProps {
  requirements: ApplicationRequirement[];
  onActionClick?: (req: ApplicationRequirement) => void;
  onDeleteClick?: (req: ApplicationRequirement) => void;
}

function resolveStatuses(req: ApplicationRequirement): {
  docStatus: RequirementDocumentStatus;
  verifStatus: string;
} {
  if (req.documentStatus) {
    return {
      docStatus: req.documentStatus,
      verifStatus: req.verificationStatus || req.documentStatus,
    };
  }
  // Never treat a requirement without an uploaded file as completed/verified
  if (req.status === 'completed' && req.fileName) {
    return { docStatus: 'VERIFIED', verifStatus: 'VERIFIED' };
  }
  if (req.status === 'in_progress' && req.fileName) {
    return { docStatus: 'UNDER REVIEW', verifStatus: 'UNDER REVIEW' };
  }
  return { docStatus: 'NOT UPLOADED', verifStatus: 'NOT UPLOADED' };
}

export const RequirementChecklist: React.FC<RequirementChecklistProps> = ({
  requirements,
  onActionClick,
  onDeleteClick,
}) => {
  const verifiedCount = requirements.filter(
    (r) => resolveStatuses(r).docStatus === 'VERIFIED'
  ).length;
  const totalCount = requirements.length;

  return (
    <div className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-xs">
      {/* Header with progress summary */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-4 border-b border-slate-100 mb-4">
        <div>
          <h3 className="font-semibold text-slate-900 text-base">Requirement Checklist</h3>
          <p className="text-xs text-slate-500 mt-0.5">
            Compiled from configured BIS knowledge base standard schedule
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-slate-700 bg-slate-100 px-3 py-1 rounded-full border border-slate-200">
            {verifiedCount} / {totalCount} Verified
          </span>
        </div>
      </div>

      {/* Checklist items */}
      <div className="divide-y divide-slate-100">
        {requirements.map((req) => {
          const { docStatus, verifStatus } = resolveStatuses(req);
          const hasFile = Boolean(req.documentId && req.fileName && docStatus !== 'NOT UPLOADED');

          const renderIcon = () => {
            if (docStatus === 'VERIFIED') {
              return <CheckCircle2 className="w-5 h-5 text-emerald-600 fill-emerald-50" />;
            }
            if (docStatus === 'REJECTED') {
              return <XCircle className="w-5 h-5 text-rose-600" />;
            }
            if (docStatus === 'UNDER REVIEW' || docStatus === 'UPLOADED') {
              return <Clock className="w-5 h-5 text-blue-600" />;
            }
            return <Circle className="w-5 h-5 text-slate-400 stroke-[1.5]" />;
          };

          const renderDocBadge = () => {
            switch (docStatus) {
              case 'VERIFIED':
                return <Badge variant="success" size="sm">Verified</Badge>;
              case 'UNDER REVIEW':
                return <Badge variant="warning" size="sm">Under Review</Badge>;
              case 'UPLOADED':
                return <Badge variant="blue" size="sm">Uploaded</Badge>;
              case 'REJECTED':
                return <Badge variant="danger" size="sm">Rejected</Badge>;
              default:
                return <Badge variant="neutral" size="sm">Not Uploaded</Badge>;
            }
          };

          return (
            <div
              key={req.id}
              className="py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3 hover:bg-slate-50/60 p-2 rounded-lg transition-colors"
            >
              <div className="flex items-start gap-3 min-w-0">
                <div className="mt-0.5 shrink-0">{renderIcon()}</div>
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-sm font-semibold text-slate-900">
                      {req.title}
                    </span>
                    {renderDocBadge()}
                    {docStatus === 'UPLOADED' && (
                      <Badge variant="neutral" size="sm">
                        Verification: {verifStatus}
                      </Badge>
                    )}
                  </div>
                  <p className="text-xs text-slate-600 mt-1 leading-relaxed">{req.description}</p>

                  {hasFile && (
                    <div className="mt-2 inline-flex items-center gap-2 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] text-slate-700">
                      <FileText className="w-3.5 h-3.5 text-blue-600 shrink-0" />
                      <span className="font-medium truncate max-w-[220px]">{req.fileName}</span>
                      {req.uploadedAt && (
                        <span className="text-slate-400">
                          · {new Date(req.uploadedAt).toLocaleDateString()}
                        </span>
                      )}
                    </div>
                  )}

                  {docStatus === 'REJECTED' && req.verificationNote && (
                    <p className="mt-1 text-[11px] text-rose-700">{req.verificationNote}</p>
                  )}

                  <div className="mt-1.5 flex items-center gap-2 text-[11px] text-slate-400 flex-wrap">
                    <span className="bg-slate-100 px-2 py-0.5 rounded text-slate-600 font-mono text-[10px]">
                      {req.source}
                    </span>
                    {req.sectionRef && <span>• {req.sectionRef}</span>}
                  </div>
                </div>
              </div>

              {/* Action Buttons */}
              <div className="sm:shrink-0 ml-8 sm:ml-0 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => onActionClick && onActionClick(req)}
                  className={`inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1.5 rounded-lg border transition-colors ${
                    hasFile
                      ? 'border-slate-200 text-slate-700 hover:bg-slate-100 bg-white'
                      : 'border-blue-200 text-blue-700 bg-blue-50 hover:bg-blue-100'
                  }`}
                >
                  {hasFile ? (
                    <>
                      <RefreshCw className="w-3.5 h-3.5" />
                      <span>Replace Document</span>
                    </>
                  ) : (
                    <>
                      <Upload className="w-3.5 h-3.5" />
                      <span>Upload Document</span>
                    </>
                  )}
                </button>
                {hasFile && onDeleteClick && (
                  <button
                    type="button"
                    onClick={() => onDeleteClick(req)}
                    title="Delete uploaded document"
                    aria-label={`Delete ${req.fileName}`}
                    className="p-1.5 rounded-lg border border-slate-200 text-slate-500 hover:text-rose-600 hover:border-rose-200 hover:bg-rose-50 transition-colors"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};

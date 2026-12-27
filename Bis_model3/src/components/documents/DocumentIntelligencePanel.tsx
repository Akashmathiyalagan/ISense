import React, { useState } from 'react';
import { AlertTriangle, CheckCircle2, ShieldAlert, FileSearch, Edit3, RefreshCw, XCircle } from 'lucide-react';
import { DocumentItem } from '../../types/document';
import { documentApi } from '../../services/documentApi';
import { handleApiError } from '../../services/api';
import { Button } from '../common/Button';

interface DocumentIntelligencePanelProps {
  document: DocumentItem;
  onUpdated?: (updated: DocumentItem) => void;
}

export const DocumentIntelligencePanel: React.FC<DocumentIntelligencePanelProps> = ({
  document,
  onUpdated,
}) => {
  const intel = document.intelligence;
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [isEditingMeta, setIsEditingMeta] = useState(false);
  const [corrections, setCorrections] = useState<Record<string, string>>({});
  const [correctionNote, setCorrectionNote] = useState('');
  const [savingMeta, setSavingMeta] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleAnalyze = async () => {
    setIsAnalyzing(true);
    setError(null);
    try {
      const updated = await documentApi.analyzeDocument(document.id);
      onUpdated?.(updated);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setIsAnalyzing(false);
    }
  };

  const handleSaveCorrections = async () => {
    const nonEmpty: Record<string, string> = {};
    Object.entries(corrections).forEach(([k, v]) => {
      if (v.trim()) nonEmpty[k] = v.trim();
    });
    if (Object.keys(nonEmpty).length === 0) {
      setError('Enter at least one corrected field value.');
      return;
    }
    setSavingMeta(true);
    setError(null);
    try {
      const updated = await documentApi.correctDocumentMetadata(document.id, nonEmpty, correctionNote || undefined);
      setIsEditingMeta(false);
      setCorrectionNote('');
      onUpdated?.(updated);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setSavingMeta(false);
    }
  };

  if (!intel) {
    return (
      <div className="p-4 bg-slate-50 rounded-xl border border-slate-200 space-y-3 text-xs">
        <p className="text-slate-600">
          Automated document intelligence has not been run on this document yet.
        </p>
        {error && <p className="text-rose-600">{error}</p>}
        <Button size="sm" variant="secondary" onClick={handleAnalyze} disabled={isAnalyzing}>
          <RefreshCw className={`w-3.5 h-3.5 mr-1.5 ${isAnalyzing ? 'animate-spin' : ''}`} />
          {isAnalyzing ? 'Analyzing...' : 'Run Automated Validation'}
        </Button>
      </div>
    );
  }

  const { extraction, classification, extractedFields, userCorrectedFields, correctionHistory, requirementMatch, authenticityVerification, decision } = intel;

  return (
    <div className="space-y-4 text-xs text-slate-700">
      {error && (
        <div className="p-2.5 bg-rose-50 border border-rose-200 text-rose-700 rounded-lg">
          {error}
        </div>
      )}

      {/* Decision Banner */}
      <div className={`p-3.5 rounded-xl border ${
        decision.failedChecks.length > 0
          ? 'bg-rose-50 border-rose-200 text-rose-900'
          : decision.warnings.length > 0
          ? 'bg-amber-50 border-amber-200 text-amber-900'
          : 'bg-emerald-50 border-emerald-200 text-emerald-900'
      }`}>
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold">
            {decision.failedChecks.length > 0 ? (
              <XCircle className="w-4 h-4 text-rose-600 shrink-0" />
            ) : decision.warnings.length > 0 ? (
              <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
            ) : (
              <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
            )}
            <span>Validation Status: {decision.validationStatus}</span>
          </div>
          <Button size="sm" variant="secondary" onClick={handleAnalyze} disabled={isAnalyzing}>
            <RefreshCw className={`w-3 h-3 mr-1 ${isAnalyzing ? 'animate-spin' : ''}`} />
            Re-run
          </Button>
        </div>
        <p className="mt-1.5 leading-relaxed">{decision.recommendedAction}</p>
        {decision.failedChecks.length > 0 && (
          <ul className="mt-2 list-disc list-inside space-y-0.5 text-rose-800">
            {decision.failedChecks.map((fc, idx) => (
              <li key={idx}>{fc}</li>
            ))}
          </ul>
        )}
        {decision.warnings.length > 0 && (
          <ul className="mt-2 list-disc list-inside space-y-0.5 text-amber-800">
            {decision.warnings.map((w, idx) => (
              <li key={idx}>{w}</li>
            ))}
          </ul>
        )}
      </div>

      {/* Classification & Extraction Overview */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="p-3 bg-slate-50 rounded-lg border border-slate-200 space-y-1">
          <div className="flex items-center gap-1.5 font-semibold text-slate-900">
            <FileSearch className="w-3.5 h-3.5 text-blue-600" />
            <span>Detected Classification</span>
          </div>
          <p className="text-slate-800 font-medium">{classification.predictedType}</p>
          <p className="text-slate-500">
            Confidence: {Math.round((classification.confidence || 0) * 100)}% • Extraction: {extraction.extractionStatus} ({extraction.pageCount} pg{extraction.ocrUsed ? ', OCR' : ''})
          </p>
        </div>

        <div className="p-3 bg-slate-50 rounded-lg border border-slate-200 space-y-1">
          <div className="flex items-center gap-1.5 font-semibold text-slate-900">
            <ShieldAlert className="w-3.5 h-3.5 text-amber-600" />
            <span>Authenticity & Regulatory</span>
          </div>
          <p className="font-medium text-slate-800">{authenticityVerification.authenticityStatus}</p>
          <p className="text-slate-500 leading-snug">{authenticityVerification.note}</p>
        </div>
      </div>

      {/* Requirement Match */}
      {requirementMatch && (
        <div className="p-3 bg-slate-50 rounded-lg border border-slate-200 space-y-1">
          <p className="font-semibold text-slate-900">
            Requirement Match ({requirementMatch.isMatch ? 'Aligned' : 'Mismatch'} • Score {Math.round(requirementMatch.matchScore * 100)}%)
          </p>
          {requirementMatch.matchedCriteria.length > 0 && (
            <p className="text-emerald-700">{requirementMatch.matchedCriteria.join(' • ')}</p>
          )}
          {requirementMatch.mismatches.length > 0 && (
            <p className="text-rose-700">{requirementMatch.mismatches.join(' • ')}</p>
          )}
        </div>
      )}

      {/* Extracted Fields + Metadata Correction */}
      <div className="p-3 bg-white rounded-lg border border-slate-200 space-y-2">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-slate-900">Extracted Fields</span>
          <button
            type="button"
            onClick={() => {
              const init: Record<string, string> = {};
              Object.entries(extractedFields || {}).forEach(([k, v]) => {
                init[k] = userCorrectedFields?.[k] ?? v.value ?? '';
              });
              setCorrections(init);
              setIsEditingMeta((prev) => !prev);
            }}
            className="text-blue-600 hover:text-blue-700 font-medium inline-flex items-center gap-1"
          >
            <Edit3 className="w-3 h-3" />
            {isEditingMeta ? 'Cancel Edit' : 'Correct Metadata'}
          </button>
        </div>

        <div className="divide-y divide-slate-100">
          {Object.entries(extractedFields || {}).map(([key, field]) => {
            const corrected = userCorrectedFields?.[key];
            return (
              <div key={key} className="py-1.5 flex flex-col sm:flex-row sm:items-center justify-between gap-1">
                <span className="text-slate-500 font-medium">{key}</span>
                {isEditingMeta ? (
                  <input
                    type="text"
                    value={corrections[key] ?? ''}
                    onChange={(e) => setCorrections((prev) => ({ ...prev, [key]: e.target.value }))}
                    className="px-2 py-1 border border-slate-300 rounded text-xs w-full sm:w-64"
                    placeholder="Enter corrected value"
                  />
                ) : (
                  <div className="text-right">
                    <span className="font-semibold text-slate-900">
                      {corrected || field.value || 'Missing'}
                    </span>
                    {corrected && field.value && corrected !== field.value && (
                      <span className="ml-1.5 text-[10px] text-amber-700">(orig: {field.value})</span>
                    )}
                    {field.sourcePage && (
                      <span className="ml-1.5 text-[10px] text-slate-400">p.{field.sourcePage}</span>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>

        {isEditingMeta && (
          <div className="pt-2 space-y-2 border-t border-slate-100">
            <input
              type="text"
              value={correctionNote}
              onChange={(e) => setCorrectionNote(e.target.value)}
              placeholder="Reason for correction (optional)"
              className="w-full px-2.5 py-1.5 border border-slate-300 rounded text-xs"
            />
            <Button size="sm" variant="primary" onClick={handleSaveCorrections} disabled={savingMeta}>
              {savingMeta ? 'Saving...' : 'Save Metadata Correction'}
            </Button>
          </div>
        )}

        {correctionHistory && correctionHistory.length > 0 && (
          <div className="pt-2 border-t border-slate-100 text-[11px] text-slate-500">
            <span className="font-semibold text-slate-700">Correction History:</span>{' '}
            {correctionHistory.length} edit(s) recorded (original extracted values preserved).
          </div>
        )}
      </div>
    </div>
  );
};

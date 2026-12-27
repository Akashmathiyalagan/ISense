import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  ExternalLink,
  FileSearch,
  Info,
  LoaderCircle,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import { apiClient, handleApiError } from '../../services/api';
import { Button } from '../common/Button';
import type { ProductSuggestion, StandardSuggestion } from '../common/ProductAutocompleteInput';
import { BIS_STANDARDS_CATALOG, DetectedStandard } from '../../utils/bisMatcher';

export type ApplicabilityStatus =
  | 'Confirmed applicable'
  | 'Potentially applicable'
  | 'Not applicable'
  | 'Insufficient evidence';

export interface QuestionField {
  id: string;
  label: string;
  type: 'single_select' | 'multi_select' | 'text';
  required: boolean;
  options?: string[];
  helpText?: string;
}

export interface CandidateStandard {
  is_number?: string;
  title?: string;
  technical_department?: string;
  sectional_committee?: string;
  standard_type?: string;
  published_on?: string;
  source_url?: string;
  evidence_level?: string;
  applicability?: string;
}

export interface ScopeEvidence {
  standard_code?: string;
  standard_title?: string;
  clause?: string;
  text?: string;
  source_url?: string;
}

export interface QuestionnaireSchema {
  product: string;
  title: string;
  description: string;
  fields: QuestionField[];
  candidateStandards?: CandidateStandard[];
  scopeEvidence?: ScopeEvidence[];
  revisionPolicy?: string;
  conversationId?: string;
}

export interface AssessmentResult {
  content?: string;
  sources?: Array<{
    title?: string;
    source?: string;
    url?: string;
    sourceUrl?: string;
    standard_code?: string;
    documentRef?: string;
    clause?: string;
    section?: string;
  }>;
  confidence?: number;
  insufficient_evidence?: boolean;
  warnings?: string[];
  conversationId?: string;
}

export interface UnifiedCandidateRow {
  standardCode: string;
  standardTitle: string;
  editionYear: string;
  scope: string;
  evidenceSource: string;
  applicability: ApplicabilityStatus;
  sourceUrl?: string;
}

interface AIResearchStepProps {
  productName: string;
  productCategory: string;
  manufacturer: string;
  countryOfOrigin: string;
  description: string;
  selectedSuggestion: ProductSuggestion | null;
  detectedStandard: DetectedStandard;
  onSelectStandard: (std: DetectedStandard) => void;
  schema: QuestionnaireSchema | null;
  onSchemaChange: (schema: QuestionnaireSchema | null) => void;
  answers: Record<string, string | string[]>;
  onAnswersChange: (answers: Record<string, string | string[]>) => void;
  assessmentResult: AssessmentResult | null;
  onAssessmentResultChange: (res: AssessmentResult | null) => void;
  conversationId: string;
  onConversationIdChange: (id: string) => void;
  onBack: () => void;
  onNext: () => void;
}

function normalizeCode(code: string): string {
  return (code || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
}

function extractEditionYear(code: string, publishedOn?: string): string {
  const yearMatch = (code || '').match(/:\s*(19\d{2}|20\d{2})/);
  if (yearMatch) return yearMatch[1];
  if (publishedOn) {
    const pubMatch = publishedOn.match(/(19\d{2}|20\d{2})/);
    if (pubMatch) return pubMatch[1];
  }
  return 'Verify edition';
}

function mapApplicabilityLabel(raw?: string, verification?: string): ApplicabilityStatus {
  const v = (raw || '').toUpperCase();
  if (v === 'CONFIRMED APPLICABLE' || verification === 'verified_regulatory_mapping') {
    return 'Confirmed applicable';
  }
  if (v === 'NOT APPLICABLE') return 'Not applicable';
  if (v === 'INSUFFICIENT EVIDENCE' || verification === 'requires_scope_confirmation') {
    return 'Insufficient evidence';
  }
  return 'Potentially applicable';
}

const APPLICABILITY_BADGE_CLASS: Record<ApplicabilityStatus, string> = {
  'Confirmed applicable': 'bg-emerald-50 text-emerald-700 border-emerald-200',
  'Potentially applicable': 'bg-blue-50 text-blue-700 border-blue-200',
  'Not applicable': 'bg-slate-100 text-slate-600 border-slate-200',
  'Insufficient evidence': 'bg-amber-50 text-amber-800 border-amber-200',
};

export const AIResearchStep: React.FC<AIResearchStepProps> = ({
  productName,
  productCategory,
  manufacturer,
  countryOfOrigin,
  description,
  selectedSuggestion,
  detectedStandard,
  onSelectStandard,
  schema,
  onSchemaChange,
  answers,
  onAnswersChange,
  assessmentResult,
  onAssessmentResultChange,
  conversationId,
  onConversationIdChange,
  onBack,
  onNext,
}) => {
  const [loadingResearch, setLoadingResearch] = useState(false);
  const [loadingAnalysis, setLoadingAnalysis] = useState(false);
  const [error, setError] = useState('');
  const activeRequestIdRef = useRef(0);

  // Fetch questionnaire + RAG scope evidence + catalogue candidates once per product
  useEffect(() => {
    const clean = productName.trim();
    if (!clean) return;
    if (schema && schema.product.toLowerCase() === clean.toLowerCase()) {
      return;
    }

    const requestId = ++activeRequestIdRef.current;
    const controller = new AbortController();
    setLoadingResearch(true);
    setError('');

    const nextConvId = conversationId || `app-assessment-${Date.now()}`;
    apiClient
      .post<QuestionnaireSchema>(
        '/api/ai/product-questionnaire',
        { product: clean, conversationId: nextConvId },
        { signal: controller.signal }
      )
      .then((res) => {
        if (controller.signal.aborted || activeRequestIdRef.current !== requestId) return;
        onSchemaChange(res.data);
        if (res.data.conversationId) {
          onConversationIdChange(res.data.conversationId);
        } else if (!conversationId) {
          onConversationIdChange(nextConvId);
        }
      })
      .catch((err: any) => {
        if (err?.name === 'CanceledError' || err?.code === 'ERR_CANCELED' || controller.signal.aborted) {
          return;
        }
        if (activeRequestIdRef.current !== requestId) return;
        setError(handleApiError(err));
      })
      .finally(() => {
        if (!controller.signal.aborted && activeRequestIdRef.current === requestId) {
          setLoadingResearch(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [productName]);

  const missingInfo = useMemo(() => {
    const missing: string[] = [];
    if (!productCategory.trim()) missing.push('Product Category');
    if (!manufacturer.trim()) missing.push('Manufacturer / Brand');
    if (!countryOfOrigin.trim()) missing.push('Country of Origin');
    if (!description.trim()) missing.push('Technical Specifications / Intended Use');
    return missing;
  }, [productCategory, manufacturer, countryOfOrigin, description]);

  const candidateRows = useMemo<UnifiedCandidateRow[]>(() => {
    const rows: UnifiedCandidateRow[] = [];
    const seen = new Set<string>();

    const addRow = (row: UnifiedCandidateRow) => {
      const norm = normalizeCode(row.standardCode);
      if (!norm || seen.has(norm)) return;
      seen.add(norm);
      rows.push(row);
    };

    // 1. Autocomplete / verified regulatory mappings
    (selectedSuggestion?.applicableStandards || []).forEach((std: StandardSuggestion) => {
      const catalogMatch = BIS_STANDARDS_CATALOG.find(
        (c) => normalizeCode(c.standardCode) === normalizeCode(std.standardCode)
      );
      addRow({
        standardCode: std.standardCode,
        standardTitle: std.standardTitle || catalogMatch?.standardTitle || 'Indian Standard',
        editionYear: extractEditionYear(std.standardCode),
        scope:
          catalogMatch?.scopeSummary ||
          'Preliminary regulatory mapping candidate — verify scope against product specifications.',
        evidenceSource:
          std.verification === 'verified_regulatory_mapping'
            ? 'Verified Regulatory Mapping'
            : std.verification === 'catalogue_metadata_only'
            ? 'BIS Catalogue Metadata (unconfirmed)'
            : 'Preliminary Mapping Candidate',
        applicability: mapApplicabilityLabel(std.applicability, std.verification),
        sourceUrl: std.sourceUrl,
      });
    });

    // 2. Indexed RAG scope evidence chunks
    (schema?.scopeEvidence || []).forEach((ev) => {
      if (!ev.standard_code) return;
      addRow({
        standardCode: ev.standard_code,
        standardTitle: ev.standard_title || 'Indexed BIS Standard',
        editionYear: extractEditionYear(ev.standard_code),
        scope: (ev.text || '').slice(0, 240) + ((ev.text || '').length > 240 ? '…' : ''),
        evidenceSource: `Indexed Regulatory Evidence${ev.clause ? ` (${ev.clause})` : ''}`,
        applicability: 'Potentially applicable',
        sourceUrl: ev.source_url,
      });
    });

    // 3. BIS Published Standards Catalogue candidates (metadata only — never confirmed)
    (schema?.candidateStandards || []).slice(0, 8).forEach((cand) => {
      if (!cand.is_number || !cand.title) return;
      addRow({
        standardCode: cand.is_number,
        standardTitle: cand.title,
        editionYear: extractEditionYear(cand.is_number, cand.published_on),
        scope: cand.technical_department
          ? `Department: ${cand.technical_department}${cand.sectional_committee ? ` · ${cand.sectional_committee}` : ''}`
          : 'Catalogue metadata only — scope not verified from full standard text.',
        evidenceSource: 'BIS Catalogue Metadata (not legal proof)',
        applicability: 'Insufficient evidence',
        sourceUrl: cand.source_url,
      });
    });

    // 4. Local bisMatcher match if supported
    if (detectedStandard.standardCode !== 'Under Determination') {
      addRow({
        standardCode: detectedStandard.standardCode,
        standardTitle: detectedStandard.standardTitle,
        editionYear: extractEditionYear(detectedStandard.standardCode),
        scope: detectedStandard.scopeSummary,
        evidenceSource: 'ISense Standard Knowledge Base',
        applicability: 'Potentially applicable',
      });
    }

    return rows;
  }, [selectedSuggestion, schema, detectedStandard]);

  const setAnswer = (id: string, value: string | string[]) => {
    onAnswersChange({ ...answers, [id]: value });
  };

  const runDeepAnalysis = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!schema) return;

    const missingReq = schema.fields.find(
      (f) =>
        f.required &&
        (answers[f.id] === undefined ||
          answers[f.id] === '' ||
          (Array.isArray(answers[f.id]) && (answers[f.id] as string[]).length === 0))
    );
    if (missingReq) {
      setError(`Please answer: ${missingReq.label}`);
      return;
    }

    const requestId = ++activeRequestIdRef.current;
    setLoadingAnalysis(true);
    setError('');

    const formattedAnswers = schema.fields
      .map((f) => {
        const val = answers[f.id];
        return `- ${f.label}: ${Array.isArray(val) ? val.join(', ') : val || 'Not provided'}`;
      })
      .join('\n');

    const candidateSummary = (schema.candidateStandards || [])
      .slice(0, 10)
      .map((c) => `- ${c.is_number}: ${c.title} (catalogue candidate only; applicability unconfirmed)`)
      .join('\n');

    const evidenceSummary = (schema.scopeEvidence || [])
      .slice(0, 8)
      .map(
        (ev) =>
          `- ${ev.standard_code || 'Unlabelled'} — ${ev.standard_title || ''}; ${ev.clause || 'scope'}: ${(ev.text || '').slice(0, 700)}; source: ${ev.source_url || 'not supplied'}`
      )
      .join('\n');

    const message = [
      'Perform a preliminary, evidence-grounded BIS product-scope assessment using the existing knowledge base.',
      `Product: ${productName}`,
      `Category: ${productCategory || 'Unspecified'}`,
      `Technical description: ${description || 'Not provided'}`,
      'Product facts supplied by the applicant:',
      formattedAnswers,
      'Catalogue candidates to investigate (not confirmed applicable standards):',
      candidateSummary || 'No catalogue candidate list was returned.',
      'Retrieved scope evidence:',
      evidenceSummary || 'No scope evidence was returned with the questionnaire.',
      'Compare the scope and intended use of each plausible candidate. Distinguish confirmed applicable, potentially applicable, not applicable, and insufficient evidence. Distinguish mandatory QCO / CRS / ISI schemes from voluntary or unverified requirements. Cite available source names, clauses, and URLs. Do not invent revisions, clauses, or legal status. If evidence is insufficient, state what is missing and ask a focused next question. This is preliminary guidance, not an official BIS decision.',
    ].join('\n\n');

    try {
      const res = await apiClient.post<AssessmentResult>('/api/ai/chat', {
        message,
        conversationId: schema.conversationId || conversationId || undefined,
      });
      if (activeRequestIdRef.current !== requestId) return;
      onAssessmentResultChange(res.data);
    } catch (err) {
      if (activeRequestIdRef.current !== requestId) return;
      setError(handleApiError(err));
    } finally {
      if (activeRequestIdRef.current === requestId) {
        setLoadingAnalysis(false);
      }
    }
  };

  const handleConfirmCandidate = (row: UnifiedCandidateRow) => {
    const existing = BIS_STANDARDS_CATALOG.find(
      (c) => normalizeCode(c.standardCode) === normalizeCode(row.standardCode)
    );
    if (existing) {
      onSelectStandard(existing);
      return;
    }
    onSelectStandard({
      standardCode: row.standardCode,
      standardTitle: row.standardTitle,
      category: productCategory || 'General',
      scheme:
        row.applicability === 'Confirmed applicable'
          ? 'Verify CRS / ISI Mark Scheme Applicability'
          : 'Requires Regulatory Scope Verification',
      division: 'BIS Technical Division',
      scopeSummary: row.scope,
      checklist: [
        `Product Safety / Performance Test Report (${row.standardCode})`,
        'Manufacturing & Quality Control Plan (QAP)',
        'Product Marking & Labelling Artwork',
      ],
    });
  };

  const confidenceDisplay = useMemo(() => {
    if (assessmentResult) {
      if (assessmentResult.insufficient_evidence) return 'Insufficient evidence (0%)';
      const pct = Math.round((assessmentResult.confidence ?? 0) * 100);
      return `${pct}% (RAG + Gemini grounded)`;
    }
    if (candidateRows.some((r) => r.applicability === 'Confirmed applicable')) {
      return 'Preliminary match (run AI analysis for full scope check)';
    }
    return 'Pending verification / clarification';
  }, [assessmentResult, candidateRows]);

  return (
    <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-xs space-y-6">
      <div className="border-b border-slate-100 pb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold text-slate-900">
            Step 2: AI Research &amp; BIS Analysis
          </h3>
          <p className="text-xs text-slate-500 mt-0.5">
            Product classification, candidate BIS standards, scope evidence, and regulatory applicability assessment.
          </p>
        </div>
        {loadingResearch && (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 px-3 py-1 text-xs font-medium text-blue-700 border border-blue-200">
            <LoaderCircle className="w-3.5 h-3.5 animate-spin" />
            Retrieving BIS evidence…
          </span>
        )}
      </div>

      {error && (
        <div role="alert" className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
          <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {/* A. Product Classification Summary */}
      <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-700">
            <FileSearch className="w-4 h-4 text-blue-600" />
            <span>A. Product Classification</span>
          </div>
          <span className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700">
            Confidence: {confidenceDisplay}
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Identified Product Type</span>
            <span className="font-semibold text-slate-900">
              {selectedSuggestion?.productName || productName}
            </span>
          </div>
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Product Category</span>
            <span className="font-semibold text-slate-900">
              {productCategory || 'Unspecified'}
            </span>
          </div>
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Intended Application</span>
            <span className="font-medium text-slate-700 line-clamp-2">
              {description || 'Not yet specified'}
            </span>
          </div>
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Missing Information</span>
            <span className="font-medium text-amber-700">
              {missingInfo.length ? missingInfo.join(', ') : 'None flagged'}
            </span>
          </div>
        </div>
      </div>

      {/* Product Clarification Questionnaire (from /api/ai/product-questionnaire) */}
      {schema && schema.fields?.length > 0 && (
        <form onSubmit={runDeepAnalysis} className="rounded-xl border border-blue-200/80 bg-blue-50/40 p-4 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h4 className="text-xs font-semibold uppercase tracking-wider text-blue-800 flex items-center gap-1.5">
                <Sparkles className="w-3.5 h-3.5 text-blue-600" />
                {schema.title || `Clarify Scope & Specifications for ${productName}`}
              </h4>
              <p className="text-xs text-slate-600 mt-1">{schema.description}</p>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {schema.fields.map((field) => {
              const val = answers[field.id];
              return (
                <div key={field.id} className="bg-white rounded-lg border border-slate-200 p-3 space-y-1.5">
                  <label className="block text-xs font-semibold text-slate-800">
                    {field.label} {field.required && <span className="text-rose-500">*</span>}
                  </label>
                  {field.helpText && (
                    <p className="text-[11px] text-slate-500">{field.helpText}</p>
                  )}
                  {field.type === 'single_select' && field.options?.length ? (
                    <select
                      value={typeof val === 'string' ? val : ''}
                      onChange={(e) => setAnswer(field.id, e.target.value)}
                      className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    >
                      <option value="">Select an option…</option>
                      {field.options.map((opt) => (
                        <option key={opt} value={opt}>
                          {opt}
                        </option>
                      ))}
                    </select>
                  ) : field.type === 'multi_select' && field.options?.length ? (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {field.options.map((opt) => {
                        const selected = Array.isArray(val) && val.includes(opt);
                        return (
                          <button
                            key={opt}
                            type="button"
                            onClick={() => {
                              const prev = Array.isArray(val) ? val : [];
                              setAnswer(
                                field.id,
                                selected ? prev.filter((x) => x !== opt) : [...prev, opt]
                              );
                            }}
                            className={`rounded-md border px-2 py-1 text-[11px] font-medium transition ${
                              selected
                                ? 'bg-blue-600 text-white border-blue-600'
                                : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
                            }`}
                          >
                            {opt}
                          </button>
                        );
                      })}
                    </div>
                  ) : (
                    <input
                      type="text"
                      value={typeof val === 'string' ? val : ''}
                      onChange={(e) => setAnswer(field.id, e.target.value)}
                      placeholder="Enter details…"
                      className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                  )}
                </div>
              );
            })}
          </div>

          <div className="flex justify-end">
            <Button
              type="submit"
              variant="primary"
              isLoading={loadingAnalysis}
              icon={<Sparkles className="w-4 h-4" />}
            >
              {assessmentResult ? 'Re-run AI & RAG Analysis' : 'Run AI & RAG Analysis'}
            </Button>
          </div>
        </form>
      )}

      {/* B. Candidate Standards */}
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-700">
            B. Candidate Standards ({candidateRows.length})
          </h4>
          <span className="text-[11px] text-slate-500">
            Select a standard below to confirm it for this application
          </span>
        </div>

        {candidateRows.length === 0 ? (
          <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-4 text-xs text-amber-900 flex items-start gap-2.5">
            <Info className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
            <div>
              <strong>Insufficient Evidence:</strong> No verified BIS standard matched{' '}
              <strong>"{productName}"</strong> automatically. Complete the clarification questions above or select a standard manually below.
            </div>
          </div>
        ) : (
          <div className="space-y-2.5">
            {candidateRows.map((row) => {
              const isSelected =
                normalizeCode(detectedStandard.standardCode) === normalizeCode(row.standardCode);
              return (
                <div
                  key={row.standardCode}
                  className={`rounded-xl border p-3.5 transition ${
                    isSelected
                      ? 'border-blue-500 bg-blue-50/50 ring-1 ring-blue-500/20'
                      : 'border-slate-200 bg-white hover:border-slate-300'
                  }`}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="space-y-1 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-xs font-bold text-slate-900">
                          {row.standardCode}
                        </span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                          {row.editionYear}
                        </span>
                        <span
                          className={`rounded border px-2 py-0.5 text-[10px] font-semibold ${APPLICABILITY_BADGE_CLASS[row.applicability]}`}
                        >
                          {row.applicability}
                        </span>
                      </div>
                      <p className="text-xs font-semibold text-slate-800">{row.standardTitle}</p>
                      <p className="text-[11px] text-slate-600 leading-relaxed">{row.scope}</p>
                      <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-500 pt-0.5">
                        <span>Evidence source: {row.evidenceSource}</span>
                        {row.sourceUrl && (
                          <a
                            href={row.sourceUrl}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-blue-600 hover:underline"
                          >
                            Source <ExternalLink className="w-2.5 h-2.5" />
                          </a>
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleConfirmCandidate(row)}
                      className={`shrink-0 rounded-lg px-3 py-1.5 text-xs font-semibold border transition ${
                        isSelected
                          ? 'bg-blue-600 text-white border-blue-600'
                          : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-50'
                      }`}
                    >
                      {isSelected ? 'Confirmed' : 'Select Standard'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Manual / Custom Standard Override */}
        <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-xs space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-slate-700">Confirm or Override Applicable Standard</span>
            <span className="text-[11px] text-slate-500">
              Current selection: <strong>{detectedStandard.standardCode}</strong>
            </span>
          </div>
          <select
            value={
              BIS_STANDARDS_CATALOG.some((s) => s.standardCode === detectedStandard.standardCode)
                ? detectedStandard.standardCode
                : 'Under Determination'
            }
            onChange={(e) => {
              const found = BIS_STANDARDS_CATALOG.find((s) => s.standardCode === e.target.value);
              if (found) onSelectStandard(found);
            }}
            className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            {BIS_STANDARDS_CATALOG.map((std) => (
              <option key={std.standardCode} value={std.standardCode}>
                {std.standardCode} — {std.standardTitle}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* C. Regulatory Assessment & AI Evidence Output */}
      <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-700">
          <ShieldCheck className="w-4 h-4 text-blue-600" />
          <span>C. Regulatory Assessment</span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Selected BIS Standard</span>
            <span className="font-semibold text-slate-900">
              {detectedStandard.standardCode} — {detectedStandard.standardTitle}
            </span>
          </div>
          <div className="bg-white rounded-lg border border-slate-200 p-2.5">
            <span className="text-[11px] text-slate-400 block">Scheme / QCO / Certification Path</span>
            <span className="font-semibold text-slate-900">{detectedStandard.scheme}</span>
          </div>
        </div>

        {assessmentResult && (
          <div className="bg-white rounded-lg border border-slate-200 p-3.5 space-y-2.5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
              <span className="font-semibold text-slate-800">RAG &amp; Gemini Regulatory Analysis</span>
              {assessmentResult.insufficient_evidence ? (
                <span className="rounded border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                  Insufficient Evidence
                </span>
              ) : (
                <span className="rounded border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                  Evidence-Grounded
                </span>
              )}
            </div>
            <div className="whitespace-pre-wrap text-slate-700 leading-relaxed">
              {assessmentResult.content}
            </div>
            {assessmentResult.warnings && assessmentResult.warnings.length > 0 && (
              <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-2.5 text-[11px] text-amber-900">
                <strong>Requires Further Verification:</strong> {assessmentResult.warnings.join(' · ')}
              </div>
            )}
            {assessmentResult.sources && assessmentResult.sources.length > 0 && (
              <div className="pt-1 border-t border-slate-100">
                <span className="text-[11px] font-semibold text-slate-600 block mb-1">
                  Cited Sources:
                </span>
                <div className="flex flex-wrap gap-1.5">
                  {assessmentResult.sources.map((src, i) => (
                    <span
                      key={i}
                      className="inline-flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 text-[10px] text-slate-700"
                    >
                      <CheckCircle2 className="w-3 h-3 text-blue-600" />
                      {src.documentRef || src.standard_code || src.title || src.source}
                      {src.clause || src.section ? ` (${src.clause || src.section})` : ''}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        <div className="p-3 rounded-lg bg-amber-50/70 border border-amber-200/90 text-xs text-amber-900 flex items-start gap-2">
          <AlertCircle className="w-4 h-4 text-amber-700 shrink-0 mt-0.5" />
          <div className="leading-relaxed">
            <strong>Statutory Notice:</strong> AI-assisted analysis and preliminary standard suggestions are not an official BIS decision. Compulsory certification, QCO applicability, and license approvals rest solely with the Bureau of Indian Standards.
          </div>
        </div>
      </div>

      <div className="flex justify-between pt-4 border-t border-slate-100">
        <Button variant="outline" onClick={onBack} icon={<ArrowLeft className="w-4 h-4" />}>
          Back
        </Button>
        <Button
          variant="primary"
          onClick={onNext}
          icon={<ArrowRight className="w-4 h-4" />}
          iconPosition="right"
        >
          Proceed to Requirements
        </Button>
      </div>
    </div>
  );
};

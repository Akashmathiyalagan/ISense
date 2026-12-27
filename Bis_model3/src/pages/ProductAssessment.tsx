import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiClient, handleApiError } from '../services/api';
import {
  ArrowRight, ArrowLeft, CheckCircle2, ChevronDown, CircleHelp,
  FileSearch, LoaderCircle, RotateCcw, Search, ShieldAlert, Sparkles, X
} from 'lucide-react';

type StandardSuggestion = {
  standardCode: string;
  standardTitle?: string;
  verification: string;
  sourceUrl?: string;
};

type ProductSuggestion = {
  id: string;
  productName: string;
  category: string;
  manufacturer: string | null;
  countryOfOrigin: string | null;
  description: string;
  applicableStandards: StandardSuggestion[];
  certificationScheme: string | null;
  source: string;
  isVerified: boolean;
  fieldProvenance?: Record<string, string>;
};

type QuestionField = {
  id: string;
  label: string;
  type: 'radio' | 'checkbox' | 'text';
  options?: string[];
  required?: boolean;
  helpText?: string;
};

type CandidateStandard = {
  is_number?: string;
  title?: string;
  technical_department?: string;
  sectional_committee?: string;
  standard_type?: string;
  published_on?: string;
  source_url?: string;
  evidence_level?: string;
  applicability?: string;
};

type ScopeEvidence = {
  standard_code?: string;
  standard_title?: string;
  clause?: string;
  text?: string;
  source_url?: string;
};

type QuestionnaireSchema = {
  product: string;
  title: string;
  description: string;
  fields: QuestionField[];
  candidateStandards?: CandidateStandard[];
  scopeEvidence?: ScopeEvidence[];
  revisionPolicy?: string;
  conversationId?: string;
};

type AssessmentResult = {
  content?: string;
  sources?: Array<{ title?: string; source?: string; url?: string; standard_code?: string; clause?: string }>;
  confidence?: number;
  insufficient_evidence?: boolean;
  warnings?: string[];
  conversationId?: string;
};

const cx = (...parts: Array<string | false | undefined>) => parts.filter(Boolean).join(' ');

export const ProductAssessment: React.FC = () => {
  const [product, setProduct] = useState('');
  const [schema, setSchema] = useState<QuestionnaireSchema | null>(null);
  const [answers, setAnswers] = useState<Record<string, string | string[]>>({});
  const [loadingResearch, setLoadingResearch] = useState(false);
  const [loadingAssessment, setLoadingAssessment] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<AssessmentResult | null>(null);
  const [conversationId, setConversationId] = useState('');
  const [showRegistration, setShowRegistration] = useState(false);
  const [registrationBusy, setRegistrationBusy] = useState(false);
  const [registrationMessage, setRegistrationMessage] = useState('');
  const [manufacturer, setManufacturer] = useState('');
  const [countryOfOrigin, setCountryOfOrigin] = useState('');
  const [productCategory, setProductCategory] = useState('');
  const [technicalDescription, setTechnicalDescription] = useState('');
  const [certificationScheme, setCertificationScheme] = useState('');
  const [suggestedStandards, setSuggestedStandards] = useState<StandardSuggestion[]>([]);
  const [selectedSuggestion, setSelectedSuggestion] = useState<ProductSuggestion | null>(null);
  const [autoFilledFields, setAutoFilledFields] = useState<Record<string, string>>({});
  const [manuallyEditedFields, setManuallyEditedFields] = useState<Set<string>>(new Set());

  const [suggestions, setSuggestions] = useState<ProductSuggestion[]>([]);
  const [isSearchingSuggestions, setIsSearchingSuggestions] = useState(false);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [highlightedIndex, setHighlightedIndex] = useState(-1);
  const [autocompleteError, setAutocompleteError] = useState('');
  const autocompleteRef = useRef<HTMLDivElement | null>(null);
  const skipNextFetchRef = useRef(false);

  const [applicantName, setApplicantName] = useState('');
  const [applicantEmail, setApplicantEmail] = useState('');
  const [productPhotos, setProductPhotos] = useState<FileList | null>(null);
  const [productVideo, setProductVideo] = useState<File | null>(null);
  const resultRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (autocompleteRef.current && !autocompleteRef.current.contains(event.target as Node)) {
        setDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  useEffect(() => {
    if (skipNextFetchRef.current) {
      skipNextFetchRef.current = false;
      return;
    }

    const trimmed = product.trim();
    if (trimmed.length < 2) {
      setSuggestions([]);
      setIsSearchingSuggestions(false);
      setAutocompleteError('');
      setDropdownOpen(false);
      setHighlightedIndex(-1);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setIsSearchingSuggestions(true);
      setAutocompleteError('');
      setDropdownOpen(true);
      try {
        const res = await apiClient.get<{ suggestions?: ProductSuggestion[] }>(
          '/api/products/autocomplete',
          { params: { q: trimmed }, signal: controller.signal }
        );
        if (!controller.signal.aborted) {
          setSuggestions(res.data?.suggestions || []);
          setHighlightedIndex(-1);
        }
      } catch (err: any) {
        if (err?.name === 'CanceledError' || err?.code === 'ERR_CANCELED' || controller.signal.aborted) {
          return;
        }
        setSuggestions([]);
        setAutocompleteError('Suggestions temporarily unavailable. You can still type and research manually.');
      } finally {
        if (!controller.signal.aborted) {
          setIsSearchingSuggestions(false);
        }
      }
    }, 300);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [product]);

  const applySuggestion = (item: ProductSuggestion) => {
    skipNextFetchRef.current = true;
    setProduct(item.productName);
    setDropdownOpen(false);
    setHighlightedIndex(-1);
    setSelectedSuggestion(item);

    const isReplacement = Boolean(selectedSuggestion && selectedSuggestion.id !== item.id);
    const edited = isReplacement ? new Set<string>() : manuallyEditedFields;
    if (isReplacement) {
      setManuallyEditedFields(new Set());
    }

    const provenance = item.fieldProvenance || {};
    const nextAuto: Record<string, string> = {};

    if (!edited.has('productCategory')) {
      setProductCategory(item.category || '');
      if (item.category) nextAuto.productCategory = provenance.category || (item.isVerified ? 'verified' : 'ai_suggestion');
    }
    if (!edited.has('manufacturer')) {
      const verifiedMfg = item.manufacturer || '';
      setManufacturer(verifiedMfg);
      if (verifiedMfg) nextAuto.manufacturer = 'verified';
    }
    if (!edited.has('countryOfOrigin')) {
      const verifiedOrigin = item.countryOfOrigin || '';
      setCountryOfOrigin(verifiedOrigin);
      if (verifiedOrigin) nextAuto.countryOfOrigin = 'verified';
    }
    if (!edited.has('technicalDescription')) {
      setTechnicalDescription(item.description || '');
      if (item.description) nextAuto.technicalDescription = provenance.description || (item.isVerified ? 'verified' : 'ai_suggestion');
    }
    if (!edited.has('certificationScheme')) {
      setCertificationScheme(item.certificationScheme || '');
      if (item.certificationScheme) nextAuto.certificationScheme = provenance.certificationScheme || 'ai_suggestion';
    }

    setSuggestedStandards(item.applicableStandards || []);
    setAutoFilledFields(nextAuto);
  };

  const clearAutoFill = () => {
    setSelectedSuggestion(null);
    setProductCategory('');
    setManufacturer('');
    setCountryOfOrigin('');
    setTechnicalDescription('');
    setCertificationScheme('');
    setSuggestedStandards([]);
    setAutoFilledFields({});
    setManuallyEditedFields(new Set());
  };

  const handleFieldManualChange = (field: string, setter: (v: string) => void, value: string) => {
    setter(value);
    setManuallyEditedFields(prev => new Set(prev).add(field));
    setAutoFilledFields(prev => {
      const copy = { ...prev };
      delete copy[field];
      return copy;
    });
  };

  useEffect(() => {
    if (result) {
      resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [result]);

  const candidates = useMemo(() => {
    const list = schema?.candidateStandards?.length
      ? schema.candidateStandards
      : (schema as any)?.catalogue_candidates || [];
    const seen = new Set<string>();
    return list.filter((item: CandidateStandard) => {
      const key = String(item.is_number || '') + String(item.title || '');
      if (!item.is_number || !item.title || seen.has(key)) return false;
      seen.add(key);
      return true;
    }).slice(0, 12);
  }, [schema]);

  const setAnswer = (id: string, value: string | string[]) => {
    setAnswers(previous => ({ ...previous, [id]: value }));
  };

  const researchProduct = async (event: React.FormEvent) => {
    event.preventDefault();
    const cleanProduct = product.trim();
    if (!cleanProduct) {
      setError('Enter a product name to begin the assessment.');
      return;
    }
    setLoadingResearch(true);
    setError('');
    setResult(null);
    setSchema(null);
    setAnswers({});
    const nextConversationId = conversationId || `assessment-${Date.now()}`;
    try {
      const response = await apiClient.post<QuestionnaireSchema>('/api/ai/product-questionnaire', {
        product: cleanProduct,
        conversationId: nextConversationId,
      });
      setSchema(response.data);
      setConversationId(response.data.conversationId || nextConversationId);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoadingResearch(false);
    }
  };

  const submitAssessment = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!schema) return;
    const missing = schema.fields.find(field => field.required && (
      answers[field.id] === undefined ||
      answers[field.id] === '' ||
      (Array.isArray(answers[field.id]) && (answers[field.id] as string[]).length === 0)
    ));
    if (missing) {
      setError(`Please answer: ${missing.label}`);
      return;
    }

    setLoadingAssessment(true);
    setError('');
    const formattedAnswers = schema.fields.map(field => {
      const value = answers[field.id];
      return `- ${field.label}: ${Array.isArray(value) ? value.join(', ') : (value || 'Not provided')}`;
    }).join('\n');
    const candidateSummary = candidates.length
      ? candidates.map((item: CandidateStandard) => `- ${item.is_number}: ${item.title} (candidate only; applicability unconfirmed)`).join('\n')
      : 'No catalogue candidate list was returned.';
    const evidenceSummary = (schema.scopeEvidence || []).slice(0, 10).map(item =>
      `- ${item.standard_code || 'Unlabelled standard'} — ${item.standard_title || ''}; ${item.clause || 'scope excerpt'}: ${(item.text || '').slice(0, 800)}; source: ${item.source_url || 'not supplied'}`
    ).join('\n');
    const message = [
      'Perform a preliminary, evidence-grounded BIS product-scope assessment using the existing knowledge base.',
      `Product: ${schema.product}`,
      'Product facts supplied by the applicant:',
      formattedAnswers,
      'Catalogue candidates to investigate (not confirmed applicable standards):',
      candidateSummary,
      'Retrieved scope evidence:',
      evidenceSummary || 'No scope evidence was returned with the questionnaire.',
      'Compare the scope and intended use of each plausible candidate. Explain which standard(s) appear relevant, which can be ruled out or need more information, and why. Distinguish standard editions/amendments when evidence supports it. Cite the available source names, clauses and URLs. Do not invent revisions, clauses or legal status. Do not claim a standard is mandatory/current unless retrieved official evidence establishes that. If evidence is insufficient, state what is missing and ask a focused next question. This is preliminary guidance, not an official BIS decision.',
    ].join('\n\n');

    try {
      const response = await apiClient.post<AssessmentResult>('/api/ai/chat', {
        message,
        conversationId: schema.conversationId || conversationId || undefined,
      });
      setResult(response.data);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoadingAssessment(false);
    }
  };

  const registerProduct = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!schema) return;
    if (!productPhotos?.length || !productVideo) {
      setRegistrationMessage('Please upload at least one product photo and one product video.');
      return;
    }
    setRegistrationBusy(true);
    setRegistrationMessage('');
    try {
      const primaryStd = suggestedStandards[0];
      const createResponse = await apiClient.post('/api/applications', {
        productName: schema.product,
        productCategory: productCategory.trim() || schema.product,
        manufacturer,
        countryOfOrigin,
        description:
          technicalDescription.trim() ||
          `Product submitted through ISense assessment. Assessment summary: ${result?.content || 'Assessment completed'}`,
        standardCode: primaryStd?.standardCode || 'Under Determination',
        standardTitle: primaryStd?.standardTitle || 'Standard applicability under verification',
        applicantName,
        applicantEmail,
      });
      const appData = createResponse.data as any;
      const applicationId = appData.id || appData.application?.id;
      if (!applicationId) throw new Error('The application was created but no application ID was returned.');
      const uploadOne = async (file: File, category: string) => {
        const form = new FormData();
        form.append('file', file);
        form.append('applicationId', applicationId);
        form.append('category', category);
        await apiClient.post('/api/documents/upload', form, { headers: { 'Content-Type': 'multipart/form-data' } });
      };
      await Promise.all([
        ...Array.from(productPhotos).map(file => uploadOne(file, 'Product Photo')),
        uploadOne(productVideo, 'Product Video'),
      ]);
      setRegistrationMessage(`Product application ${applicationId} was created and the product media was uploaded successfully.`);
    } catch (err) {
      setRegistrationMessage(handleApiError(err));
    } finally {
      setRegistrationBusy(false);
    }
  };

  const reset = () => {
    setProduct('');
    setSchema(null);
    setAnswers({});
    setResult(null);
    setError('');
    setConversationId('');
    setShowRegistration(false);
    setRegistrationMessage('');
    setProductPhotos(null);
    setProductVideo(null);
    clearAutoFill();
  };

  return (
    <div className="min-h-full -m-4 sm:-m-6 lg:-m-8 bg-slate-50 text-slate-900">
      <div className="mx-auto max-w-6xl px-4 py-8 sm:px-7 sm:py-10 lg:px-10">
        <header className="mb-8 flex flex-col gap-5 border-b border-slate-200 pb-7 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <div className="mb-3 inline-flex items-center gap-2 rounded-full border border-blue-200 bg-blue-50 px-3 py-1.5 text-[11px] font-semibold uppercase tracking-[0.18em] text-blue-700">
              <Sparkles className="h-3.5 w-3.5" /> ISense · BIS intelligence
            </div>
            <h1 className="text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Product assessment</h1>
            <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-500">
              Research candidate standards first. Answer product-specific questions, then assess scope against the connected BIS knowledge base.
            </p>
          </div>
          <div className="flex items-center gap-2 self-start rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-400 sm:self-auto">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            Connected assessment API
          </div>
        </header>

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
          <main className="min-w-0 space-y-6">
            <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7">
              <div className="mb-5 flex items-start gap-3">
                <div className="rounded-xl border border-blue-200 bg-blue-50 p-2.5 text-blue-700"><Search className="h-5 w-5" /></div>
                <div>
                  <h2 className="text-base font-semibold text-slate-900">01 / Identify your product</h2>
                  <p className="mt-1 text-xs leading-5 text-slate-500">Use a clear product name or type. The backend searches catalogue records and indexed scope evidence.</p>
                </div>
              </div>
              <form onSubmit={researchProduct} className="space-y-4">
                <label className="block text-xs font-medium text-slate-400" htmlFor="product-name">Product name or description <span className="text-rose-300">*</span></label>
                <div className="flex flex-col gap-3 sm:flex-row">
                  <div ref={autocompleteRef} className="relative min-w-0 flex-1">
                    <input
                      id="product-name"
                      value={product}
                      onChange={e => {
                        const val = e.target.value;
                        setProduct(val);
                        // Invalidate stale classification, schema, and analysis when product changes
                        setSchema(null);
                        setResult(null);
                        setAnswers({});
                        setSelectedSuggestion(null);
                        if (!manuallyEditedFields.has('productCategory') && autoFilledFields.productCategory) setProductCategory('');
                        if (!manuallyEditedFields.has('technicalDescription') && autoFilledFields.technicalDescription) setTechnicalDescription('');
                        if (!manuallyEditedFields.has('certificationScheme') && autoFilledFields.certificationScheme) setCertificationScheme('');
                        setSuggestedStandards([]);
                        if (val.trim().length >= 2) setDropdownOpen(true);
                      }}
                      onFocus={() => {
                        if (product.trim().length >= 2 && (suggestions.length > 0 || isSearchingSuggestions || autocompleteError)) {
                          setDropdownOpen(true);
                        }
                      }}
                      onKeyDown={e => {
                        if (!dropdownOpen) return;
                        if (e.key === 'ArrowDown') {
                          e.preventDefault();
                          setHighlightedIndex(prev => (suggestions.length ? (prev + 1) % suggestions.length : -1));
                        } else if (e.key === 'ArrowUp') {
                          e.preventDefault();
                          setHighlightedIndex(prev => (suggestions.length ? (prev <= 0 ? suggestions.length - 1 : prev - 1) : -1));
                        } else if (e.key === 'Enter' && highlightedIndex >= 0 && suggestions[highlightedIndex]) {
                          e.preventDefault();
                          applySuggestion(suggestions[highlightedIndex]);
                        } else if (e.key === 'Escape') {
                          setDropdownOpen(false);
                        }
                      }}
                      autoComplete="off"
                      role="combobox"
                      aria-expanded={dropdownOpen}
                      aria-autocomplete="list"
                      aria-controls="product-autocomplete-list"
                      maxLength={120}
                      placeholder="e.g. Laptop, LED Bulb, Motorcycle Helmet, Electric Fan"
                      className="w-full rounded-xl border border-slate-200 bg-white px-4 py-3.5 pr-10 text-sm text-slate-900 outline-none transition placeholder:text-slate-400 focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
                      required
                    />
                    {isSearchingSuggestions && (
                      <LoaderCircle className="h-4 w-4 animate-spin text-blue-600 absolute right-3.5 top-1/2 -translate-y-1/2" />
                    )}

                    {dropdownOpen && product.trim().length >= 2 && (
                      <div
                        id="product-autocomplete-list"
                        role="listbox"
                        className="absolute left-0 right-0 top-full z-30 mt-1.5 max-h-72 overflow-y-auto rounded-xl border border-slate-200 bg-white shadow-lg"
                      >
                        {isSearchingSuggestions && suggestions.length === 0 ? (
                          <div className="flex items-center gap-2 px-4 py-3 text-xs text-slate-500">
                            <LoaderCircle className="h-3.5 w-3.5 animate-spin text-blue-600" />
                            <span>Searching BIS product catalogue &amp; metadata…</span>
                          </div>
                        ) : autocompleteError ? (
                          <div className="px-4 py-3 text-xs text-amber-700 bg-amber-50/70">
                            {autocompleteError}
                          </div>
                        ) : suggestions.length === 0 ? (
                          <div className="px-4 py-3 text-xs text-slate-500">
                            No matching products found. You can continue with <span className="font-semibold text-slate-700">Research product</span> to assess it directly.
                          </div>
                        ) : (
                          suggestions.map((item, idx) => {
                            const isActive = idx === highlightedIndex;
                            const badgeText =
                              item.source === 'existing_application'
                                ? 'Your Record'
                                : item.source === 'gemini_ai_suggestion'
                                ? 'AI Suggestion'
                                : 'BIS Mapping';
                            const badgeClass =
                              item.source === 'gemini_ai_suggestion'
                                ? 'bg-violet-50 text-violet-700 border-violet-200'
                                : 'bg-blue-50 text-blue-700 border-blue-200';

                            return (
                              <button
                                key={item.id}
                                type="button"
                                role="option"
                                aria-selected={isActive}
                                onMouseDown={e => {
                                  e.preventDefault();
                                  applySuggestion(item);
                                }}
                                className={cx(
                                  'w-full px-4 py-2.5 text-left transition-colors border-b border-slate-100 last:border-b-0 flex items-start justify-between gap-3',
                                  isActive ? 'bg-blue-50' : 'hover:bg-slate-50'
                                )}
                              >
                                <div className="min-w-0">
                                  <p className="text-sm font-medium text-slate-900 truncate">{item.productName}</p>
                                  <p className="text-xs text-slate-500 truncate">
                                    {item.category}
                                    {item.manufacturer ? ` · ${item.manufacturer}` : ''}
                                  </p>
                                </div>
                                <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${badgeClass}`}>
                                  {badgeText}
                                </span>
                              </button>
                            );
                          })
                        )}
                      </div>
                    )}
                  </div>
                  <button disabled={loadingResearch} className="inline-flex min-h-12 items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3 text-sm font-bold text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60">
                    {loadingResearch ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <FileSearch className="h-4 w-4" />}
                    {loadingResearch ? 'Researching…' : 'Research product'}
                  </button>
                </div>
              </form>

              {(selectedSuggestion || productCategory || technicalDescription || suggestedStandards.length > 0) && (
                <div className="mt-5 rounded-xl border border-slate-200 bg-slate-50/80 p-4 space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <CheckCircle2 className="h-4 w-4 text-blue-600" />
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-800">
                        Contextual Product Details (Review &amp; Edit)
                      </h3>
                    </div>
                    <button
                      type="button"
                      onClick={clearAutoFill}
                      className="inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-rose-600"
                    >
                      <X className="h-3.5 w-3.5" /> Clear auto-fill
                    </button>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="font-semibold text-slate-700">Product Category</label>
                        {autoFilledFields.productCategory && (
                          <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 border border-blue-200">
                            {autoFilledFields.productCategory === 'ai_suggestion' ? 'AI suggestion' : 'Auto-filled'}
                          </span>
                        )}
                      </div>
                      <input
                        type="text"
                        value={productCategory}
                        onChange={e => handleFieldManualChange('productCategory', setProductCategory, e.target.value)}
                        placeholder="Enter product category"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                    </div>

                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="font-semibold text-slate-700">Certification Scheme</label>
                        {autoFilledFields.certificationScheme && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700 border border-slate-200">
                            {autoFilledFields.certificationScheme === 'ai_suggestion' ? 'AI suggestion' : 'Suggested'}
                          </span>
                        )}
                      </div>
                      <input
                        type="text"
                        value={certificationScheme}
                        onChange={e => handleFieldManualChange('certificationScheme', setCertificationScheme, e.target.value)}
                        placeholder="Requires verification"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                    </div>

                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="font-semibold text-slate-700">Manufacturer / Brand</label>
                        {!manufacturer ? (
                          <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 border border-amber-200">
                            Requires user input
                          </span>
                        ) : autoFilledFields.manufacturer ? (
                          <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 border border-emerald-200">
                            Verified
                          </span>
                        ) : null}
                      </div>
                      <input
                        type="text"
                        value={manufacturer}
                        onChange={e => handleFieldManualChange('manufacturer', setManufacturer, e.target.value)}
                        placeholder="Enter verified manufacturer / brand"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                    </div>

                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="font-semibold text-slate-700">Country of Origin</label>
                        {!countryOfOrigin ? (
                          <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 border border-amber-200">
                            Requires user input
                          </span>
                        ) : autoFilledFields.countryOfOrigin ? (
                          <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 border border-emerald-200">
                            Verified
                          </span>
                        ) : null}
                      </div>
                      <input
                        type="text"
                        value={countryOfOrigin}
                        onChange={e => handleFieldManualChange('countryOfOrigin', setCountryOfOrigin, e.target.value)}
                        placeholder="Enter country of origin"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                    </div>

                    <div className="sm:col-span-2">
                      <div className="flex items-center justify-between mb-1">
                        <label className="font-semibold text-slate-700">Technical Description</label>
                        {autoFilledFields.technicalDescription && (
                          <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 border border-blue-200">
                            {autoFilledFields.technicalDescription === 'ai_suggestion' ? 'AI suggestion (provisional)' : 'Auto-filled'}
                          </span>
                        )}
                      </div>
                      <textarea
                        rows={2}
                        value={technicalDescription}
                        onChange={e => handleFieldManualChange('technicalDescription', setTechnicalDescription, e.target.value)}
                        placeholder="Factual product description"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                    </div>

                    {suggestedStandards.length > 0 && (
                      <div className="sm:col-span-2">
                        <p className="font-semibold text-slate-700 mb-1.5">Applicable BIS Standards (Preliminary)</p>
                        <div className="flex flex-wrap gap-2">
                          {suggestedStandards.map((std, i) => {
                            const appState = (std as { applicability?: string }).applicability;
                            return (
                              <span
                                key={`${std.standardCode}-${i}`}
                                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-800"
                              >
                                <span className="font-mono font-semibold text-blue-700">{std.standardCode}</span>
                                <span className="text-[10px] text-slate-500">
                                  ({appState || (std.verification === 'catalogue_metadata_only' ? 'Candidate only' : 'Indexed evidence')})
                                </span>
                              </span>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </section>

            {error && <div role="alert" className="flex items-start gap-3 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800"><ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" /><span>{error}</span></div>}

            {schema && (
              <>
                <section className="rounded-2xl border border-slate-200 bg-white p-5 sm:p-7">
                  <div className="mb-5 flex items-start justify-between gap-3">
                    <div>
                      <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-blue-700">Research output</p>
                      <h2 className="mt-2 text-xl font-semibold text-slate-900">{schema.title || `Identify the BIS scope for ${schema.product}`}</h2>
                      <p className="mt-2 max-w-3xl text-sm leading-6 text-slate-500">{schema.description}</p>
                    </div>
                    <span className="shrink-0 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[10px] text-slate-500">{candidates.length} candidates</span>
                  </div>

                  {candidates.length > 0 ? (
                    <div className="space-y-3">
                      <p className="text-xs font-semibold text-slate-400">Candidate standards to investigate <span className="font-normal text-slate-500">· not confirmed applicable</span></p>
                      {candidates.map((candidate: CandidateStandard, index: number) => (
                        <article key={`${candidate.is_number}-${index}`} className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                            <div className="min-w-0">
                              <div className="mb-1.5 flex flex-wrap items-center gap-2">
                                <span className="rounded-md border border-blue-200 bg-blue-50 px-2 py-1 font-mono text-xs font-semibold text-blue-800">{candidate.is_number}</span>
                                <span className="rounded-md border border-amber-200 bg-amber-300/10 px-2 py-1 text-[10px] text-amber-800">Applicability unconfirmed</span>
                              </div>
                              <h3 className="text-sm font-medium leading-5 text-slate-800">{candidate.title}</h3>
                            </div>
                            {candidate.source_url && <a href={candidate.source_url} target="_blank" rel="noreferrer" className="shrink-0 text-xs text-blue-700 underline decoration-cyan-200/30 underline-offset-4 hover:text-blue-800">Source record ↗</a>}
                          </div>
                          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-500">
                            {candidate.technical_department && <span>Department: {candidate.technical_department}</span>}
                            {candidate.standard_type && <span>Type: {candidate.standard_type}</span>}
                            {candidate.published_on && <span>Published: {candidate.published_on}</span>}
                          </div>
                        </article>
                      ))}
                    </div>
                  ) : (
                    <div className="rounded-xl border border-dashed border-slate-300 p-4 text-sm text-slate-500">No catalogue candidates were returned. The questions below collect the minimum details needed to narrow the product.</div>
                  )}

                  {(schema.scopeEvidence || []).length > 0 && (
                    <details className="mt-5 rounded-xl border border-slate-200 bg-slate-50 p-4">
                      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-xs font-semibold text-slate-400">Retrieved scope evidence <ChevronDown className="h-4 w-4 text-slate-500" /></summary>
                      <div className="mt-4 space-y-3">
                        {schema.scopeEvidence!.slice(0, 8).map((item, index) => (
                          <div key={index} className="border-l-2 border-cyan-300/30 pl-3">
                            <p className="text-xs font-semibold text-slate-700">{item.standard_code || 'Standard not labelled'} · {item.clause || 'Scope excerpt'}</p>
                            <p className="mt-1 whitespace-pre-wrap text-xs leading-5 text-slate-500">{item.text}</p>
                            {item.source_url && <a href={item.source_url} target="_blank" rel="noreferrer" className="mt-1 inline-block text-[11px] text-blue-700 underline underline-offset-2">Open source ↗</a>}
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </section>

                <form onSubmit={submitAssessment} className="rounded-2xl border border-slate-200 bg-white p-5 sm:p-7">
                  <div className="mb-6 flex items-start gap-3">
                    <div className="rounded-xl border border-violet-200 bg-violet-50 p-2.5 text-violet-700"><CircleHelp className="h-5 w-5" /></div>
                    <div>
                      <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-violet-700">02 / Clarify scope</p>
                      <h2 className="mt-1 text-lg font-semibold text-slate-900">A few details about your product</h2>
                      <p className="mt-1 text-xs leading-5 text-slate-500">Questions are generated from the product and available candidate evidence, not from a fixed universal form.</p>
                    </div>
                  </div>

                  <div className="space-y-6">
                    {schema.fields.map((field, index) => (
                      <fieldset key={field.id} className="border-b border-slate-200 pb-6 last:border-0 last:pb-0">
                        <legend className="mb-3 text-sm font-medium leading-6 text-slate-800"><span className="mr-2 font-mono text-xs text-slate-500">0{index + 1}</span>{field.label}{field.required && <span className="ml-1 text-rose-300">*</span>}</legend>
                        {field.helpText && <p className="mb-3 text-xs leading-5 text-slate-500">{field.helpText}</p>}
                        {field.type === 'text' ? (
                          <textarea
                            rows={3}
                            value={String(answers[field.id] || '')}
                            onChange={e => setAnswer(field.id, e.target.value)}
                            placeholder="Describe what you know…"
                            className="w-full resize-y rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm text-slate-900 outline-none placeholder:text-slate-400 focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
                          />
                        ) : (
                          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                            {(field.options || []).map(option => {
                              const selected = field.type === 'radio'
                                ? answers[field.id] === option
                                : Array.isArray(answers[field.id]) && (answers[field.id] as string[]).includes(option);
                              return (
                                <label key={option} className={cx('flex cursor-pointer items-start gap-3 rounded-xl border p-3.5 text-sm transition', selected ? 'border-blue-400 bg-blue-50 text-slate-900' : 'border-slate-200 bg-slate-50 text-slate-400 hover:border-slate-300')}>
                                  <input
                                    type={field.type === 'radio' ? 'radio' : 'checkbox'}
                                    name={field.id}
                                    checked={selected}
                                    onChange={e => {
                                      if (field.type === 'radio') setAnswer(field.id, option);
                                      else {
                                        const current = Array.isArray(answers[field.id]) ? answers[field.id] as string[] : [];
                                        setAnswer(field.id, e.target.checked ? [...current, option] : current.filter(item => item !== option));
                                      }
                                    }}
                                    className="mt-0.5 accent-blue-600"
                                  />
                                  <span className="leading-5">{option}</span>
                                </label>
                              );
                            })}
                          </div>
                        )}
                      </fieldset>
                    ))}
                  </div>

                  <div className="mt-7 space-y-3 border-t border-slate-200 pt-6">
                    <button type="submit" disabled={loadingAssessment} className="flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-4 text-sm font-bold text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60">
                      {loadingAssessment ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
                      {loadingAssessment ? 'Assessing against BIS evidence…' : 'Assess applicable standard'}
                      {!loadingAssessment && <ArrowRight className="h-4 w-4" />}
                    </button>
                    <p className="text-center text-[11px] leading-5 text-slate-500">Preliminary guidance only. A catalogue match or AI response is not an official BIS determination.</p>
                  </div>
                </form>
              </>
            )}

            {result && !showRegistration && (
              <section className="rounded-2xl border border-blue-200 bg-blue-50 p-5 sm:p-7">
                <h2 className="text-lg font-semibold text-slate-900">Next step: register your product</h2>
                <p className="mt-2 text-sm leading-6 text-slate-600">Continue by creating an ISense product application. Add product photos and a short video so the submission can be reviewed. This does not itself issue BIS certification.</p>
                <button type="button" onClick={() => setShowRegistration(true)} className="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3.5 text-sm font-bold text-white hover:bg-blue-700">
                  Continue to product registration <ArrowRight className="h-4 w-4" />
                </button>
              </section>
            )}

            {showRegistration && result && (
              <form onSubmit={registerProduct} className="space-y-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7">
                <div>
                  <p className="text-xs font-bold uppercase tracking-wider text-blue-700">04 / Product registration</p>
                  <h2 className="mt-1 text-xl font-semibold text-slate-900">Register your product</h2>
                  <p className="mt-2 text-sm text-slate-500">Product and assessment details are carried forward. Provide applicant details and upload clear product images and a video.</p>
                </div>
                <div className="grid gap-4 sm:grid-cols-2">
                  <label className="text-sm font-medium text-slate-700">Product name<input readOnly value={schema?.product || product} className="mt-1 block w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-sm" /></label>
                  <label className="text-sm font-medium text-slate-700">Manufacturer / company<input required value={manufacturer} onChange={e=>handleFieldManualChange('manufacturer', setManufacturer, e.target.value)} className="mt-1 block w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm" placeholder="Company or manufacturer name" /></label>
                  <label className="text-sm font-medium text-slate-700">Applicant name<input required value={applicantName} onChange={e=>setApplicantName(e.target.value)} className="mt-1 block w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm" /></label>
                  <label className="text-sm font-medium text-slate-700">Applicant email<input required type="email" value={applicantEmail} onChange={e=>setApplicantEmail(e.target.value)} className="mt-1 block w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm" /></label>
                  <label className="text-sm font-medium text-slate-700 sm:col-span-2">Country of origin<input required value={countryOfOrigin} onChange={e=>handleFieldManualChange('countryOfOrigin', setCountryOfOrigin, e.target.value)} placeholder="e.g. India" className="mt-1 block w-full rounded-lg border border-slate-200 px-3 py-2.5 text-sm" /></label>
                  <label className="text-sm font-medium text-slate-700 sm:col-span-2">Product photos (required)<span className="mt-1 block text-xs font-normal text-slate-500">Upload one or more clear JPG, PNG, or WEBP images. Maximum 15 MB per image.</span><input required multiple accept="image/jpeg,image/png,image/webp" type="file" onChange={e=>setProductPhotos(e.target.files)} className="mt-2 block w-full rounded-lg border border-slate-200 p-3 text-sm file:mr-3 file:rounded-md file:border-0 file:bg-blue-50 file:px-3 file:py-2 file:font-semibold file:text-blue-700" /></label>
                  <label className="text-sm font-medium text-slate-700 sm:col-span-2">Product video (required)<span className="mt-1 block text-xs font-normal text-slate-500">MP4, MOV, or WEBM. Maximum 50 MB.</span><input required accept="video/mp4,video/quicktime,video/webm" type="file" onChange={e=>setProductVideo(e.target.files?.[0] || null)} className="mt-2 block w-full rounded-lg border border-slate-200 p-3 text-sm file:mr-3 file:rounded-md file:border-0 file:bg-blue-50 file:px-3 file:py-2 file:font-semibold file:text-blue-700" /></label>
                </div>
                {registrationMessage && <div role="status" className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-900">{registrationMessage}</div>}
                <button disabled={registrationBusy} type="submit" className="flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-4 text-sm font-bold text-white hover:bg-blue-700 disabled:opacity-60">
                  {registrationBusy && <LoaderCircle className="h-4 w-4 animate-spin" />}{registrationBusy ? 'Submitting product and media…' : 'Submit product registration'}{!registrationBusy && <ArrowRight className="h-4 w-4" />}
                </button>
                <p className="text-xs leading-5 text-slate-500">This creates an ISense application for review; it is not an official BIS registration or certification.</p>
              </form>
            )}

            {result && (
              <section ref={resultRef} aria-live="polite" className="scroll-mt-6 rounded-2xl border border-emerald-200 bg-white p-5 shadow-sm sm:p-7">
                <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2 text-emerald-700"><CheckCircle2 className="h-5 w-5" /><h2 className="text-lg font-semibold text-slate-900">03 / Assessment results</h2></div>
                  {typeof result.confidence === 'number' && <span className="rounded-full border border-slate-200 px-3 py-1 text-xs text-slate-400">Evidence confidence: {Math.round(result.confidence * 100)}%</span>}
                </div>
                {result.insufficient_evidence && <p className="mb-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">The knowledge base indicates that evidence is insufficient for a confident conclusion.</p>}
                <div className="whitespace-pre-wrap text-sm leading-7 text-slate-700">{result.content || 'The assessment service returned no explanation.'}</div>
                {(result.sources || []).length > 0 && (
                  <div className="mt-6 border-t border-slate-200 pt-5">
                    <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-500">Sources returned by backend</h3>
                    <div className="space-y-2">
                      {result.sources!.map((source, index) => (
                        <div key={index} className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                          <p className="font-medium text-slate-700">{source.title || source.standard_code || source.source || `Source ${index + 1}`}</p>
                          {source.clause && <p className="mt-1 text-slate-500">{source.clause}</p>}
                          {source.url && <a href={source.url} target="_blank" rel="noreferrer" className="mt-1 inline-block text-blue-700 underline underline-offset-2">Open source ↗</a>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                {(result.warnings || []).length > 0 && <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-amber-800">{result.warnings!.map((warning, i) => <li key={i}>{warning}</li>)}</ul>}
                <div className="mt-6 flex flex-col gap-3 border-t border-slate-200 pt-5 sm:flex-row">
                  <button type="button" onClick={() => { setResult(null); window.scrollTo({ top: 0, behavior: 'smooth' }); }} className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-300 px-4 py-3 text-sm text-slate-700 hover:bg-slate-100"><ArrowLeft className="h-4 w-4" /> Review answers</button>
                  <button type="button" onClick={reset} className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-300 px-4 py-3 text-sm text-slate-700 hover:bg-slate-100"><RotateCcw className="h-4 w-4" /> Start new assessment</button>
                </div>
              </section>
            )}
          </main>

          <aside className="space-y-4">
            <section className="rounded-2xl border border-slate-200 bg-white p-5">
              <h2 className="text-sm font-semibold text-slate-900">How it works</h2>
              <ol className="mt-4 space-y-4">
                {[
                  ['01', 'Research', 'Retrieve catalogue candidates and indexed scope evidence.'],
                  ['02', 'Differentiate', 'Ask only product-specific questions returned by the backend.'],
                  ['03', 'Assess', 'Send product facts and evidence to the grounded RAG chat endpoint.'],
                ].map(([number, title, description]) => (
                  <li key={number} className="flex gap-3">
                    <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-blue-200 bg-blue-600/[0.07] font-mono text-[10px] text-blue-700">{number}</span>
                    <div><p className="text-xs font-semibold text-slate-700">{title}</p><p className="mt-1 text-xs leading-5 text-slate-500">{description}</p></div>
                  </li>
                ))}
              </ol>
            </section>
            <section className="rounded-2xl border border-amber-200 bg-amber-50 p-5">
              <div className="flex items-start gap-2.5"><ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-800" /><div><h2 className="text-xs font-semibold text-amber-900">Important distinction</h2><p className="mt-2 text-xs leading-5 text-amber-900/70">Catalogue metadata identifies records to investigate; it does not prove applicability, currency, or mandatory status. Confirm regulatory status against current official BIS notifications and QCOs.</p></div></div>
            </section>
            {schema?.revisionPolicy && <section className="rounded-2xl border border-slate-200 bg-white p-5"><h2 className="text-xs font-semibold text-slate-400">Revision handling policy</h2><p className="mt-2 text-xs leading-5 text-slate-500">{schema.revisionPolicy}</p></section>}
          </aside>
        </div>
      </div>
    </div>
  );
};

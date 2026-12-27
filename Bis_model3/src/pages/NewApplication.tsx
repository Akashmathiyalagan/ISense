import React, { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Check,
  ArrowRight,
  ArrowLeft,
  Sparkles,
  AlertCircle,
  FileText,
  UploadCloud,
  CheckCircle2,
  Clock,
  Trash2,
} from 'lucide-react';
import { useApplications } from '../hooks/useApplications';
import { ProductAutocompleteInput, ProductSuggestion } from '../components/common/ProductAutocompleteInput';
import {
  AIResearchStep,
  AssessmentResult,
  QuestionnaireSchema,
} from '../components/assessment/AIResearchStep';
import { PageHeader } from '../components/layout/PageHeader';
import { Button } from '../components/common/Button';
import { ProgressBar } from '../components/common/ProgressBar';
import { apiClient, handleApiError } from '../services/api';
import {
  detectProductStandard,
  DetectedStandard,
} from '../utils/bisMatcher';

const DRAFT_STORAGE_KEY = 'isense_new_app_draft_v1';

interface AttachedFileItem {
  id: string;
  requirementTitle: string;
  file: File;
  sizeLabel: string;
}

interface DynamicRequirementItem {
  title: string;
  description: string;
  source: string;
  classification: 'Mandatory' | 'Conditional';
}

export const NewApplication: React.FC = () => {
  const navigate = useNavigate();
  const { createApplication } = useApplications();

  const savedDraft = useMemo(() => {
    try {
      const raw = sessionStorage.getItem(DRAFT_STORAGE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  }, []);

  const [currentStep, setCurrentStep] = useState<number>(savedDraft?.currentStep || 1);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [submitError, setSubmitError] = useState<string>('');

  // Unified Form & Assessment State — never pre-fill user's organisation as manufacturer or default to Solar
  const [formData, setFormData] = useState({
    productName: savedDraft?.formData?.productName || '',
    productCategory: savedDraft?.formData?.productCategory || '',
    manufacturer: savedDraft?.formData?.manufacturer || '',
    countryOfOrigin: savedDraft?.formData?.countryOfOrigin || '',
    description: savedDraft?.formData?.description || '',
  });

  const [detectedStandard, setDetectedStandard] = useState<DetectedStandard>(() =>
    savedDraft?.detectedStandard || detectProductStandard('', '')
  );
  const [selectedSuggestion, setSelectedSuggestion] = useState<ProductSuggestion | null>(
    savedDraft?.selectedSuggestion || null
  );
  const [autoFilledFields, setAutoFilledFields] = useState<Record<string, string>>({});
  const [manuallyEditedFields, setManuallyEditedFields] = useState<Set<string>>(new Set());

  // Unified Step 2 RAG & Gemini Assessment State
  const [schema, setSchema] = useState<QuestionnaireSchema | null>(savedDraft?.schema || null);
  const [answers, setAnswers] = useState<Record<string, string | string[]>>(savedDraft?.answers || {});
  const [assessmentResult, setAssessmentResult] = useState<AssessmentResult | null>(
    savedDraft?.assessmentResult || null
  );
  const [conversationId, setConversationId] = useState<string>(savedDraft?.conversationId || '');

  // Step 4 Attached Files State (in-memory File objects; metadata persisted per session)
  const [attachedFiles, setAttachedFiles] = useState<AttachedFileItem[]>([]);
  const [uploadError, setUploadError] = useState<string>('');

  useEffect(() => {
    try {
      sessionStorage.setItem(
        DRAFT_STORAGE_KEY,
        JSON.stringify({
          currentStep,
          formData,
          detectedStandard,
          selectedSuggestion,
          schema,
          answers,
          assessmentResult,
          conversationId,
        })
      );
    } catch {
      // Ignore storage quota errors
    }
  }, [
    currentStep,
    formData,
    detectedStandard,
    selectedSuggestion,
    schema,
    answers,
    assessmentResult,
    conversationId,
  ]);

  const invalidateAnalysisState = () => {
    setSchema(null);
    setAnswers({});
    setAssessmentResult(null);
    setConversationId('');
    setAttachedFiles([]);
  };

  const categories = [
    'Solar & Renewable Equipment',
    'Electronics & IT Products',
    'Household Electrical Appliances',
    'Lighting & Electrotechnical',
    'Smart Devices & IoT',
    'Power Supplies & Chargers',
    'Consumer Electronics',
    'Automotive & Road Safety',
    'Consumer Goods & Toys',
    'Civil Engineering & Construction',
    'Food & Beverages',
    'Other / Unspecified',
  ];

  const handleNextStep1 = () => {
    if (!formData.productName.trim() || !formData.productCategory.trim()) return;
    setCurrentStep(2);
  };

  const handleManualFieldChange = (
    field: 'productCategory' | 'manufacturer' | 'countryOfOrigin' | 'description',
    value: string
  ) => {
    setFormData((prev) => ({ ...prev, [field]: value }));
    setManuallyEditedFields((prev) => new Set(prev).add(field));
    setAutoFilledFields((prev) => {
      const next = { ...prev };
      delete next[field];
      return next;
    });
    if (field === 'productCategory') {
      setDetectedStandard(detectProductStandard(formData.productName, value));
    }
  };

  const handleSelectSuggestion = (item: ProductSuggestion) => {
    const isReplacement = Boolean(selectedSuggestion && selectedSuggestion.id !== item.id);
    const edited = isReplacement ? new Set<string>() : manuallyEditedFields;
    if (isReplacement) {
      setManuallyEditedFields(new Set());
    }
    setSelectedSuggestion(item);

    const nextAuto: Record<string, string> = {};
    const categoryAliasMap: Record<string, string> = {
      'Information Technology Equipment': 'Electronics & IT Products',
      'Lighting & Luminaires': 'Lighting & Electrotechnical',
      'Electronics & Lighting': 'Lighting & Electrotechnical',
      'Solar & Renewable Energy': 'Solar & Renewable Equipment',
      'Automotive & Personal Protective Equipment': 'Automotive & Road Safety',
      'Automotive Electronics & Accessories': 'Automotive & Road Safety',
      'Hobby & Scale Models': 'Other / Unspecified',
    };
    const normalizedCat = categoryAliasMap[item.category] || item.category;
    const mappedCategory = categories.includes(normalizedCat) ? normalizedCat : '';

    setFormData((prev) => {
      const next = { ...prev, productName: item.productName };
      if (!edited.has('productCategory')) {
        next.productCategory = mappedCategory;
        if (mappedCategory) {
          nextAuto.productCategory = item.fieldProvenance?.category || (item.isVerified ? 'verified' : 'ai_suggestion');
        }
      }
      if (!edited.has('manufacturer')) {
        next.manufacturer = item.manufacturer || '';
        if (item.manufacturer) nextAuto.manufacturer = 'verified';
      }
      if (!edited.has('countryOfOrigin')) {
        next.countryOfOrigin = item.countryOfOrigin || '';
        if (item.countryOfOrigin) nextAuto.countryOfOrigin = 'verified';
      }
      if (!edited.has('description')) {
        next.description = item.description || '';
        if (item.description) {
          nextAuto.description = item.fieldProvenance?.description || (item.isVerified ? 'verified' : 'ai_suggestion');
        }
      }
      return next;
    });

    setAutoFilledFields(nextAuto);
    setDetectedStandard(detectProductStandard(item.productName, mappedCategory || formData.productCategory));
    if (isReplacement || !schema || schema.product.toLowerCase() !== item.productName.toLowerCase()) {
      invalidateAnalysisState();
    }
  };

  // Dynamic requirements generated from confirmed product & applicable regulatory standard
  const dynamicRequirements = useMemo<DynamicRequirementItem[]>(() => {
    const stdLabel =
      detectedStandard.standardCode !== 'Under Determination'
        ? detectedStandard.standardCode
        : 'BIS Conformity Assessment Guidelines';
    const items: DynamicRequirementItem[] = [
      {
        title: 'Product Technical Data Sheet',
        description: `Operating ratings, schematics, and technical specifications for ${formData.productName || 'the product'}.`,
        source: stdLabel,
        classification: 'Mandatory',
      },
      {
        title: 'Manufacturer Incorporation & License',
        description: 'Valid industrial license, GSTIN, and manufacturing site address proof.',
        source: 'BIS Conformity Assessment Regulations',
        classification: 'Mandatory',
      },
    ];
    detectedStandard.checklist.forEach((chk) => {
      if (chk === 'Product Technical Data Sheet' || chk === 'Manufacturer Incorporation & License') return;
      items.push({
        title: chk,
        description: `Required conformity evidence under ${stdLabel}.`,
        source: stdLabel,
        classification:
          detectedStandard.standardCode === 'Under Determination' ? 'Conditional' : 'Mandatory',
      });
    });
    return items;
  }, [detectedStandard, formData.productName]);

  const handleAttachFile = (file: File, requirementTitle: string) => {
    setUploadError('');
    if (file.size === 0) {
      setUploadError('Empty (0-byte) files cannot be uploaded.');
      return;
    }
    if (file.size > 50 * 1024 * 1024) {
      setUploadError('File exceeds the 50 MB upload limit.');
      return;
    }
    const ext = file.name.split('.').pop()?.toLowerCase() || '';
    if (!['pdf', 'doc', 'docx', 'png', 'jpg', 'jpeg', 'mp4'].includes(ext)) {
      setUploadError(`Unsupported file type ".${ext}". Use PDF, DOCX, PNG, JPG, or MP4.`);
      return;
    }
    const sizeLabel =
      file.size >= 1024 * 1024
        ? `${(file.size / (1024 * 1024)).toFixed(2)} MB`
        : `${Math.max(1, Math.round(file.size / 1024))} KB`;
    setAttachedFiles((prev) => [
      ...prev.filter((f) => f.requirementTitle !== requirementTitle),
      {
        id: `att-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        requirementTitle,
        file,
        sizeLabel,
      },
    ]);
  };

  const handleFinalSubmit = async () => {
    setIsSubmitting(true);
    setSubmitError('');
    try {
      const created = await createApplication({
        productName: formData.productName,
        productCategory: formData.productCategory,
        manufacturer: formData.manufacturer,
        countryOfOrigin: formData.countryOfOrigin,
        description: formData.description,
        standardCode: detectedStandard.standardCode,
        standardTitle: detectedStandard.standardTitle,
      });

      // Upload any Step 4 attached files to the newly created application
      for (const att of attachedFiles) {
        const fd = new FormData();
        fd.append('file', att.file);
        fd.append('applicationId', created.id);
        fd.append('category', att.requirementTitle);
        await apiClient.post('/api/documents/upload', fd, {
          headers: { 'Content-Type': 'multipart/form-data' },
        });
      }

      sessionStorage.removeItem(DRAFT_STORAGE_KEY);
      setIsSubmitting(false);
      navigate(`/applications/${created.id}`);
    } catch (err) {
      setIsSubmitting(false);
      setSubmitError(handleApiError(err));
    }
  };

  const steps = [
    { num: 1, title: 'Product Info' },
    { num: 2, title: 'AI Research & BIS Analysis' },
    { num: 3, title: 'Requirements' },
    { num: 4, title: 'Documents' },
    { num: 5, title: 'Review & Confirm' },
  ];

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <PageHeader
        title="Create New Application"
        subtitle="Step-by-step guided application creation with automated BIS standard identification"
      />

      {/* Wizard Progress Bar */}
      <div className="bg-white p-4 rounded-xl border border-slate-200 shadow-xs">
        <div className="flex items-center justify-between mb-2">
          {steps.map((s) => (
            <div key={s.num} className="flex flex-col items-center">
              <div
                className={`w-7 h-7 rounded-full flex items-center justify-center text-xs font-bold transition-all ${
                  currentStep > s.num
                    ? 'bg-emerald-600 text-white'
                    : currentStep === s.num
                    ? 'bg-blue-600 text-white ring-4 ring-blue-100'
                    : 'bg-slate-100 text-slate-400'
                }`}
              >
                {currentStep > s.num ? <Check className="w-4 h-4" /> : s.num}
              </div>
              <span
                className={`text-[11px] font-medium mt-1.5 hidden sm:block ${
                  currentStep === s.num ? 'text-blue-600 font-semibold' : 'text-slate-500'
                }`}
              >
                {s.title}
              </span>
            </div>
          ))}
        </div>
        <ProgressBar
          progress={((currentStep - 1) / (steps.length - 1)) * 100}
          height="h-1.5"
          color="bg-blue-600"
          showLabel={false}
        />
      </div>

      {/* STEP 1: Product Information */}
      {currentStep === 1 && (
        <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-xs space-y-5">
          <div className="border-b border-slate-100 pb-3">
            <h3 className="text-base font-semibold text-slate-900">Step 1: Product Information</h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Enter your product details to identify potentially relevant BIS standards and certification requirements.
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div className="sm:col-span-2">
              <label className="block text-xs font-semibold text-slate-700 mb-1.5">
                Product Name / Model Designation *
              </label>
              <ProductAutocompleteInput
                value={formData.productName}
                onChange={(val) => {
                  setSelectedSuggestion(null);
                  const nextCat = !manuallyEditedFields.has('productCategory') && autoFilledFields.productCategory
                    ? ''
                    : formData.productCategory;
                  const nextDesc = !manuallyEditedFields.has('description') && autoFilledFields.description
                    ? ''
                    : formData.description;
                  setFormData((prev) => ({
                    ...prev,
                    productName: val,
                    productCategory: nextCat,
                    description: nextDesc,
                  }));
                  if (!manuallyEditedFields.has('productCategory') && autoFilledFields.productCategory) {
                    setAutoFilledFields((prev) => {
                      const copy = { ...prev };
                      delete copy.productCategory;
                      delete copy.description;
                      return copy;
                    });
                  }
                  setDetectedStandard(detectProductStandard(val, nextCat));
                  invalidateAnalysisState();
                }}
                onSelectSuggestion={handleSelectSuggestion}
                placeholder="e.g. Laptop, LED Bulb, Mobile Phone, Solar Inverter, Electric Fan"
                required
              />
            </div>

            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="block text-xs font-semibold text-slate-700">
                  Product Category *
                </label>
                {autoFilledFields.productCategory && (
                  <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 border border-blue-200">
                    {autoFilledFields.productCategory === 'ai_suggestion' ? 'AI suggestion' : 'Auto-filled'}
                  </span>
                )}
              </div>
              <select
                required
                value={formData.productCategory}
                onChange={(e) => handleManualFieldChange('productCategory', e.target.value)}
                className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value="">Select product category...</option>
                {categories.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="block text-xs font-semibold text-slate-700">
                  Country of Origin *
                </label>
                {!formData.countryOfOrigin ? (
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
                required
                value={formData.countryOfOrigin}
                onChange={(e) => handleManualFieldChange('countryOfOrigin', e.target.value)}
                placeholder="e.g. India, Japan, Germany"
                className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>

            <div className="sm:col-span-2">
              <div className="flex items-center justify-between mb-1.5">
                <label className="block text-xs font-semibold text-slate-700">
                  Manufacturer / Brand Organization
                </label>
                {!formData.manufacturer ? (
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
                value={formData.manufacturer}
                onChange={(e) => handleManualFieldChange('manufacturer', e.target.value)}
                placeholder="Enter verified manufacturer or brand name"
                className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>

            <div className="sm:col-span-2">
              <div className="flex items-center justify-between mb-1.5">
                <label className="block text-xs font-semibold text-slate-700">
                  Technical Description &amp; Specifications
                </label>
                {autoFilledFields.description && (
                  <span className="rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-medium text-blue-700 border border-blue-200">
                    {autoFilledFields.description === 'ai_suggestion' ? 'AI suggestion (provisional)' : 'Auto-filled'}
                  </span>
                )}
              </div>
              <textarea
                rows={3}
                value={formData.description}
                onChange={(e) => handleManualFieldChange('description', e.target.value)}
                placeholder="Brief technical description, rated voltages, operational wattages, casing materials, or intended applications..."
                className="w-full bg-white border border-slate-300 rounded-lg p-3 text-sm text-slate-800 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
          </div>

          {/* Real-Time Live Standard Preview Pill */}
          {formData.productName.trim() && (
            <div className="p-3 bg-blue-50/70 rounded-xl border border-blue-200/80 flex items-center justify-between text-xs animate-in fade-in">
              <div className="flex items-center gap-2">
                <Sparkles className="w-4 h-4 text-blue-600 shrink-0" />
                <span>
                  Detected Standard: <strong className="text-blue-900">{detectedStandard.standardCode}</strong>
                </span>
              </div>
              <span className="text-[11px] text-blue-700 font-medium hidden sm:inline">
                {detectedStandard.scheme}
              </span>
            </div>
          )}

          <div className="flex justify-end pt-4 border-t border-slate-100">
            <Button
              variant="primary"
              onClick={handleNextStep1}
              disabled={!formData.productName.trim() || !formData.productCategory.trim()}
              icon={<ArrowRight className="w-4 h-4" />}
              iconPosition="right"
            >
              Proceed to AI Research &amp; Analysis
            </Button>
          </div>
        </div>
      )}

      {/* STEP 2: AI Research & BIS Analysis (Integrated Product Assessment) */}
      {currentStep === 2 && (
        <AIResearchStep
          productName={formData.productName}
          productCategory={formData.productCategory}
          manufacturer={formData.manufacturer}
          countryOfOrigin={formData.countryOfOrigin}
          description={formData.description}
          selectedSuggestion={selectedSuggestion}
          detectedStandard={detectedStandard}
          onSelectStandard={setDetectedStandard}
          schema={schema}
          onSchemaChange={setSchema}
          answers={answers}
          onAnswersChange={setAnswers}
          assessmentResult={assessmentResult}
          onAssessmentResultChange={setAssessmentResult}
          conversationId={conversationId}
          onConversationIdChange={setConversationId}
          onBack={() => setCurrentStep(1)}
          onNext={() => setCurrentStep(3)}
        />
      )}

      {/* STEP 3: Requirements */}
      {currentStep === 3 && (
        <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-xs space-y-5">
          <div className="border-b border-slate-100 pb-3">
            <h3 className="text-base font-semibold text-slate-900">Step 3: Requirements Checklist</h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Requirements generated for <strong>{formData.productName}</strong> ({detectedStandard.standardCode}). All documents start as NOT UPLOADED until an actual file is attached.
            </p>
          </div>

          <div className="space-y-2.5">
            {dynamicRequirements.map((item, idx) => {
              const attached = attachedFiles.find((f) => f.requirementTitle === item.title);
              const uploadStatus = attached ? 'UPLOADED' : 'NOT UPLOADED';
              return (
                <div
                  key={idx}
                  className="flex flex-wrap items-start justify-between gap-3 p-3.5 rounded-lg border border-slate-200 bg-slate-50/50"
                >
                  <div className="flex items-start gap-3 min-w-0 flex-1">
                    <div className="mt-0.5">
                      {attached ? (
                        <CheckCircle2 className="w-4 h-4 text-blue-600" />
                      ) : (
                        <Clock className="w-4 h-4 text-slate-400" />
                      )}
                    </div>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="text-xs font-semibold text-slate-800">{item.title}</p>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold border ${
                            item.classification === 'Mandatory'
                              ? 'bg-slate-100 text-slate-700 border-slate-200'
                              : 'bg-amber-50 text-amber-800 border-amber-200'
                          }`}
                        >
                          {item.classification}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-500 mt-0.5">{item.description}</p>
                      <p className="text-[10px] text-slate-400 mt-0.5">Source: {item.source}</p>
                      {attached && (
                        <p className="text-[11px] text-blue-700 font-medium mt-1">
                          Attached: {attached.file.name} ({attached.sizeLabel})
                        </p>
                      )}
                    </div>
                  </div>
                  <span
                    className={`shrink-0 rounded border px-2 py-0.5 text-[10px] font-semibold ${
                      attached
                        ? 'bg-blue-50 text-blue-700 border-blue-200'
                        : 'bg-slate-100 text-slate-600 border-slate-200'
                    }`}
                  >
                    {uploadStatus}
                  </span>
                </div>
              );
            })}
          </div>

          <div className="flex justify-between pt-4 border-t border-slate-100">
            <Button variant="outline" onClick={() => setCurrentStep(2)} icon={<ArrowLeft className="w-4 h-4" />}>
              Back
            </Button>
            <Button variant="primary" onClick={() => setCurrentStep(4)} icon={<ArrowRight className="w-4 h-4" />} iconPosition="right">
              Proceed to Documents
            </Button>
          </div>
        </div>
      )}

      {/* STEP 4: Documents Upload */}
      {currentStep === 4 && (
        <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-xs space-y-5">
          <div className="border-b border-slate-100 pb-3">
            <h3 className="text-base font-semibold text-slate-900">Step 4: Upload Required Documents</h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Attach technical files for <strong>{detectedStandard.standardCode}</strong>. Attached files will be uploaded and persisted when you create the application, or you can upload later from Documents.
            </p>
          </div>

          {uploadError && (
            <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{uploadError}</span>
            </div>
          )}

          <div className="space-y-2.5">
            {dynamicRequirements.map((req, idx) => {
              const attached = attachedFiles.find((f) => f.requirementTitle === req.title);
              return (
                <div key={idx} className="flex flex-wrap items-center justify-between gap-3 p-3.5 rounded-xl border border-slate-200 bg-slate-50/50">
                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-semibold text-slate-800">{req.title}</p>
                    <p className="text-[11px] text-slate-500">{req.source} · {req.classification}</p>
                    {attached && (
                      <p className="text-[11px] text-blue-700 font-medium mt-1 flex items-center gap-1">
                        <FileText className="w-3.5 h-3.5" />
                        {attached.file.name} ({attached.sizeLabel})
                      </p>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {attached && (
                      <button
                        type="button"
                        onClick={() =>
                          setAttachedFiles((prev) => prev.filter((f) => f.id !== attached.id))
                        }
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                        title="Remove file"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    )}
                    <label className="cursor-pointer inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50">
                      <UploadCloud className="w-3.5 h-3.5 text-blue-600" />
                      <span>{attached ? 'Replace File' : 'Select File'}</span>
                      <input
                        type="file"
                        accept=".pdf,.doc,.docx,.png,.jpg,.jpeg,.mp4"
                        className="hidden"
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          if (f) handleAttachFile(f, req.title);
                          e.target.value = '';
                        }}
                      />
                    </label>
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex justify-between pt-4 border-t border-slate-100">
            <Button variant="outline" onClick={() => setCurrentStep(3)} icon={<ArrowLeft className="w-4 h-4" />}>
              Back
            </Button>
            <Button variant="primary" onClick={() => setCurrentStep(5)} icon={<ArrowRight className="w-4 h-4" />} iconPosition="right">
              Proceed to Review
            </Button>
          </div>
        </div>
      )}

      {/* STEP 5: Review & Confirm */}
      {currentStep === 5 && (
        <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-xs space-y-5">
          <div className="border-b border-slate-100 pb-3">
            <h3 className="text-base font-semibold text-slate-900">Step 5: Review &amp; Create Application</h3>
            <p className="text-xs text-slate-500 mt-0.5">
              Verify your information before initializing the certification assistance record.
            </p>
          </div>

          {submitError && (
            <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{submitError}</span>
            </div>
          )}

          <div className="bg-slate-50 rounded-xl p-5 border border-slate-200 space-y-3 text-xs">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <span className="text-slate-400 block">Product Designation:</span>
                <span className="font-semibold text-slate-900 text-sm">{formData.productName}</span>
              </div>
              <div>
                <span className="text-slate-400 block">Product Category:</span>
                <span className="font-semibold text-slate-900">{formData.productCategory}</span>
              </div>
              <div>
                <span className="text-slate-400 block">Manufacturer:</span>
                <span className="font-semibold text-slate-900">{formData.manufacturer || 'Not specified'}</span>
              </div>
              <div>
                <span className="text-slate-400 block">Country of Origin:</span>
                <span className="font-semibold text-slate-900">{formData.countryOfOrigin || 'Not specified'}</span>
              </div>
            </div>

            <div className="pt-2 border-t border-slate-200">
              <span className="text-slate-400 block mb-1">Applicable Indian Standard Reference:</span>
              <div className="font-semibold text-blue-700 bg-blue-50 px-3 py-2 rounded-lg border border-blue-200 space-y-0.5">
                <div className="text-sm font-bold">{detectedStandard.standardCode}</div>
                <div className="text-xs text-blue-900 font-medium">{detectedStandard.standardTitle}</div>
                <div className="text-[11px] text-blue-600 font-normal">{detectedStandard.scheme}</div>
              </div>
            </div>

            <div className="pt-2 border-t border-slate-200 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="text-slate-500">
                Requirements generated: <strong className="text-slate-800">{dynamicRequirements.length}</strong>
              </span>
              <span className="text-slate-500">
                Files queued for upload: <strong className="text-slate-800">{attachedFiles.length}</strong>
              </span>
            </div>
          </div>

          <div className="flex justify-between pt-4 border-t border-slate-100">
            <Button variant="outline" onClick={() => setCurrentStep(4)} icon={<ArrowLeft className="w-4 h-4" />}>
              Back
            </Button>
            <Button
              variant="primary"
              onClick={handleFinalSubmit}
              isLoading={isSubmitting}
              icon={<Check className="w-4 h-4" />}
            >
              Create Application
            </Button>
          </div>
        </div>
      )}
    </div>
  );
};

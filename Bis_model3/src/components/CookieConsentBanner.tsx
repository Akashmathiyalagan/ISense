import React, { useEffect, useRef, useState } from 'react';
import { Cookie, ShieldCheck, SlidersHorizontal, X } from 'lucide-react';
import {
  CookieConsentRecord,
  getStoredConsent,
  POLICY_VERSION,
  saveConsent,
} from '../utils/cookieConsent';
import { apiClient } from '../services/api';

async function syncAuditConsentIfAuthenticated(record: CookieConsentRecord): Promise<void> {
  try {
    const token = localStorage.getItem('isense_auth_token');
    if (!token) return;
    await apiClient.post('/api/privacy/consent', {
      consentVersion: record.consentVersion,
      policyVersion: record.policyVersion,
      decision: record.decision,
      categories: record.categories,
      source: record.source,
    });
  } catch {
    // Best-effort audit logging; consent persistence is first-party and must never fail on network
  }
}

export const CookieConsentBanner: React.FC = () => {
  const [visible, setVisible] = useState<boolean>(() => getStoredConsent() === null);
  const [customising, setCustomising] = useState(false);
  const [analytics, setAnalytics] = useState(false);
  const [functional, setFunctional] = useState(false);
  const [marketing, setMarketing] = useState(false);
  const primaryActionRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const onConsentChanged = (e: Event) => {
      const detail = (e as CustomEvent<CookieConsentRecord>).detail;
      if (detail) {
        setVisible(false);
        setCustomising(false);
      }
    };
    window.addEventListener('isense:consent-changed', onConsentChanged);
    return () => window.removeEventListener('isense:consent-changed', onConsentChanged);
  }, []);

  useEffect(() => {
    if (visible && primaryActionRef.current) {
      primaryActionRef.current.focus();
    }
  }, [visible]);

  useEffect(() => {
    if (!customising) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setCustomising(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [customising]);

  if (!visible) return null;

  const handleAcceptAll = () => {
    const rec = saveConsent(
      'accepted_all',
      { analytics: true, functional: true, marketing: true },
      'banner'
    );
    void syncAuditConsentIfAuthenticated(rec);
    setVisible(false);
  };

  const handleRejectOptional = () => {
    const rec = saveConsent(
      'rejected_optional',
      { analytics: false, functional: false, marketing: false },
      'banner'
    );
    void syncAuditConsentIfAuthenticated(rec);
    setVisible(false);
  };

  const handleSaveCustom = () => {
    const rec = saveConsent(
      'customised',
      { analytics, functional, marketing },
      'banner'
    );
    void syncAuditConsentIfAuthenticated(rec);
    setVisible(false);
  };

  return (
    <div
      role="dialog"
      aria-label="Cookie consent preferences"
      aria-modal={customising ? 'true' : 'false'}
      className="fixed bottom-4 left-4 right-4 z-40 mx-auto max-w-4xl rounded-2xl border border-slate-200 bg-white p-5 shadow-xl"
    >
      <div className="flex flex-col gap-4">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
              <Cookie className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">Your Privacy &amp; Cookie Preferences</h2>
              <p className="mt-1 text-xs leading-relaxed text-slate-600">
                ISense uses strictly necessary cookies for secure authentication and CSRF protection. Optional categories
                are off until you choose them (Policy v{POLICY_VERSION}).
              </p>
            </div>
          </div>
          {customising && (
            <button
              type="button"
              onClick={() => setCustomising(false)}
              aria-label="Close custom cookie preferences"
              className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>

        {customising && (
          <div className="grid grid-cols-1 gap-2.5 rounded-xl border border-slate-200 bg-slate-50 p-3.5 sm:grid-cols-2">
            <div className="rounded-lg border border-slate-200 bg-white p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-900">
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" /> Strictly Necessary
                </span>
                <span className="rounded bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                  Always Active
                </span>
              </div>
              <p className="mt-1 text-[11px] text-slate-500">
                Required for session authentication (`isense_session`), CSRF protection (`isense_csrf`), and saving your consent choice.
              </p>
            </div>

            <label className="flex cursor-pointer flex-col justify-between rounded-lg border border-slate-200 bg-white p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-900">Functional</span>
                <input
                  type="checkbox"
                  checked={functional}
                  onChange={(e) => setFunctional(e.target.checked)}
                  aria-label="Enable Functional cookies"
                  className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                />
              </div>
              <p className="mt-1 text-[11px] text-slate-500">
                Preserves non-sensitive form drafts in browser session storage between page refreshes.
              </p>
            </label>

            <label className="flex cursor-pointer flex-col justify-between rounded-lg border border-slate-200 bg-white p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-900">Analytics</span>
                <input
                  type="checkbox"
                  checked={analytics}
                  onChange={(e) => setAnalytics(e.target.checked)}
                  aria-label="Enable Analytics cookies"
                  className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                />
              </div>
              <p className="mt-1 text-[11px] text-slate-500">
                Reserved for product usage telemetry. No third-party analytics SDKs are currently active.
              </p>
            </label>

            <label className="flex cursor-pointer flex-col justify-between rounded-lg border border-slate-200 bg-white p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-900">Marketing</span>
                <input
                  type="checkbox"
                  checked={marketing}
                  onChange={(e) => setMarketing(e.target.checked)}
                  aria-label="Enable Marketing cookies"
                  className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                />
              </div>
              <p className="mt-1 text-[11px] text-slate-500">
                Reserved for campaign attribution. No advertising pixels or external trackers are active.
              </p>
            </label>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={() => setCustomising((prev) => !prev)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            {customising ? 'Hide Options' : 'Customise Preferences'}
          </button>
          <button
            type="button"
            onClick={handleRejectOptional}
            className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            Reject Optional
          </button>
          {customising ? (
            <button
              type="button"
              onClick={handleSaveCustom}
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              Save Preferences
            </button>
          ) : (
            <button
              ref={primaryActionRef}
              type="button"
              onClick={handleAcceptAll}
              className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              Accept All
            </button>
          )}
        </div>
      </div>
    </div>
  );
};

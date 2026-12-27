export const CONSENT_STORAGE_KEY = 'isense_cookie_consent';
export const CONSENT_COOKIE_NAME = 'isense_consent';
export const CONSENT_VERSION = '1.0';
export const POLICY_VERSION = '2026-12-01';
export const CONSENT_MAX_AGE_DAYS = 180;

export interface CookieConsentCategories {
  strictlyNecessary: true;
  analytics: boolean;
  functional: boolean;
  marketing: boolean;
}

export type ConsentDecision = 'accepted_all' | 'rejected_optional' | 'customised';
export type ConsentSource = 'banner' | 'settings';

export interface CookieConsentRecord {
  consentVersion: string;
  policyVersion: string;
  decision: ConsentDecision;
  categories: CookieConsentCategories;
  timestamp: string;
  expiresAt: string;
  source: ConsentSource;
}

function isRecordValid(parsed: unknown): parsed is CookieConsentRecord {
  if (!parsed || typeof parsed !== 'object') return false;
  const rec = parsed as Partial<CookieConsentRecord>;
  if (rec.consentVersion !== CONSENT_VERSION || rec.policyVersion !== POLICY_VERSION) {
    return false;
  }
  if (!rec.categories || rec.categories.strictlyNecessary !== true) {
    return false;
  }
  if (!rec.expiresAt || Number.isNaN(Date.parse(rec.expiresAt))) {
    return false;
  }
  return Date.now() < Date.parse(rec.expiresAt);
}

export function getStoredConsent(): CookieConsentRecord | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.localStorage.getItem(CONSENT_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (isRecordValid(parsed)) {
        return parsed;
      }
      window.localStorage.removeItem(CONSENT_STORAGE_KEY);
    }
  } catch {
    // Ignore malformed localStorage entries
  }
  return null;
}

export function enforceConsentPolicies(record: CookieConsentRecord): void {
  if (typeof window === 'undefined') return;
  // Never touch strictly necessary auth cookies/tokens (`isense_session`, `isense_csrf`).
  if (!record.categories.functional) {
    try {
      window.sessionStorage.removeItem('isense_register_draft');
      window.sessionStorage.removeItem('isense_new_app_draft');
    } catch {
      // ignore storage errors
    }
  }
}

export function saveConsent(
  decision: ConsentDecision,
  optionalCategories: { analytics: boolean; functional: boolean; marketing: boolean },
  source: ConsentSource
): CookieConsentRecord {
  const now = new Date();
  const expiresAt = new Date(now.getTime() + CONSENT_MAX_AGE_DAYS * 86_400_000);
  const record: CookieConsentRecord = {
    consentVersion: CONSENT_VERSION,
    policyVersion: POLICY_VERSION,
    decision,
    categories: {
      strictlyNecessary: true,
      analytics: Boolean(optionalCategories.analytics),
      functional: Boolean(optionalCategories.functional),
      marketing: Boolean(optionalCategories.marketing),
    },
    timestamp: now.toISOString(),
    expiresAt: expiresAt.toISOString(),
    source,
  };

  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(CONSENT_STORAGE_KEY, JSON.stringify(record));
    } catch {
      // ignore storage errors
    }

    const maxAgeSec = CONSENT_MAX_AGE_DAYS * 86_400;
    const secureFlag = window.location.protocol === 'https:' ? '; Secure' : '';
    const compactCookie = encodeURIComponent(
      JSON.stringify({
        v: CONSENT_VERSION,
        p: POLICY_VERSION,
        d: decision,
        a: record.categories.analytics ? 1 : 0,
        f: record.categories.functional ? 1 : 0,
        m: record.categories.marketing ? 1 : 0,
      })
    );
    document.cookie = `${CONSENT_COOKIE_NAME}=${compactCookie}; Path=/; Max-Age=${maxAgeSec}; SameSite=Lax${secureFlag}`;
    enforceConsentPolicies(record);
    window.dispatchEvent(new CustomEvent('isense:consent-changed', { detail: record }));
  }

  return record;
}

export function withdrawOptionalConsent(source: ConsentSource = 'settings'): CookieConsentRecord {
  return saveConsent(
    'rejected_optional',
    { analytics: false, functional: false, marketing: false },
    source
  );
}

export function hasConsentFor(category: 'analytics' | 'functional' | 'marketing'): boolean {
  const current = getStoredConsent();
  if (!current) return false;
  return Boolean(current.categories[category]);
}

import React, { useEffect, useRef, useState } from 'react';
import { ChevronDown, Search } from 'lucide-react';

export interface CountryOption {
  iso: string;
  flag: string;
  name: string;
  dialCode: string;
}

export const COUNTRY_OPTIONS: CountryOption[] = [
  { iso: 'IN', flag: '🇮🇳', name: 'India', dialCode: '+91' },
  { iso: 'US', flag: '🇺🇸', name: 'United States', dialCode: '+1' },
  { iso: 'GB', flag: '🇬🇧', name: 'United Kingdom', dialCode: '+44' },
  { iso: 'AE', flag: '🇦🇪', name: 'United Arab Emirates', dialCode: '+971' },
  { iso: 'SG', flag: '🇸🇬', name: 'Singapore', dialCode: '+65' },
  { iso: 'AU', flag: '🇦🇺', name: 'Australia', dialCode: '+61' },
  { iso: 'DE', flag: '🇩🇪', name: 'Germany', dialCode: '+49' },
  { iso: 'CN', flag: '🇨🇳', name: 'China', dialCode: '+86' },
  { iso: 'JP', flag: '🇯🇵', name: 'Japan', dialCode: '+81' },
  { iso: 'KR', flag: '🇰🇷', name: 'South Korea', dialCode: '+82' },
  { iso: 'TW', flag: '🇹🇼', name: 'Taiwan', dialCode: '+886' },
  { iso: 'CA', flag: '🇨🇦', name: 'Canada', dialCode: '+1' },
  { iso: 'FR', flag: '🇫🇷', name: 'France', dialCode: '+33' },
  { iso: 'IT', flag: '🇮🇹', name: 'Italy', dialCode: '+39' },
  { iso: 'MY', flag: '🇲🇾', name: 'Malaysia', dialCode: '+60' },
  { iso: 'TH', flag: '🇹🇭', name: 'Thailand', dialCode: '+66' },
  { iso: 'VN', flag: '🇻🇳', name: 'Vietnam', dialCode: '+84' },
  { iso: 'SA', flag: '🇸🇦', name: 'Saudi Arabia', dialCode: '+966' },
  { iso: 'NL', flag: '🇳🇱', name: 'Netherlands', dialCode: '+31' },
  { iso: 'CH', flag: '🇨🇭', name: 'Switzerland', dialCode: '+41' },
  { iso: 'SE', flag: '🇸🇪', name: 'Sweden', dialCode: '+46' },
  { iso: 'ID', flag: '🇮🇩', name: 'Indonesia', dialCode: '+62' },
  { iso: 'BD', flag: '🇧🇩', name: 'Bangladesh', dialCode: '+880' },
  { iso: 'LK', flag: '🇱🇰', name: 'Sri Lanka', dialCode: '+94' },
  { iso: 'NP', flag: '🇳🇵', name: 'Nepal', dialCode: '+977' },
];

const TIMEZONE_TO_ISO: Record<string, string> = {
  'Asia/Kolkata': 'IN',
  'Asia/Calcutta': 'IN',
  'America/New_York': 'US',
  'America/Chicago': 'US',
  'America/Denver': 'US',
  'America/Los_Angeles': 'US',
  'Europe/London': 'GB',
  'Asia/Dubai': 'AE',
  'Asia/Singapore': 'SG',
  'Australia/Sydney': 'AU',
  'Australia/Melbourne': 'AU',
  'Europe/Berlin': 'DE',
  'Asia/Shanghai': 'CN',
  'Asia/Tokyo': 'JP',
  'Asia/Seoul': 'KR',
  'Asia/Taipei': 'TW',
  'America/Toronto': 'CA',
  'Europe/Paris': 'FR',
  'Europe/Rome': 'IT',
  'Asia/Kuala_Lumpur': 'MY',
  'Asia/Bangkok': 'TH',
  'Asia/Ho_Chi_Minh': 'VN',
  'Asia/Riyadh': 'SA',
};

export function detectDefaultCountryIso(savedCountryIso?: string): string {
  if (savedCountryIso) {
    const upper = savedCountryIso.trim().toUpperCase();
    if (COUNTRY_OPTIONS.some((c) => c.iso === upper)) {
      return upper;
    }
  }
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (tz && TIMEZONE_TO_ISO[tz]) {
      return TIMEZONE_TO_ISO[tz];
    }
    const lang = (navigator.language || '').toUpperCase();
    const region = lang.includes('-') ? lang.split('-')[1] : '';
    if (region && COUNTRY_OPTIONS.some((c) => c.iso === region)) {
      return region;
    }
  } catch {
    // Fall back to India (+91)
  }
  return 'IN';
}

export function splitPhoneValue(
  value: string,
  fallbackIso: string
): { iso: string; nationalNumber: string } {
  const trimmed = (value || '').trim();
  if (trimmed.startsWith('+')) {
    const compact = '+' + trimmed.slice(1).replace(/\D/g, '');
    const sorted = [...COUNTRY_OPTIONS].sort((a, b) => b.dialCode.length - a.dialCode.length);
    for (const c of sorted) {
      if (compact.startsWith(c.dialCode)) {
        let national = compact.slice(c.dialCode.length);
        // Prevent duplicate country code if user pasted +91+91...
        const bareCode = c.dialCode.slice(1);
        if (national.startsWith(bareCode) && national.length > 10) {
          national = national.slice(bareCode.length);
        }
        return { iso: c.iso, nationalNumber: national };
      }
    }
  }
  return {
    iso: fallbackIso,
    nationalNumber: trimmed.replace(/\D/g, ''),
  };
}

export function buildE164Phone(dialCode: string, nationalNumber: string): string {
  const digits = nationalNumber.replace(/\D/g, '').replace(/^0+/, '');
  if (!digits) return '';
  const bareCode = dialCode.replace(/\D/g, '');
  const cleanNational =
    digits.startsWith(bareCode) && digits.length >= bareCode.length + 7
      ? digits.slice(bareCode.length)
      : digits;
  return `+${bareCode}${cleanNational}`;
}

export function isValidInternationalPhone(e164: string): boolean {
  return /^\+[1-9]\d{6,14}$/.test((e164 || '').trim());
}

interface CountryPhoneInputProps {
  value: string;
  onChange: (e164Phone: string) => void;
  savedCountryIso?: string;
  required?: boolean;
  placeholder?: string;
  compact?: boolean;
}

export const CountryPhoneInput: React.FC<CountryPhoneInputProps> = ({
  value,
  onChange,
  savedCountryIso,
  required = false,
  placeholder = '9876543210',
  compact = false,
}) => {
  const manualOverrideRef = useRef(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const [selectedIso, setSelectedIso] = useState<string>(() => {
    const defaultIso = detectDefaultCountryIso(savedCountryIso);
    return splitPhoneValue(value, defaultIso).iso;
  });
  const [nationalNumber, setNationalNumber] = useState<string>(() => {
    const defaultIso = detectDefaultCountryIso(savedCountryIso);
    return splitPhoneValue(value, defaultIso).nationalNumber;
  });
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');

  useEffect(() => {
    if (!value) return;
    const parsed = splitPhoneValue(value, selectedIso);
    if (!manualOverrideRef.current && parsed.iso !== selectedIso) {
      setSelectedIso(parsed.iso);
    }
    if (parsed.nationalNumber !== nationalNumber) {
      setNationalNumber(parsed.nationalNumber);
    }
  }, [value]);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, []);

  const currentCountry = COUNTRY_OPTIONS.find((c) => c.iso === selectedIso) || COUNTRY_OPTIONS[0];

  const handleSelectCountry = (c: CountryOption) => {
    manualOverrideRef.current = true;
    setSelectedIso(c.iso);
    setOpen(false);
    setSearch('');
    onChange(nationalNumber ? buildE164Phone(c.dialCode, nationalNumber) : '');
  };

  const handleNumberChange = (raw: string) => {
    const trimmed = raw.trim();
    if (trimmed.startsWith('+')) {
      const parsed = splitPhoneValue(trimmed, selectedIso);
      if (!manualOverrideRef.current) {
        setSelectedIso(parsed.iso);
      }
      setNationalNumber(parsed.nationalNumber);
      const activeCountry =
        COUNTRY_OPTIONS.find((c) => c.iso === (manualOverrideRef.current ? selectedIso : parsed.iso)) ||
        currentCountry;
      onChange(
        parsed.nationalNumber ? buildE164Phone(activeCountry.dialCode, parsed.nationalNumber) : ''
      );
      return;
    }
    const digits = raw.replace(/\D/g, '');
    setNationalNumber(digits);
    onChange(digits ? buildE164Phone(currentCountry.dialCode, digits) : '');
  };

  const filteredCountries = COUNTRY_OPTIONS.filter((c) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      c.name.toLowerCase().includes(q) ||
      c.iso.toLowerCase().includes(q) ||
      c.dialCode.includes(q)
    );
  });

  const padY = compact ? 'py-1.5 text-xs' : 'py-2 text-sm';

  return (
    <div ref={containerRef} className="relative flex items-stretch">
      <button
        type="button"
        aria-label="Select country code"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className={`inline-flex items-center gap-1.5 bg-slate-50 border border-r-0 border-slate-300 rounded-l-lg px-2.5 ${padY} font-medium text-slate-700 hover:bg-slate-100 focus:outline-none focus:ring-2 focus:ring-blue-500 shrink-0`}
      >
        <span aria-hidden="true">{currentCountry.flag}</span>
        <span>{currentCountry.dialCode}</span>
        <ChevronDown className="w-3.5 h-3.5 text-slate-400" />
      </button>

      <input
        type="tel"
        required={required}
        value={nationalNumber}
        onChange={(e) => handleNumberChange(e.target.value)}
        placeholder={placeholder}
        aria-label="Phone number"
        className={`flex-1 min-w-0 bg-white border border-slate-300 rounded-r-lg px-3 ${padY} text-slate-800 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-500`}
      />

      {open && (
        <div
          role="listbox"
          aria-label="Country dialling codes"
          className="absolute left-0 top-full mt-1 z-50 w-72 bg-white border border-slate-200 rounded-xl shadow-lg overflow-hidden"
        >
          <div className="p-2 border-b border-slate-100 flex items-center gap-2">
            <Search className="w-3.5 h-3.5 text-slate-400 shrink-0" />
            <input
              type="text"
              autoFocus
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setOpen(false);
              }}
              placeholder="Search country or +code..."
              aria-label="Search country"
              className="w-full text-xs text-slate-800 placeholder-slate-400 focus:outline-none"
            />
          </div>
          <div className="max-h-56 overflow-y-auto divide-y divide-slate-50">
            {filteredCountries.length === 0 ? (
              <div className="px-3 py-3 text-xs text-slate-400 text-center">No matching countries</div>
            ) : (
              filteredCountries.map((c) => (
                <button
                  key={c.iso}
                  type="button"
                  role="option"
                  aria-selected={c.iso === currentCountry.iso}
                  onClick={() => handleSelectCountry(c)}
                  className={`w-full px-3 py-2 text-left text-xs flex items-center justify-between hover:bg-blue-50 ${
                    c.iso === currentCountry.iso ? 'bg-blue-50/70 font-semibold text-blue-700' : 'text-slate-700'
                  }`}
                >
                  <span className="flex items-center gap-2 truncate">
                    <span>{c.flag}</span>
                    <span className="truncate">{c.name}</span>
                  </span>
                  <span className="font-mono text-slate-500 ml-2 shrink-0">{c.dialCode}</span>
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
};

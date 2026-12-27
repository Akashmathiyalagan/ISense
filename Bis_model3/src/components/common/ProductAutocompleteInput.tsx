import React, { useEffect, useRef, useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import { apiClient } from '../../services/api';

export type StandardSuggestion = {
  standardCode: string;
  standardTitle?: string;
  verification: string;
  applicability?: string;
  sourceUrl?: string;
};

export type ProductSuggestion = {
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
  didYouMean?: string | null;
  fieldProvenance?: Record<string, string>;
};

interface ProductAutocompleteInputProps {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  onSelectSuggestion: (suggestion: ProductSuggestion) => void;
  placeholder?: string;
  className?: string;
  required?: boolean;
  maxLength?: number;
}

export const ProductAutocompleteInput: React.FC<ProductAutocompleteInputProps> = ({
  id = 'product-name',
  value,
  onChange,
  onSelectSuggestion,
  placeholder = 'e.g. Laptop, LED Bulb, Motorcycle Helmet, Electric Fan',
  className = '',
  required = true,
  maxLength = 120,
}) => {
  const [suggestions, setSuggestions] = useState<ProductSuggestion[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const [highlightedIndex, setHighlightedIndex] = useState(-1);
  const [fetchError, setFetchError] = useState('');
  const containerRef = useRef<HTMLDivElement | null>(null);
  const skipNextFetchRef = useRef(false);

  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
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

    const trimmed = value.trim();
    if (trimmed.length < 2) {
      setSuggestions([]);
      setIsSearching(false);
      setFetchError('');
      setDropdownOpen(false);
      setHighlightedIndex(-1);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setIsSearching(true);
      setFetchError('');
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
        setFetchError('Suggestions temporarily unavailable. You can still enter your product manually.');
      } finally {
        if (!controller.signal.aborted) {
          setIsSearching(false);
        }
      }
    }, 300);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [value]);

  const handleSelect = (item: ProductSuggestion) => {
    skipNextFetchRef.current = true;
    setDropdownOpen(false);
    setHighlightedIndex(-1);
    onSelectSuggestion(item);
  };

  return (
    <div ref={containerRef} className="relative min-w-0 flex-1">
      <input
        id={id}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          if (e.target.value.trim().length >= 2) setDropdownOpen(true);
        }}
        onFocus={() => {
          if (value.trim().length >= 2 && (suggestions.length > 0 || isSearching || fetchError)) {
            setDropdownOpen(true);
          }
        }}
        onKeyDown={(e) => {
          if (!dropdownOpen) return;
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setHighlightedIndex((prev) => (suggestions.length ? (prev + 1) % suggestions.length : -1));
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setHighlightedIndex((prev) =>
              suggestions.length ? (prev <= 0 ? suggestions.length - 1 : prev - 1) : -1
            );
          } else if (e.key === 'Enter' && highlightedIndex >= 0 && suggestions[highlightedIndex]) {
            e.preventDefault();
            handleSelect(suggestions[highlightedIndex]);
          } else if (e.key === 'Escape') {
            setDropdownOpen(false);
          }
        }}
        autoComplete="off"
        role="combobox"
        aria-expanded={dropdownOpen}
        aria-autocomplete="list"
        aria-controls={`${id}-autocomplete-list`}
        maxLength={maxLength}
        placeholder={placeholder}
        className={
          className ||
          'w-full rounded-xl border border-slate-200 bg-white px-4 py-3.5 pr-10 text-sm text-slate-900 outline-none transition placeholder:text-slate-400 focus:border-blue-500 focus:ring-2 focus:ring-blue-100'
        }
        required={required}
      />
      {isSearching && (
        <LoaderCircle className="h-4 w-4 animate-spin text-blue-600 absolute right-3.5 top-1/2 -translate-y-1/2" />
      )}

      {dropdownOpen && value.trim().length >= 2 && (
        <div
          id={`${id}-autocomplete-list`}
          role="listbox"
          className="absolute left-0 right-0 top-full z-30 mt-1.5 max-h-72 overflow-y-auto rounded-xl border border-slate-200 bg-white shadow-lg"
        >
          {isSearching && suggestions.length === 0 ? (
            <div className="flex items-center gap-2 px-4 py-3 text-xs text-slate-500">
              <LoaderCircle className="h-3.5 w-3.5 animate-spin text-blue-600" />
              <span>Searching BIS product catalogue &amp; metadata…</span>
            </div>
          ) : fetchError ? (
            <div className="px-4 py-3 text-xs text-amber-700 bg-amber-50/70">{fetchError}</div>
          ) : suggestions.length === 0 ? (
            <div className="px-4 py-3 text-xs text-slate-500">
              No matching products found. Continue typing or enter details manually.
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
                  onMouseDown={(e) => {
                    e.preventDefault();
                    handleSelect(item);
                  }}
                  className={`w-full px-4 py-2.5 text-left transition-colors border-b border-slate-100 last:border-b-0 flex items-start justify-between gap-3 ${
                    isActive ? 'bg-blue-50' : 'hover:bg-slate-50'
                  }`}
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-slate-900 truncate">
                      {item.didYouMean ? `Did you mean: ${item.productName}?` : item.productName}
                    </p>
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
  );
};

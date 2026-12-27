import axios, { AxiosError } from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

function getCookieValue(name: string): string | null {
  if (typeof document === 'undefined') return null;
  const prefix = `${name}=`;
  const parts = document.cookie.split(';');
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

apiClient.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('isense_auth_token');

    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`;
    }

    if (config.data instanceof FormData && config.headers) {
      delete config.headers['Content-Type'];
    }

    const method = (config.method || 'GET').toUpperCase();
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method) && config.headers) {
      const csrf = getCookieValue('isense_csrf');
      if (csrf) {
        config.headers['X-CSRF-Token'] = csrf;
      }
    }

    return config;
  },
  (error) => Promise.reject(error)
);

export const handleApiError = (error: unknown): string => {
  if (axios.isAxiosError(error)) {
    const err = error as AxiosError<{ message?: string; detail?: unknown }>;
    const status = err.response?.status;
    const detail = err.response?.data?.detail;

    if (typeof detail === 'string' && detail.trim()) {
      return detail;
    }

    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { loc?: unknown[]; msg?: string };
      const field = Array.isArray(first?.loc) ? String(first.loc[first.loc.length - 1] || '') : '';
      if (field === 'file') {
        return 'Required document file is missing or could not be transmitted.';
      }
      return first?.msg
        ? `Validation error${field ? ` (${field})` : ''}: ${first.msg}`
        : 'Required document information is missing or invalid.';
    }

    if (err.response?.data?.message) {
      return err.response.data.message;
    }

    if (status === 413) {
      return 'Document exceeds the permitted size limit.';
    }
    if (status === 422) {
      return 'Required document information is missing or invalid.';
    }

    if (
      err.code === 'ECONNABORTED' ||
      err.message.includes('Network Error')
    ) {
      return 'Backend service is currently offline or unreachable.';
    }

    return err.message;
  }

  return 'An unexpected error occurred while communicating with the server.';
};

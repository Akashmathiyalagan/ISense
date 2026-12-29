import { apiClient } from './api';
import { User, AuthResponse, UserRole } from '../types/user';

export interface LoginPayload {
  email: string;
  password?: string;
  isWhatsAppLogin?: boolean;
}

export interface LoginMfaRequired {
  mfaRequired: true;
  challengeToken: string;
  challengeType: 'totp' | 'email';
  message: string;
}

export interface LoginMfaVerified {
  user: User;
  token: string;
}

export interface RegisterPayload {
  fullName: string;
  email: string;
  phone?: string;
  password?: string;
  confirmPassword?: string;
  userType: UserRole;
  organisation?: string;
}

const getErrorMessage = (err: any, fallback: string): string => {
  if (!err?.response) {
    return 'Unable to connect to the server. Please check your connection and retry.';
  }
  const data = err.response?.data;
  if (typeof data?.detail === 'string' && data.detail.trim()) {
    return data.detail;
  }
  if (typeof data?.detail?.message === 'string' && data.detail.message.trim()) {
    return data.detail.message;
  }
  if (typeof data?.message === 'string' && data.message.trim()) {
    return data.message;
  }
  if (err.response?.status === 503) {
    return 'Service temporarily unavailable. Please try again later.';
  }
  return err.message || fallback;
};

export interface RegisterInitiatePayload {
  fullName: string;
  companyName: string;
  email: string;
  phoneNumber: string;
  password: string;
}

export interface PendingRegistrationState {
  registrationId: string;
  registrationToken?: string;
  fullName: string;
  companyName: string;
  maskedEmail: string;
  maskedPhone: string;
  emailVerified: boolean;
  whatsappVerified: boolean;
  registrationStatus: string;
  expiresAt: number;
}

export const authApi = {
  login: async (credentials: LoginPayload): Promise<AuthResponse | LoginMfaRequired> => {
    try {
      const response = await apiClient.post<AuthResponse | LoginMfaRequired>(
        '/api/auth/login',
        credentials
      );
      return response.data;
    } catch (err: any) {
      const enriched: any = new Error(getErrorMessage(err, 'Invalid email or password.'));
      enriched.status = err?.response?.status;
      enriched.isNetworkError = !err?.response;
      throw enriched;
    }
  },

  verifyLoginChallenge: async (challengeToken: string, code: string): Promise<LoginMfaVerified> => {
    try {
      const response = await apiClient.post<LoginMfaVerified>('/api/auth/login/verify', {
        challengeToken,
        code,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to verify sign-in.'));
    }
  },

  getTotpStatus: async (): Promise<{ enabled: boolean; recoveryCodesRemaining: number }> => {
    const response = await apiClient.get('/api/security/totp/status');
    return response.data;
  },

  setupTotp: async (currentPassword: string): Promise<{ secret: string; otpauthUri: string; message: string }> => {
    try {
      const response = await apiClient.post('/api/security/totp/setup', { currentPassword });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to start authenticator setup.'));
    }
  },

  enableTotp: async (code: string): Promise<{ enabled: boolean; recoveryCodes: string[] }> => {
    try {
      const response = await apiClient.post('/api/security/totp/enable', { code });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to enable two-step verification.'));
    }
  },

  disableTotp: async (currentPassword: string, code: string): Promise<{ enabled: boolean }> => {
    try {
      const response = await apiClient.post('/api/security/totp/disable', { currentPassword, code });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to disable two-step verification.'));
    }
  },

  regenerateRecoveryCodes: async (code: string): Promise<{ recoveryCodes: string[] }> => {
    try {
      const response = await apiClient.post('/api/security/totp/recovery-codes', { code });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to regenerate recovery codes.'));
    }
  },

  getSecurityActivity: async (): Promise<{ events: Array<Record<string, unknown>>; total: number }> => {
    const response = await apiClient.get('/api/security/activity');
    return response.data;
  },

  register: async (payload: RegisterPayload): Promise<AuthResponse> => {
    try {
      const response = await apiClient.post<AuthResponse>(
        '/api/auth/register',
        payload
      );
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Registration failed'));
    }
  },

  initiateRegistration: async (payload: RegisterInitiatePayload): Promise<PendingRegistrationState> => {
    try {
      const response = await apiClient.post<PendingRegistrationState>(
        '/api/auth/register/initiate',
        payload
      );
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to initiate registration'));
    }
  },

  updatePendingContact: async (payload: {
    registrationId: string;
    registrationToken: string;
    email?: string;
    phoneNumber?: string;
  }): Promise<PendingRegistrationState> => {
    try {
      const response = await apiClient.post<PendingRegistrationState>(
        '/api/auth/register/update-contact',
        payload
      );
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to update contact details'));
    }
  },

  requestEmailOtp: async (registrationId: string, registrationToken: string): Promise<{ maskedEmail: string; cooldownSeconds: number; message: string }> => {
    try {
      const response = await apiClient.post('/api/auth/register/email/request-otp', {
        registrationId,
        registrationToken,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to send email verification code'));
    }
  },

  verifyEmailOtp: async (registrationId: string, registrationToken: string, otp: string): Promise<PendingRegistrationState> => {
    try {
      const response = await apiClient.post<PendingRegistrationState>('/api/auth/register/email/verify', {
        registrationId,
        registrationToken,
        otp,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Email verification failed'));
    }
  },

  requestWhatsAppOtp: async (registrationId: string, registrationToken: string): Promise<{ maskedPhone: string; cooldownSeconds: number; message: string }> => {
    try {
      const response = await apiClient.post('/api/auth/register/whatsapp/request-otp', {
        registrationId,
        registrationToken,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to send WhatsApp verification code'));
    }
  },

  verifyWhatsAppOtp: async (registrationId: string, registrationToken: string, otp: string): Promise<PendingRegistrationState> => {
    try {
      const response = await apiClient.post<PendingRegistrationState>('/api/auth/register/whatsapp/verify', {
        registrationId,
        registrationToken,
        otp,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'WhatsApp verification failed'));
    }
  },

  completeRegistration: async (registrationId: string, registrationToken: string): Promise<AuthResponse> => {
    try {
      const response = await apiClient.post<AuthResponse>('/api/auth/register/complete', {
        registrationId,
        registrationToken,
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to complete account activation'));
    }
  },

  deleteAccount: async (password: string, confirmation: string): Promise<{ status: string; message: string }> => {
    try {
      const response = await apiClient.delete<{ status: string; message: string }>('/api/auth/account', {
        data: { password, confirmation },
      });
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to delete account. Please check your password and try again.'));
    }
  },

  forgotPassword: async (email: string): Promise<{ message: string }> => {
    try {
      const response = await apiClient.post<{ message: string }>(
        '/api/auth/forgot-password',
        { email }
      );
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to request password reset'));
    }
  },

  resetPassword: async (
    token: string,
    newPassword: string,
    verificationCode?: string
  ): Promise<{ message: string }> => {
    try {
      const response = await apiClient.post<{ message: string }>(
        '/api/auth/reset-password',
        { token, newPassword, verificationCode }
      );
      return response.data;
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to reset password'));
    }
  },

  getCurrentUser: async (): Promise<User | null> => {
    try {
      const response = await apiClient.get<User>('/api/auth/me');
      return response.data;
    } catch (err: any) {
      if (err.response?.status === 401) {
        return null;
      }

      throw new Error(
        getErrorMessage(err, 'Unable to validate authentication session')
      );
    }
  },

  logout: async (): Promise<void> => {
    try {
      await apiClient.post('/api/auth/logout');
    } catch (err: any) {
      console.error('Server logout failed:', getErrorMessage(err, 'Unknown error'));
    }
  },
};

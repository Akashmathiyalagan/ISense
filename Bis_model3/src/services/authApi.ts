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

function base64UrlToBytes(value: string): Uint8Array {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4);
  const binary = window.atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function bytesToBase64Url(value: ArrayBuffer): string {
  const bytes = new Uint8Array(value);
  let binary = '';
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return window.btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function serializePasskeyCredential(credential: PublicKeyCredential): Record<string, unknown> {
  const response = credential.response;
  const common = {
    id: credential.id,
    rawId: bytesToBase64Url(credential.rawId),
    type: credential.type,
    clientExtensionResults: credential.getClientExtensionResults(),
    authenticatorAttachment: credential.authenticatorAttachment,
  };
  if (response instanceof AuthenticatorAttestationResponse) {
    return {
      ...common,
      response: {
        clientDataJSON: bytesToBase64Url(response.clientDataJSON),
        attestationObject: bytesToBase64Url(response.attestationObject),
        transports: response.getTransports?.() || [],
      },
    };
  }
  if (response instanceof AuthenticatorAssertionResponse) {
    return {
      ...common,
      response: {
        clientDataJSON: bytesToBase64Url(response.clientDataJSON),
        authenticatorData: bytesToBase64Url(response.authenticatorData),
        signature: bytesToBase64Url(response.signature),
        userHandle: response.userHandle ? bytesToBase64Url(response.userHandle) : null,
      },
    };
  }
  throw new Error('Unsupported passkey response.');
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

  registerPasskey: async (currentPassword: string): Promise<{ message: string }> => {
    try {
      if (!window.PublicKeyCredential || !navigator.credentials) throw new Error('This browser does not support passkeys.');
      const setup = await apiClient.post<{ challengeToken: string; options: Record<string, any> }>(
        '/api/security/passkeys/registration-options',
        { currentPassword }
      );
      const options = setup.data.options as any;
      options.challenge = base64UrlToBytes(options.challenge);
      options.user.id = base64UrlToBytes(options.user.id);
      options.excludeCredentials = (options.excludeCredentials || []).map((item: any) => ({
        ...item,
        id: base64UrlToBytes(item.id),
      }));
      const credential = await navigator.credentials.create({ publicKey: options }) as PublicKeyCredential | null;
      if (!credential) throw new Error('Passkey registration was cancelled.');
      const response = await apiClient.post<{ message: string }>('/api/security/passkeys/registration-verify', {
        challengeToken: setup.data.challengeToken,
        credential: serializePasskeyCredential(credential),
      });
      return response.data;
    } catch (err: any) {
      if (err instanceof Error && !err.response) throw err;
      throw new Error(getErrorMessage(err, 'Unable to register passkey.'));
    }
  },

  authenticateWithPasskey: async (email: string): Promise<LoginMfaVerified> => {
    try {
      if (!window.PublicKeyCredential || !navigator.credentials) throw new Error('This browser does not support passkeys.');
      const setup = await apiClient.post<{ challengeToken: string; options: Record<string, any> }>(
        '/api/security/passkeys/authentication-options',
        { email }
      );
      const options = setup.data.options as any;
      options.challenge = base64UrlToBytes(options.challenge);
      options.allowCredentials = (options.allowCredentials || []).map((item: any) => ({
        ...item,
        id: base64UrlToBytes(item.id),
      }));
      const credential = await navigator.credentials.get({ publicKey: options }) as PublicKeyCredential | null;
      if (!credential) throw new Error('Passkey sign-in was cancelled.');
      const response = await apiClient.post<LoginMfaVerified>('/api/security/passkeys/authentication-verify', {
        challengeToken: setup.data.challengeToken,
        credential: serializePasskeyCredential(credential),
      });
      return response.data;
    } catch (err: any) {
      if (err instanceof Error && !err.response) throw err;
      throw new Error(getErrorMessage(err, 'Unable to sign in with passkey.'));
    }
  },

  listPasskeys: async (): Promise<Array<{ id: string; deviceName: string; createdAt: string; lastUsedAt?: string | null }>> => {
    const response = await apiClient.get<{ passkeys: Array<{ id: string; deviceName: string; createdAt: string; lastUsedAt?: string | null }> }>('/api/security/passkeys');
    return response.data.passkeys || [];
  },

  deletePasskey: async (id: string, currentPassword: string): Promise<void> => {
    try {
      await apiClient.delete(`/api/security/passkeys/${encodeURIComponent(id)}`, { data: { currentPassword } });
    } catch (err: any) {
      throw new Error(getErrorMessage(err, 'Unable to remove passkey.'));
    }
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

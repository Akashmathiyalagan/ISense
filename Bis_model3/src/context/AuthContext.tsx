import React, { createContext, useContext, useState, useEffect, ReactNode } from 'react';
import { User } from '../types/user';
import { authApi, LoginPayload, RegisterPayload } from '../services/authApi';
import { notificationApi } from '../services/notificationApi';
import { ttlCache } from '../utils/cache';

export interface LoginResult {
  ok: boolean;
  error?: string;
  status?: number;
  isNetworkError?: boolean;
  requiresMfa?: boolean;
  challengeToken?: string;
  challengeType?: 'totp' | 'email';
}

interface AuthContextType {
  currentUser: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  authError: string | null;
  login: (credentials: LoginPayload) => Promise<boolean>;
  loginWithStatus: (credentials: LoginPayload) => Promise<LoginResult>;
  register: (payload: RegisterPayload) => Promise<boolean>;
  completeVerifiedSession: (user: User, token: string) => void;
  deleteAccount: (password: string, confirmation: string) => Promise<void>;
  logout: () => Promise<void>;
  updateProfile: (updatedData: Partial<User>) => void;
}

export const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [currentUser, setCurrentUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [authError, setAuthError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    const checkAuth = async () => {
      const storedToken = localStorage.getItem('isense_auth_token');

      if (!storedToken) {
        if (active) {
          setCurrentUser(null);
          setIsLoading(false);
        }
        return;
      }

      try {
        const user = await authApi.getCurrentUser();

        if (!active) return;

        if (user) {
          setCurrentUser(user);
          localStorage.setItem('isense_user', JSON.stringify(user));
        } else {
          localStorage.removeItem('isense_auth_token');
          localStorage.removeItem('isense_user');
          setCurrentUser(null);
        }
      } catch (error) {
        if (!active) return;

        setCurrentUser(null);
        setAuthError('Unable to validate your session. Please try again.');
      } finally {
        if (active) setIsLoading(false);
      }
    };

    checkAuth();

    return () => {
      active = false;
    };
  }, []);

  const loginWithStatus = async (credentials: LoginPayload): Promise<LoginResult> => {
    setIsLoading(true);
    setAuthError(null);

    try {
      const response = await authApi.login(credentials);

      if ('mfaRequired' in response && response.mfaRequired) {
        return {
          ok: false,
          requiresMfa: true,
          challengeToken: response.challengeToken,
          challengeType: response.challengeType,
        };
      }

      if (!response.token || !response.user) {
        throw new Error('Invalid authentication response from server.');
      }

      ttlCache.clear();
      localStorage.setItem('isense_auth_token', response.token);
      localStorage.setItem('isense_user', JSON.stringify(response.user));
      setCurrentUser(response.user);

      return { ok: true };
    } catch (err: any) {
      const msg = err?.message || 'Invalid email or password.';
      setCurrentUser(null);
      setAuthError(msg);
      return {
        ok: false,
        error: msg,
        status: err?.status,
        isNetworkError: Boolean(err?.isNetworkError),
      };
    } finally {
      setIsLoading(false);
    }
  };

  const login = async (credentials: LoginPayload): Promise<boolean> => {
    const res = await loginWithStatus(credentials);
    return res.ok;
  };

  const register = async (payload: RegisterPayload): Promise<boolean> => {
    setIsLoading(true);
    setAuthError(null);

    try {
      const response = await authApi.register(payload);

      if (!response.token || !response.user) {
        throw new Error('Invalid registration response from server.');
      }

      ttlCache.clear();
      localStorage.setItem('isense_auth_token', response.token);
      localStorage.setItem('isense_user', JSON.stringify(response.user));
      setCurrentUser(response.user);

      return true;
    } catch (err: any) {
      setCurrentUser(null);
      setAuthError(err.message || 'Registration failed');
      return false;
    } finally {
      setIsLoading(false);
    }
  };

  const completeVerifiedSession = (user: User, token: string): void => {
    ttlCache.clear();
    localStorage.setItem('isense_auth_token', token);
    localStorage.setItem('isense_user', JSON.stringify(user));
    setCurrentUser(user);
    setAuthError(null);
  };

  const deleteAccount = async (password: string, confirmation: string): Promise<void> => {
    await authApi.deleteAccount(password, confirmation);
    ttlCache.clear();
    localStorage.removeItem('isense_auth_token');
    localStorage.removeItem('isense_user');
    try {
      sessionStorage.clear();
      sessionStorage.setItem('isense_account_deleted', '1');
    } catch {
      // ignore storage errors
    }
    setCurrentUser(null);
    setAuthError(null);
  };

  const logout = async (): Promise<void> => {
    try {
      await notificationApi.removePushSubscription();
    } catch {
      // Best-effort cleanup of Web Push subscription on logout
    }
    await authApi.logout();
    ttlCache.clear();

    localStorage.removeItem('isense_auth_token');
    localStorage.removeItem('isense_user');

    setCurrentUser(null);
    setAuthError(null);
  };

  const updateProfile = (updatedData: Partial<User>) => {
    if (currentUser) {
      const updated = { ...currentUser, ...updatedData };

      setCurrentUser(updated);
      localStorage.setItem('isense_user', JSON.stringify(updated));
    }
  };

  return (
    <AuthContext.Provider
      value={{
        currentUser,
        isAuthenticated: !!currentUser,
        isLoading,
        authError,
        login,
        loginWithStatus,
        register,
        completeVerifiedSession,
        deleteAccount,
        logout,
        updateProfile,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }

  return context;
};

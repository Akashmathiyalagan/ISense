import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { PageHeader } from '../components/layout/PageHeader';
import { Button } from '../components/common/Button';
import { apiClient, handleApiError } from '../services/api';
import { authApi } from '../services/authApi';
import { notificationApi, NotificationCapabilities } from '../services/notificationApi';
import { useAuth } from '../hooks/useAuth';
import { CountryPhoneInput } from '../components/common/CountryPhoneInput';
import { PasswordInput } from '../components/common/PasswordInput';
import { formatRoleLabel } from '../utils/roles';
import {
  CookieConsentRecord,
  getStoredConsent,
  POLICY_VERSION,
  saveConsent,
  withdrawOptionalConsent,
} from '../utils/cookieConsent';
import {
  User as UserIcon,
  Lock,
  Bell,
  Shield,
  SlidersHorizontal,
  HelpCircle,
  Trash2,
  CheckCircle2,
  Clock,
  AlertCircle,
  Unlink,
  LoaderCircle,
  LogOut,
  X,
} from 'lucide-react';

type SettingsSection =
  | 'profile'
  | 'security'
  | 'notifications'
  | 'privacy'
  | 'preferences'
  | 'support'
  | 'delete';

interface WhatsAppLinkState {
  status: 'not_connected' | 'pending_verification' | 'connected';
  maskedPhone: string | null;
  verified: boolean;
  linkedAt: string | null;
  lastMessageAt: string | null;
}

interface UserSettingsPayload {
  settingsVersion: number;
  emailVerificationSent?: boolean;
  profile: {
    fullName: string;
    organisation: string;
    email: string;
    emailVerified: boolean;
    pendingEmail?: string | null;
    phone?: string | null;
    whatsappVerified: boolean;
    applicantCountry: string;
    countryOfManufacture: string;
    factoryLocation: string;
    userType: string;
    role: string;
    requiresApplicationReview: boolean;
  };
  notifications: {
    inAppNotifications?: boolean;
    emailNotifications: boolean;
    whatsappNotifications: boolean;
    whatsappOptIn?: boolean;
    desktopNotifications?: boolean;
    criticalNotifications?: boolean;
    importantNotifications?: boolean;
    routineNotifications?: boolean;
    applicationStatusUpdates: boolean;
    documentValidationUpdates: boolean;
    regulatoryNotifications: boolean;
    securityAlerts: boolean;
  };
  notificationCapabilities?: NotificationCapabilities;
  preferences: {
    language: string;
    timezone: string;
    dateFormat: string;
    appearance: 'light' | 'dark' | 'system';
  };
  security: {
    emailVerified: boolean;
    whatsappVerified: boolean;
    activeSessionsCount: number;
    lastPasswordChangedAt?: string | null;
  };
}

export const Settings: React.FC = () => {
  const { currentUser, updateProfile, logout, deleteAccount } = useAuth();
  const navigate = useNavigate();

  const [activeSection, setActiveSection] = useState<SettingsSection>('profile');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [settingsVersion, setSettingsVersion] = useState<number>(1);

  // Profile & Company state
  const [profile, setProfile] = useState({
    fullName: currentUser?.fullName || '',
    organisation: currentUser?.organisation || '',
    email: currentUser?.email || '',
    emailVerified: true,
    pendingEmail: '' as string | null,
    applicantCountry: 'India',
    countryOfManufacture: 'India',
    factoryLocation: '',
    userType: currentUser?.userType || 'Manufacturer',
    role: currentUser?.role || 'manufacturer',
    requiresApplicationReview: false,
  });
  const [emailOtpInput, setEmailOtpInput] = useState('');
  const [emailVerifyBusy, setEmailVerifyBusy] = useState(false);

  // WhatsApp Linking state
  const [waLink, setWaLink] = useState<WhatsAppLinkState>({
    status: 'not_connected',
    maskedPhone: null,
    verified: false,
    linkedAt: null,
    lastMessageAt: null,
  });
  const [waLoading, setWaLoading] = useState(true);
  const [waBusy, setWaBusy] = useState(false);
  const [phoneInput, setPhoneInput] = useState('');
  const [otpInput, setOtpInput] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [waError, setWaError] = useState('');
  const [waSuccess, setWaSuccess] = useState('');

  // Security state
  const [secInfo, setSecInfo] = useState({
    emailVerified: true,
    whatsappVerified: false,
    activeSessionsCount: 1,
    lastPasswordChangedAt: null as string | null,
  });
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmNewPassword, setConfirmNewPassword] = useState('');
  const [revokeOthersOnPwChange, setRevokeOthersOnPwChange] = useState(true);
  const [pwdBusy, setPwdBusy] = useState(false);
  const [resetEmailBusy, setResetEmailBusy] = useState(false);

  // Stage 2.18: remembered browser/device inventory.
  const [trustedDevices, setTrustedDevices] = useState<Array<{
    id: string;
    deviceName: string;
    lastIp?: string | null;
    lastSeenAt?: string | null;
    lastLoginAt?: string | null;
    currentDevice: boolean;
  }>>([]);
  const [devicesLoading, setDevicesLoading] = useState(false);
  const [devicesError, setDevicesError] = useState("");
  const [revokingDeviceId, setRevokingDeviceId] = useState<string | null>(null);

  const [totpEnabled, setTotpEnabled] = useState(false);
  const [recoveryCodesRemaining, setRecoveryCodesRemaining] = useState(0);
  const [mfaPassword, setMfaPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');
  const [mfaSecret, setMfaSecret] = useState('');
  const [mfaSetupBusy, setMfaSetupBusy] = useState(false);
  const [mfaBusy, setMfaBusy] = useState(false);
  const [mfaError, setMfaError] = useState('');
  const [mfaMessage, setMfaMessage] = useState('');
  const [newRecoveryCodes, setNewRecoveryCodes] = useState<string[]>([]);
  const [securityEvents, setSecurityEvents] = useState<Array<Record<string, unknown>>>([]);
  const [passkeys, setPasskeys] = useState<Array<{ id: string; deviceName: string; createdAt: string; lastUsedAt?: string | null }>>([]);
  const [passkeyPassword, setPasskeyPassword] = useState('');
  const [passkeyBusy, setPasskeyBusy] = useState(false);
  const [passkeyError, setPasskeyError] = useState('');
  const [passkeyMessage, setPasskeyMessage] = useState('');



  // Notifications & Preferences state
  const [notifications, setNotifications] = useState({
    inAppNotifications: true,
    emailNotifications: true,
    whatsappNotifications: false,
    whatsappOptIn: false,
    desktopNotifications: true,
    criticalNotifications: true,
    importantNotifications: true,
    routineNotifications: true,
    applicationStatusUpdates: true,
    documentValidationUpdates: true,
    regulatoryNotifications: true,
    securityAlerts: true,
  });
  const [capabilities, setCapabilities] = useState<NotificationCapabilities | null>(null);
  const [desktopPermission, setDesktopPermission] = useState<string>(() => {
    if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported';
    return Notification.permission;
  });
  const [desktopBusy, setDesktopBusy] = useState(false);
  const [preferences, setPreferences] = useState({
    language: 'English (en-IN)',
    timezone: 'Asia/Kolkata',
    dateFormat: 'DD/MM/YYYY',
    appearance: 'light' as 'light' | 'dark' | 'system',
  });

  // Privacy & Cookies state
  const [consentRecord, setConsentRecord] = useState<CookieConsentRecord | null>(() => getStoredConsent());
  const [cookieAnalytics, setCookieAnalytics] = useState<boolean>(() => Boolean(getStoredConsent()?.categories.analytics));
  const [cookieFunctional, setCookieFunctional] = useState<boolean>(() => Boolean(getStoredConsent()?.categories.functional));
  const [cookieMarketing, setCookieMarketing] = useState<boolean>(() => Boolean(getStoredConsent()?.categories.marketing));

  // Support state
  const [supportSubject, setSupportSubject] = useState('');
  const [supportCategory, setSupportCategory] = useState('general');
  const [supportDesc, setSupportDesc] = useState('');
  const [supportBusy, setSupportBusy] = useState(false);

  // Delete Account modal state
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deletePassword, setDeletePassword] = useState('');
  const [deleteConfirmText, setDeleteConfirmText] = useState('');
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState('');

  const applySettingsPayload = (data: UserSettingsPayload) => {
    setSettingsVersion(data.settingsVersion || 1);
    setProfile({
      fullName: data.profile.fullName,
      organisation: data.profile.organisation,
      email: data.profile.email,
      emailVerified: data.profile.emailVerified,
      pendingEmail: data.profile.pendingEmail || null,
      applicantCountry: data.profile.applicantCountry,
      countryOfManufacture: data.profile.countryOfManufacture,
      factoryLocation: data.profile.factoryLocation,
      userType: data.profile.userType,
      role: data.profile.role,
      requiresApplicationReview: data.profile.requiresApplicationReview,
    });
    setNotifications({
      inAppNotifications: data.notifications.inAppNotifications ?? true,
      emailNotifications: data.notifications.emailNotifications ?? true,
      whatsappNotifications: data.notifications.whatsappNotifications ?? false,
      whatsappOptIn: data.notifications.whatsappOptIn ?? false,
      desktopNotifications: data.notifications.desktopNotifications ?? true,
      criticalNotifications: data.notifications.criticalNotifications ?? true,
      importantNotifications: data.notifications.importantNotifications ?? true,
      routineNotifications: data.notifications.routineNotifications ?? true,
      applicationStatusUpdates: data.notifications.applicationStatusUpdates ?? true,
      documentValidationUpdates: data.notifications.documentValidationUpdates ?? true,
      regulatoryNotifications: data.notifications.regulatoryNotifications ?? true,
      securityAlerts: true,
    });
    if (data.notificationCapabilities) {
      setCapabilities(data.notificationCapabilities);
    }
    setPreferences(data.preferences);
    setSecInfo(data.security);
    localStorage.setItem('isense_ui_preferences', JSON.stringify(data.preferences));
    document.documentElement.dataset.theme = data.preferences.appearance;
  };

  useEffect(() => {
    let active = true;
    const loadAll = async () => {
      setLoading(true);
      try {
        const [settingsRes, waRes] = await Promise.all([
          apiClient.get<UserSettingsPayload>('/api/settings'),
          apiClient.get<WhatsAppLinkState>('/api/whatsapp/link').catch(() => null),
        ]);
        if (!active) return;
        applySettingsPayload(settingsRes.data);
        if (waRes?.data) {
          setWaLink(waRes.data);
          setOtpSent(waRes.data.status === 'pending_verification');
        }
      } catch (err) {
        if (active) setErrorMsg(handleApiError(err));
      } finally {
        if (active) {
          setLoading(false);
          setWaLoading(false);
        }
      }
    };
    void loadAll();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (activeSection !== 'security') return;
    let active = true;
    authApi.getTotpStatus()
      .then((status) => {
        if (!active) return;
        setTotpEnabled(status.enabled);
        setRecoveryCodesRemaining(status.recoveryCodesRemaining);
      })
      .catch((err) => { if (active) setMfaError(err instanceof Error ? err.message : 'Unable to load MFA status.'); });
    authApi.getSecurityActivity()
      .then((result) => { if (active) setSecurityEvents(result.events || []); })
      .catch(() => { if (active) setSecurityEvents([]); });
    authApi.listPasskeys()
      .then((items) => { if (active) setPasskeys(items); })
      .catch((err) => { if (active) setPasskeyError(err instanceof Error ? err.message : 'Unable to load passkeys.'); });
    return () => { active = false; };
  }, [activeSection]);

  const handleStartTotpSetup = async () => {
    setMfaError('');
    setMfaMessage('');
    setMfaSetupBusy(true);
    try {
      const result = await authApi.setupTotp(mfaPassword);
      setMfaSecret(result.secret);
      setMfaMessage('Add this secret to Google Authenticator, Microsoft Authenticator or another TOTP app, then enter the current six-digit code below.');
      setMfaPassword('');
    } catch (err) {
      setMfaError(err instanceof Error ? err.message : 'Unable to start setup.');
    } finally {
      setMfaSetupBusy(false);
    }
  };

  const handleEnableTotp = async () => {
    setMfaBusy(true);
    setMfaError('');
    try {
      const result = await authApi.enableTotp(mfaCode);
      setTotpEnabled(true);
      setRecoveryCodesRemaining(result.recoveryCodes.length);
      setNewRecoveryCodes(result.recoveryCodes);
      setMfaCode('');
      setMfaSecret('');
      setMfaMessage('Two-step verification is enabled. Save these recovery codes now; they will not be shown again.');
    } catch (err) {
      setMfaError(err instanceof Error ? err.message : 'Unable to enable two-step verification.');
    } finally {
      setMfaBusy(false);
    }
  };

  const handleDisableTotp = async () => {
    setMfaBusy(true);
    setMfaError('');
    try {
      await authApi.disableTotp(mfaPassword, mfaCode);
      setTotpEnabled(false);
      setRecoveryCodesRemaining(0);
      setNewRecoveryCodes([]);
      setMfaPassword('');
      setMfaCode('');
      setMfaMessage('Two-step verification has been disabled.');
    } catch (err) {
      setMfaError(err instanceof Error ? err.message : 'Unable to disable two-step verification.');
    } finally {
      setMfaBusy(false);
    }
  };

  const handleRegenerateRecoveryCodes = async () => {
    setMfaBusy(true);
    setMfaError('');
    try {
      const result = await authApi.regenerateRecoveryCodes(mfaCode);
      setNewRecoveryCodes(result.recoveryCodes);
      setRecoveryCodesRemaining(result.recoveryCodes.length);
      setMfaCode('');
      setMfaMessage('New recovery codes generated. Previous codes are no longer valid.');
    } catch (err) {
      setMfaError(err instanceof Error ? err.message : 'Unable to regenerate recovery codes.');
    } finally {
      setMfaBusy(false);
    }
  };

  useEffect(() => {
    if (activeSection !== 'security') return;
    let active = true;
    setDevicesLoading(true);
    setDevicesError('');
    apiClient.get<{ devices: Array<{
      id: string;
      deviceName: string;
      lastIp?: string | null;
      lastSeenAt?: string | null;
      lastLoginAt?: string | null;
      currentDevice: boolean;
    }> }>('/api/devices')
      .then((res) => {
        if (active) setTrustedDevices(res.data.devices || []);
      })
      .catch((err) => {
        if (active) setDevicesError(handleApiError(err));
      })
      .finally(() => {
        if (active) setDevicesLoading(false);
      });
    return () => { active = false; };
  }, [activeSection]);

  const handleRegisterPasskey = async () => {
    setPasskeyError('');
    setPasskeyBusy(true);
    try {
      const result = await authApi.registerPasskey(passkeyPassword);
      setPasskeyPassword('');
      setPasskeyMessage(result.message);
      setPasskeys(await authApi.listPasskeys());
    } catch (err) {
      setPasskeyError(err instanceof Error ? err.message : 'Unable to register passkey.');
    } finally {
      setPasskeyBusy(false);
    }
  };

  const handleRemovePasskey = async (id: string) => {
    setPasskeyError('');
    setPasskeyBusy(true);
    try {
      await authApi.deletePasskey(id, passkeyPassword);
      setPasskeyPassword('');
      setPasskeyMessage('Passkey removed.');
      setPasskeys((items) => items.filter((item) => item.id !== id));
    } catch (err) {
      setPasskeyError(err instanceof Error ? err.message : 'Unable to remove passkey.');
    } finally {
      setPasskeyBusy(false);
    }
  };

  const handleRevokeDevice = async (deviceId: string) => {
    setRevokingDeviceId(deviceId);
    setDevicesError('');
    try {
      await apiClient.delete(`/api/devices/${encodeURIComponent(deviceId)}`);
      setTrustedDevices((items) => items.filter((item) => item.id !== deviceId));
    } catch (err) {
      setDevicesError(handleApiError(err));
    } finally {
      setRevokingDeviceId(null);
    }
  };

  useEffect(() => {
    const syncConsent = () => {
      const current = getStoredConsent();
      setConsentRecord(current);
      setCookieAnalytics(Boolean(current?.categories.analytics));
      setCookieFunctional(Boolean(current?.categories.functional));
      setCookieMarketing(Boolean(current?.categories.marketing));
    };
    window.addEventListener('isense:consent-changed', syncConsent);
    return () => window.removeEventListener('isense:consent-changed', syncConsent);
  }, []);

  const clearFeedback = () => {
    setStatusMsg(null);
    setErrorMsg(null);
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    clearFeedback();
    setSaving(true);
    try {
      const res = await apiClient.patch<UserSettingsPayload>('/api/settings/profile', {
        fullName: profile.fullName,
        organisation: profile.organisation,
        email: profile.email,
        applicantCountry: profile.applicantCountry,
        countryOfManufacture: profile.countryOfManufacture,
        factoryLocation: profile.factoryLocation,
        expectedVersion: settingsVersion,
      });
      applySettingsPayload(res.data);
      updateProfile({
        fullName: res.data.profile.fullName,
        organisation: res.data.profile.organisation,
        email: res.data.profile.email,
      });
      setStatusMsg(
        res.data.emailVerificationSent
          ? 'Profile updated. A 6-digit verification code was sent to your new email address.'
          : 'Profile and company details saved.'
      );
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setSaving(false);
    }
  };

  const handleVerifyPendingEmail = async (e: React.FormEvent) => {
    e.preventDefault();
    clearFeedback();
    setEmailVerifyBusy(true);
    try {
      const res = await apiClient.post<UserSettingsPayload>('/api/settings/email/verify', {
        otp: emailOtpInput,
      });
      applySettingsPayload(res.data);
      updateProfile({ email: res.data.profile.email });
      setEmailOtpInput('');
      setStatusMsg('Email address verified and updated.');
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setEmailVerifyBusy(false);
    }
  };

  const handleRequestWaOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setWaError('');
    setWaSuccess('');
    setWaBusy(true);
    try {
      const res = await apiClient.post<{ linkState: WhatsAppLinkState; message: string }>(
        '/api/whatsapp/link/request-otp',
        { phoneNumber: phoneInput }
      );
      setWaLink(res.data.linkState);
      setOtpSent(true);
      setWaSuccess(res.data.message || 'Verification code sent to your WhatsApp number.');
    } catch (err) {
      setWaError(handleApiError(err));
    } finally {
      setWaBusy(false);
    }
  };

  const handleVerifyWaOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setWaError('');
    setWaSuccess('');
    setWaBusy(true);
    try {
      const res = await apiClient.post<{ linkState: WhatsAppLinkState; message: string }>(
        '/api/whatsapp/link/verify-otp',
        { phoneNumber: phoneInput, otp: otpInput }
      );
      setWaLink(res.data.linkState);
      setOtpSent(false);
      setOtpInput('');
      setSecInfo((prev) => ({ ...prev, whatsappVerified: true }));
      setWaSuccess(res.data.message || 'WhatsApp number verified and linked.');
    } catch (err) {
      setWaError(handleApiError(err));
    } finally {
      setWaBusy(false);
    }
  };

  const handleDisconnectWhatsApp = async () => {
    setWaError('');
    setWaSuccess('');
    setWaBusy(true);
    try {
      const res = await apiClient.delete<WhatsAppLinkState>('/api/whatsapp/link');
      setWaLink(res.data);
      setOtpSent(false);
      setOtpInput('');
      setSecInfo((prev) => ({ ...prev, whatsappVerified: false }));
      setWaSuccess('WhatsApp number disconnected.');
    } catch (err) {
      setWaError(handleApiError(err));
    } finally {
      setWaBusy(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    clearFeedback();
    if (newPassword.length < 8) {
      setErrorMsg('New password must be at least 8 characters.');
      return;
    }
    if (newPassword !== confirmNewPassword) {
      setErrorMsg('New password and confirmation do not match.');
      return;
    }
    setPwdBusy(true);
    try {
      const res = await apiClient.post<{ message: string; lastPasswordChangedAt: string }>(
        '/api/settings/change-password',
        {
          currentPassword,
          newPassword,
          revokeOtherSessions: revokeOthersOnPwChange,
        }
      );
      setCurrentPassword('');
      setNewPassword('');
      setConfirmNewPassword('');
      setSecInfo((prev) => ({
        ...prev,
        lastPasswordChangedAt: res.data.lastPasswordChangedAt,
        activeSessionsCount: revokeOthersOnPwChange ? 1 : prev.activeSessionsCount,
      }));
      setStatusMsg(res.data.message);
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setPwdBusy(false);
    }
  };

  const handleSendPasswordReset = async () => {
    clearFeedback();
    setResetEmailBusy(true);
    try {
      await apiClient.post('/api/auth/forgot-password', { email: profile.email });
      setStatusMsg('If your account email is eligible, password reset instructions have been sent.');
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setResetEmailBusy(false);
    }
  };

  const handleLogoutOtherSessions = async () => {
    clearFeedback();
    try {
      const res = await apiClient.post<{ message: string }>('/api/settings/logout-other-sessions');
      setSecInfo((prev) => ({ ...prev, activeSessionsCount: 1 }));
      setStatusMsg(res.data.message);
    } catch (err) {
      setErrorMsg(handleApiError(err));
    }
  };

  const urlBase64ToUint8Array = (base64String: string) => {
    const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
    const rawData = window.atob(base64);
    const outputArray = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; ++i) {
      outputArray[i] = rawData.charCodeAt(i);
    }
    return outputArray;
  };

  const handleEnableDesktopNotifications = async () => {
    if (typeof window === 'undefined' || !('Notification' in window)) {
      setDesktopPermission('unsupported');
      return;
    }
    setDesktopBusy(true);
    setErrorMsg('');
    try {
      const perm = await Notification.requestPermission();
      setDesktopPermission(perm);
      if (perm === 'granted') {
        setNotifications((prev) => ({ ...prev, desktopNotifications: true }));
        if (
          capabilities?.webPushConfigured &&
          capabilities?.vapidPublicKey &&
          'serviceWorker' in navigator &&
          'PushManager' in window
        ) {
          try {
            const reg = await navigator.serviceWorker.register('/sw.js');
            let sub = await reg.pushManager.getSubscription();
            if (!sub) {
              sub = await reg.pushManager.subscribe({
                userVisibleOnly: true,
                applicationServerKey: urlBase64ToUint8Array(capabilities.vapidPublicKey),
              });
            }
            const jsonSub = sub.toJSON();
            if (jsonSub.endpoint && jsonSub.keys?.p256dh && jsonSub.keys?.auth) {
              await notificationApi.registerPushSubscription({
                endpoint: jsonSub.endpoint,
                keys: { p256dh: jsonSub.keys.p256dh, auth: jsonSub.keys.auth },
                userAgent: navigator.userAgent,
              });
            }
          } catch {
            // Foreground desktop notifications still work even if background push subscription fails
          }
        }
        setSuccessMsg('Desktop notifications enabled for this browser.');
      }
    } catch {
      setErrorMsg('Failed to request browser notification permission.');
    } finally {
      setDesktopBusy(false);
    }
  };

  const handleSaveNotificationsOrPrefs = async () => {
    clearFeedback();
    setSaving(true);
    try {
      const res = await apiClient.patch<UserSettingsPayload>('/api/settings/preferences', {
        notifications,
        preferences,
        expectedVersion: settingsVersion,
      });
      applySettingsPayload(res.data);
      setStatusMsg('Preferences saved.');
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setSaving(false);
    }
  };

  const syncConsentAudit = async (rec: CookieConsentRecord) => {
    try {
      await apiClient.post('/api/privacy/consent', {
        consentVersion: rec.consentVersion,
        policyVersion: rec.policyVersion,
        decision: rec.decision,
        categories: rec.categories,
        source: 'settings',
      });
    } catch {
      // non-blocking audit sync
    }
  };

  const handleAcceptAllCookies = async () => {
    clearFeedback();
    const rec = saveConsent(
      'accepted_all',
      { analytics: true, functional: true, marketing: true },
      'settings'
    );
    setConsentRecord(rec);
    setCookieAnalytics(true);
    setCookieFunctional(true);
    setCookieMarketing(true);
    setStatusMsg('All cookie categories accepted.');
    await syncConsentAudit(rec);
  };

  const handleSaveCookiePrefs = async () => {
    clearFeedback();
    const rec = saveConsent(
      'customised',
      { analytics: cookieAnalytics, functional: cookieFunctional, marketing: cookieMarketing },
      'settings'
    );
    setConsentRecord(rec);
    setStatusMsg('Cookie preferences saved.');
    await syncConsentAudit(rec);
  };

  const handleRejectOptionalCookies = async () => {
    clearFeedback();
    const rec = withdrawOptionalConsent('settings');
    setConsentRecord(rec);
    setCookieAnalytics(false);
    setCookieFunctional(false);
    setCookieMarketing(false);
    setStatusMsg('Optional cookies rejected. Strictly necessary security cookies remain active.');
    await syncConsentAudit(rec);
  };

  const handleSubmitSupport = async (e: React.FormEvent) => {
    e.preventDefault();
    clearFeedback();
    setSupportBusy(true);
    try {
      const res = await apiClient.post<{ ticketId: string; message: string }>('/api/support/ticket', {
        subject: supportSubject,
        category: supportCategory,
        description: supportDesc,
      });
      setSupportSubject('');
      setSupportDesc('');
      setStatusMsg(res.data.message);
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setSupportBusy(false);
    }
  };

  const handleConfirmDeleteAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!deletePassword || deleteConfirmText !== 'DELETE') return;
    setDeleteError('');
    setDeleteBusy(true);
    try {
      await deleteAccount(deletePassword, deleteConfirmText);
      setShowDeleteModal(false);
      navigate('/login?deleted=1', { replace: true });
    } catch (err: any) {
      setDeleteError(err?.message || handleApiError(err));
    } finally {
      setDeleteBusy(false);
    }
  };

  const navItems: Array<{ key: SettingsSection; label: string; icon: React.ComponentType<{ className?: string }> }> = [
    { key: 'profile', label: 'Profile & Company', icon: UserIcon },
    { key: 'security', label: 'Security', icon: Lock },
    { key: 'notifications', label: 'Notifications', icon: Bell },
    { key: 'privacy', label: 'Privacy & Cookies', icon: Shield },
    { key: 'preferences', label: 'Preferences', icon: SlidersHorizontal },
    { key: 'support', label: 'Help & Support', icon: HelpCircle },
    { key: 'delete', label: 'Delete Account', icon: Trash2 },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Account Settings"
        description="Manage your profile, company details, security controls, notifications, privacy, and preferences."
      />

      <div className="grid grid-cols-1 md:grid-cols-4 gap-6 items-start">
        <nav aria-label="Settings sections" className="bg-white rounded-xl border border-slate-200 p-2 space-y-1">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = activeSection === item.key;
            const isDanger = item.key === 'delete';
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => {
                  clearFeedback();
                  setActiveSection(item.key);
                }}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-xs font-semibold text-left transition-colors ${
                  isActive
                    ? isDanger
                      ? 'bg-rose-50 text-rose-700 border border-rose-200'
                      : 'bg-blue-50 text-blue-700 border border-blue-200'
                    : isDanger
                    ? 'text-rose-700 hover:bg-rose-50/70'
                    : 'text-slate-600 hover:text-slate-900 hover:bg-slate-100/70'
                }`}
              >
                <Icon className="w-4 h-4 shrink-0" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="md:col-span-3 bg-white rounded-xl border border-slate-200 p-6 space-y-6">
          {statusMsg && (
            <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800 flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
              <span>{statusMsg}</span>
            </div>
          )}

          {errorMsg && (
            <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {loading ? (
            <div className="flex items-center gap-2 text-xs text-slate-500 py-8">
              <LoaderCircle className="w-4 h-4 animate-spin" />
              <span>Loading your account settings...</span>
            </div>
          ) : (
            <>
              {activeSection === 'profile' && (
                <div className="space-y-6">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Profile &amp; Company</h2>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Update your contact and manufacturing entity details. Changes to email or WhatsApp require re-verification.
                    </p>
                  </div>

                  {profile.requiresApplicationReview && (
                    <div className="p-3 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900">
                      Company or factory details were updated. Existing BIS applications are not modified automatically; review your active applications before submission.
                    </div>
                  )}

                  <form onSubmit={handleSaveProfile} className="space-y-4 text-xs">
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Full Name</label>
                        <input
                          type="text"
                          required
                          value={profile.fullName}
                          onChange={(e) => setProfile({ ...profile, fullName: e.target.value })}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        />
                      </div>

                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Company / Manufacturer Name</label>
                        <input
                          type="text"
                          required
                          value={profile.organisation}
                          onChange={(e) => setProfile({ ...profile, organisation: e.target.value })}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        />
                      </div>

                      <div>
                        <label className="block font-medium text-slate-700 mb-1">
                          Email Address{' '}
                          <span className={`ml-1 text-[11px] font-semibold ${profile.emailVerified ? 'text-emerald-700' : 'text-amber-700'}`}>
                            ({profile.emailVerified ? 'Verified' : 'Pending Verification'})
                          </span>
                        </label>
                        <input
                          type="email"
                          required
                          value={profile.email}
                          onChange={(e) => setProfile({ ...profile, email: e.target.value })}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        />
                      </div>

                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Account Role</label>
                        <input
                          type="text"
                          readOnly
                          disabled
                          value={formatRoleLabel(profile)}
                          className="w-full bg-slate-50 border border-slate-200 rounded-lg px-3 py-2 text-slate-500 cursor-not-allowed"
                        />
                      </div>

                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Applicant Country</label>
                        <input
                          type="text"
                          value={profile.applicantCountry}
                          onChange={(e) => setProfile({ ...profile, applicantCountry: e.target.value })}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        />
                      </div>

                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Country of Manufacture</label>
                        <input
                          type="text"
                          value={profile.countryOfManufacture}
                          onChange={(e) => setProfile({ ...profile, countryOfManufacture: e.target.value })}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        />
                      </div>
                    </div>

                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Factory Location / Address</label>
                      <input
                        type="text"
                        value={profile.factoryLocation}
                        onChange={(e) => setProfile({ ...profile, factoryLocation: e.target.value })}
                        placeholder="City, State / Industrial Area, Country"
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                      />
                    </div>

                    <div className="flex justify-end">
                      <Button type="submit" variant="primary" size="sm" isLoading={saving}>
                        Save Profile &amp; Company
                      </Button>
                    </div>
                  </form>

                  {profile.pendingEmail && (
                    <form onSubmit={handleVerifyPendingEmail} className="p-4 bg-amber-50 border border-amber-200 rounded-xl space-y-2 text-xs">
                      <p className="font-semibold text-amber-900">
                        Verify new email address: {profile.pendingEmail}
                      </p>
                      <div className="flex flex-col sm:flex-row gap-2">
                        <input
                          type="text"
                          inputMode="numeric"
                          pattern="[0-9]{6}"
                          maxLength={6}
                          required
                          value={emailOtpInput}
                          onChange={(e) => setEmailOtpInput(e.target.value)}
                          placeholder="6-digit Email OTP"
                          className="sm:w-44 bg-white border border-amber-300 rounded-lg px-3 py-2 font-mono tracking-widest"
                        />
                        <Button type="submit" variant="primary" size="sm" isLoading={emailVerifyBusy}>
                          Verify Email
                        </Button>
                      </div>
                    </form>
                  )}

                  {/* WhatsApp Mobile Number & Linking */}
                  <div className="pt-5 border-t border-slate-200 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-sm font-semibold text-slate-900">WhatsApp Mobile Number</h3>
                        <p className="text-xs text-slate-500">
                          One verified WhatsApp number can be linked per ISense account.
                        </p>
                      </div>
                      {waLoading ? (
                        <span className="text-[11px] text-slate-500 inline-flex items-center gap-1">
                          <LoaderCircle className="w-3.5 h-3.5 animate-spin" /> Checking...
                        </span>
                      ) : waLink.status === 'connected' && waLink.verified ? (
                        <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 border border-emerald-200 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700">
                          <CheckCircle2 className="w-3.5 h-3.5" /> Verified ({waLink.maskedPhone})
                        </span>
                      ) : waLink.status === 'pending_verification' ? (
                        <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 border border-amber-200 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800">
                          <Clock className="w-3.5 h-3.5" /> Pending OTP
                        </span>
                      ) : (
                        <span className="inline-flex items-center rounded-full bg-slate-100 border border-slate-200 px-2.5 py-0.5 text-[11px] font-semibold text-slate-600">
                          Not connected
                        </span>
                      )}
                    </div>

                    {waError && (
                      <div role="alert" className="p-2.5 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">
                        {waError}
                      </div>
                    )}
                    {waSuccess && (
                      <div className="p-2.5 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">
                        {waSuccess}
                      </div>
                    )}

                    {waLink.status === 'connected' && waLink.verified ? (
                      <div className="flex flex-wrap items-center justify-between gap-2 p-3 bg-slate-50 rounded-lg border border-slate-200 text-xs">
                        <span className="text-slate-600">
                          Linked number: <strong className="font-mono text-slate-900">{waLink.maskedPhone}</strong>
                        </span>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={handleDisconnectWhatsApp}
                          isLoading={waBusy}
                          icon={<Unlink className="w-3.5 h-3.5" />}
                        >
                          Disconnect &amp; Change
                        </Button>
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        <form onSubmit={handleRequestWaOtp} className="flex flex-col sm:flex-row gap-2">
                          <div className="flex-1">
                            <CountryPhoneInput
                              compact
                              required
                              value={phoneInput}
                              onChange={setPhoneInput}
                              placeholder="9876543210"
                            />
                          </div>
                          <Button type="submit" variant="primary" size="sm" isLoading={waBusy}>
                            {otpSent ? 'Resend Code' : 'Send WhatsApp OTP'}
                          </Button>
                        </form>
                        {otpSent && (
                          <form onSubmit={handleVerifyWaOtp} className="flex flex-col sm:flex-row gap-2">
                            <input
                              type="text"
                              inputMode="numeric"
                              pattern="[0-9]{6}"
                              maxLength={6}
                              required
                              value={otpInput}
                              onChange={(e) => setOtpInput(e.target.value)}
                              placeholder="6-digit WhatsApp OTP"
                              className="sm:w-44 bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs font-mono tracking-widest"
                            />
                            <Button type="submit" variant="primary" size="sm" isLoading={waBusy}>
                              Verify &amp; Link
                            </Button>
                          </form>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {activeSection === 'security' && (
                <div className="space-y-6 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Security</h2>
                    <p className="text-slate-500 mt-0.5">
                      Manage your password, verification status, and active sessions.
                    </p>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                      <span className="text-slate-500 block">Email Verification</span>
                      <span className={`font-semibold ${secInfo.emailVerified ? 'text-emerald-700' : 'text-amber-700'}`}>
                        {secInfo.emailVerified ? 'Verified' : 'Pending Verification'}
                      </span>
                    </div>
                    <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                      <span className="text-slate-500 block">WhatsApp Verification</span>
                      <span className={`font-semibold ${secInfo.whatsappVerified ? 'text-emerald-700' : 'text-slate-700'}`}>
                        {secInfo.whatsappVerified ? 'Verified' : 'Not Connected'}
                      </span>
                    </div>
                    <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                      <span className="text-slate-500 block">Active Sessions</span>
                      <span className="font-semibold text-slate-900">
                        {secInfo.activeSessionsCount} active session(s)
                      </span>
                    </div>
                  </div>

                  <section className="space-y-3 pt-4 border-t border-slate-200">
                    <div>
                      <h3 className="text-sm font-semibold text-slate-900">Two-step verification</h3>
                      <p className="text-slate-500 mt-0.5">
                        Use an authenticator app to verify sign-ins from new devices. Recovery codes help when your phone is unavailable.
                      </p>
                    </div>
                    <div className="rounded-lg border border-slate-200 p-3 space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-sm font-semibold text-slate-800">Authenticator app</span>
                        <span className={totpEnabled ? 'text-xs font-semibold text-emerald-700' : 'text-xs text-slate-500'}>
                          {totpEnabled ? 'Enabled' : 'Not enabled'}
                        </span>
                      </div>
                      {mfaError && <p role="alert" className="text-xs text-rose-700">{mfaError}</p>}
                      {mfaMessage && <p className="text-xs text-blue-800">{mfaMessage}</p>}
                      {!totpEnabled && !mfaSecret && (
                        <div className="space-y-2">
                          <label className="block text-xs font-medium text-slate-700">Confirm your current password</label>
                          <PasswordInput value={mfaPassword} onChange={setMfaPassword} placeholder="Current password" ariaLabel="Current password for authenticator setup" />
                          <Button type="button" size="sm" isLoading={mfaSetupBusy} disabled={!mfaPassword} onClick={handleStartTotpSetup}>
                            Set up authenticator
                          </Button>
                        </div>
                      )}
                      {!totpEnabled && mfaSecret && (
                        <div className="space-y-3">
                          <div>
                            <label className="block text-xs font-semibold text-slate-700 mb-1">Manual setup key</label>
                            <code className="block break-all rounded bg-slate-100 p-3 text-sm select-all">{mfaSecret}</code>
                            <p className="mt-1 text-[11px] text-slate-500">In your authenticator app, choose Add account → Enter setup key. Account: {profile.email}. Type: Time based (TOTP).</p>
                          </div>
                          <label className="block text-xs font-medium text-slate-700">Enter the 6-digit authenticator code</label>
                          <input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6} className="w-full max-w-xs rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="000000" />
                          <Button type="button" size="sm" isLoading={mfaBusy} disabled={mfaCode.length !== 6} onClick={handleEnableTotp}>Verify and enable</Button>
                        </div>
                      )}
                      {totpEnabled && (
                        <div className="space-y-2">
                          <p className="text-xs text-slate-600">{recoveryCodesRemaining} recovery code(s) remaining.</p>
                          <label className="block text-xs font-medium text-slate-700">Authenticator code</label>
                          <input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} inputMode="numeric" maxLength={32} className="w-full max-w-xs rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="Authenticator or recovery code" />
                          <label className="block text-xs font-medium text-slate-700">Current password to disable MFA</label>
                          <PasswordInput value={mfaPassword} onChange={setMfaPassword} placeholder="Current password" ariaLabel="Current password to disable two-step verification" />
                          <div className="flex flex-wrap gap-2">
                            <Button type="button" size="sm" variant="outline" isLoading={mfaBusy} disabled={mfaCode.length !== 6 && mfaCode.length !== 10} onClick={handleRegenerateRecoveryCodes}>Generate new recovery codes</Button>
                            <Button type="button" size="sm" variant="outline" isLoading={mfaBusy} disabled={!mfaPassword || (mfaCode.length !== 6 && mfaCode.length !== 10)} onClick={handleDisableTotp}>Disable two-step verification</Button>
                          </div>
                        </div>
                      )}
                      {newRecoveryCodes.length > 0 && (
                        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3">
                          <p className="text-xs font-semibold text-amber-900 mb-2">Save these one-time recovery codes securely</p>
                          <div className="grid grid-cols-2 gap-2 font-mono text-xs text-slate-800">
                            {newRecoveryCodes.map((code) => <span key={code}>{code}</span>)}
                          </div>
                          <button type="button" className="mt-3 text-xs font-semibold text-blue-700 hover:underline" onClick={() => navigator.clipboard?.writeText(newRecoveryCodes.join('\n'))}>Copy recovery codes</button>
                        </div>
                      )}
                    </div>
                  </section>

                  <section className="space-y-2 pt-4 border-t border-slate-200">
                    <h3 className="text-sm font-semibold text-slate-900">Recent security activity</h3>
                    {securityEvents.length === 0 ? (
                      <p className="text-xs text-slate-500">No recent security events are available.</p>
                    ) : securityEvents.slice(0, 10).map((event, index) => (
                      <div key={String(event.id || index)} className="flex items-start justify-between gap-3 border-b border-slate-100 py-2 text-xs">
                        <div>
                          <p className="font-medium text-slate-800">{String(event.action || 'Account activity').replaceAll('_', ' ')}</p>
                          <p className="text-slate-500">{String(event.timestamp || '')}</p>
                        </div>
                        <span className="text-slate-500">{String(event.result || '')}</span>
                      </div>
                    ))}
                  </section>

                  <section className="space-y-3 pt-4 border-t border-slate-200">
                    <div>
                      <h3 className="text-sm font-semibold text-slate-900">Passkeys</h3>
                      <p className="text-slate-500 mt-0.5">Register a device passkey for phishing-resistant sign-in using your device's screen lock, fingerprint or security key.</p>
                    </div>
                    {passkeyError && <p role="alert" className="text-xs text-rose-700">{passkeyError}</p>}
                    {passkeyMessage && <p className="text-xs text-emerald-700">{passkeyMessage}</p>}
                    <label className="block text-xs font-medium text-slate-700">Confirm your password to manage passkeys</label>
                    <PasswordInput value={passkeyPassword} onChange={setPasskeyPassword} placeholder="Current password" ariaLabel="Current password for passkey management" />
                    <Button type="button" size="sm" isLoading={passkeyBusy} disabled={!passkeyPassword} onClick={handleRegisterPasskey}>Register this device as a passkey</Button>
                    {passkeys.length === 0 ? (
                      <p className="text-xs text-slate-500">No passkeys registered.</p>
                    ) : passkeys.map((passkey) => (
                      <div key={passkey.id} className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 p-3">
                        <div>
                          <p className="text-sm font-semibold text-slate-800">{passkey.deviceName}</p>
                          <p className="text-[11px] text-slate-500">Added {new Date(passkey.createdAt).toLocaleString()}</p>
                          {passkey.lastUsedAt && <p className="text-[11px] text-slate-500">Last used {new Date(passkey.lastUsedAt).toLocaleString()}</p>}
                        </div>
                        <Button type="button" size="sm" variant="outline" isLoading={passkeyBusy} disabled={!passkeyPassword} onClick={() => handleRemovePasskey(passkey.id)}>Remove</Button>
                      </div>
                    ))}
                  </section>

                  <section className="space-y-3 pt-4 border-t border-slate-200">
                    <div className="flex items-center justify-between gap-3">
                      <div>
                        <h3 className="text-sm font-semibold text-slate-900">Your recognised devices</h3>
                        <p className="text-slate-500 mt-0.5">
                          Browsers that have successfully signed in to your ISense account.
                        </p>
                      </div>
                      <span className="text-[11px] text-slate-500">{trustedDevices.length} device(s)</span>
                    </div>
                    {devicesLoading && <p className="text-slate-500">Loading devices…</p>}
                    {devicesError && <p role="alert" className="text-amber-700">{devicesError}</p>}
                    {!devicesLoading && !devicesError && trustedDevices.length === 0 && (
                      <p className="rounded-lg border border-slate-200 p-3 text-slate-500">
                        No recognised devices are recorded yet. Sign in again after the Stage 2.18 database migration is applied.
                      </p>
                    )}
                    <div className="space-y-2">
                      {trustedDevices.map((device) => (
                        <div key={device.id} className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-slate-200 p-3">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2 flex-wrap">
                              <p className="font-semibold text-slate-800">{device.deviceName}</p>
                              {device.currentDevice && (
                                <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-semibold">
                                  This device
                                </span>
                              )}
                            </div>
                            <p className="text-slate-500 mt-1">
                              Last sign-in: {device.lastSeenAt ? new Date(device.lastSeenAt).toLocaleString() : 'Not available'}
                              {device.lastIp ? ` · IP ${device.lastIp}` : ''}
                            </p>
                          </div>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            isLoading={revokingDeviceId === device.id}
                            onClick={() => handleRevokeDevice(device.id)}
                          >
                            Remove device
                          </Button>
                        </div>
                      ))}
                    </div>
                    <p className="text-[11px] text-slate-500">
                      Device recognition is an additional risk signal, not a replacement for your password or two-step verification. Forgetting a device removes its remembered-device record; it does not yet sign out sessions already active on that device.
                    </p>
                  </section>

                  <form onSubmit={handleChangePassword} className="space-y-3 pt-4 border-t border-slate-200 max-w-md">
                    <h3 className="text-sm font-semibold text-slate-900">Change Password</h3>
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Current Password</label>
                      <PasswordInput
                        required
                        value={currentPassword}
                        onChange={(e) => setCurrentPassword(e.target.value)}
                        placeholder="Enter current password"
                      />
                    </div>
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">New Password (min 8 characters)</label>
                      <PasswordInput
                        required
                        minLength={8}
                        value={newPassword}
                        onChange={(e) => setNewPassword(e.target.value)}
                        placeholder="Enter new password"
                      />
                    </div>
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Confirm New Password</label>
                      <PasswordInput
                        required
                        minLength={8}
                        value={confirmNewPassword}
                        onChange={(e) => setConfirmNewPassword(e.target.value)}
                        placeholder="Confirm new password"
                      />
                    </div>
                    <label className="flex items-center gap-2 text-slate-600">
                      <input
                        type="checkbox"
                        checked={revokeOthersOnPwChange}
                        onChange={(e) => setRevokeOthersOnPwChange(e.target.checked)}
                        className="rounded text-blue-600"
                      />
                      <span>Sign out all other active sessions</span>
                    </label>
                    <Button type="submit" variant="primary" size="sm" isLoading={pwdBusy}>
                      Update Password
                    </Button>
                  </form>

                  <div className="pt-4 border-t border-slate-200 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <p className="font-semibold text-slate-900">Password Reset &amp; Session Controls</p>
                      <p className="text-slate-500">
                        {secInfo.lastPasswordChangedAt
                          ? `Last password change: ${new Date(secInfo.lastPasswordChangedAt).toLocaleString()}`
                          : 'Send a reset link to your registered email or sign out other sessions.'}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <Button variant="outline" size="sm" onClick={handleSendPasswordReset} isLoading={resetEmailBusy}>
                        Send Reset Email
                      </Button>
                      <Button variant="outline" size="sm" onClick={handleLogoutOtherSessions}>
                        Sign Out Other Sessions
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        icon={<LogOut className="w-3.5 h-3.5" />}
                        onClick={async () => {
                          await logout();
                          navigate('/login');
                        }}
                      >
                        Log Out
                      </Button>
                    </div>
                  </div>
                </div>
              )}

              {activeSection === 'notifications' && (
                <div className="space-y-5 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Notifications</h2>
                    <p className="text-slate-500 mt-0.5">
                      Configure how ISense delivers compliance, review, and account notifications. Essential security alerts remain active.
                    </p>
                  </div>

                  {/* Delivery Channels */}
                  <div className="space-y-2.5">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Delivery Channels</h3>

                    <label className="flex items-start justify-between gap-4 p-3 rounded-lg border border-slate-200 hover:bg-slate-50 cursor-pointer">
                      <div>
                        <p className="font-semibold text-slate-800">In-App Notifications</p>
                        <p className="text-slate-500">Real-time notification bell and activity feed inside ISense.</p>
                      </div>
                      <input
                        type="checkbox"
                        checked={Boolean(notifications.inAppNotifications)}
                        onChange={(e) => setNotifications({ ...notifications, inAppNotifications: e.target.checked })}
                        className="w-4 h-4 text-blue-600 rounded"
                      />
                    </label>

                    <label className="flex items-start justify-between gap-4 p-3 rounded-lg border border-slate-200 hover:bg-slate-50 cursor-pointer">
                      <div>
                        <div className="flex items-center gap-2">
                          <p className="font-semibold text-slate-800">Email Notifications</p>
                          <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${capabilities?.emailConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
                            {capabilities?.emailConfigured ? 'SMTP Ready' : 'SMTP Not Configured'}
                          </span>
                        </div>
                        <p className="text-slate-500">Receive important compliance updates and summaries via email.</p>
                      </div>
                      <input
                        type="checkbox"
                        checked={Boolean(notifications.emailNotifications)}
                        onChange={(e) => setNotifications({ ...notifications, emailNotifications: e.target.checked })}
                        className="w-4 h-4 text-blue-600 rounded"
                      />
                    </label>

                    <div className="p-3 rounded-lg border border-slate-200 space-y-2.5">
                      <label className="flex items-start justify-between gap-4 cursor-pointer">
                        <div>
                          <div className="flex items-center gap-2 flex-wrap">
                            <p className="font-semibold text-slate-800">WhatsApp Notifications</p>
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${secInfo.whatsappVerified ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
                              {secInfo.whatsappVerified ? 'Number Linked' : 'Link Required'}
                            </span>
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${capabilities?.whatsappTemplateConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
                              {capabilities?.whatsappTemplateConfigured ? 'Template Ready' : 'Template Not Configured'}
                            </span>
                          </div>
                          <p className="text-slate-500">Receive approved template updates on your verified WhatsApp number.</p>
                        </div>
                        <input
                          type="checkbox"
                          checked={Boolean(notifications.whatsappNotifications)}
                          onChange={(e) => setNotifications({ ...notifications, whatsappNotifications: e.target.checked })}
                          className="w-4 h-4 text-blue-600 rounded"
                        />
                      </label>
                      <label className="flex items-start gap-2.5 pt-2 border-t border-slate-100 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={Boolean(notifications.whatsappOptIn)}
                          onChange={(e) => setNotifications({ ...notifications, whatsappOptIn: e.target.checked })}
                          className="mt-0.5 w-4 h-4 text-blue-600 rounded"
                        />
                        <span className="text-slate-600">
                          I explicitly consent to receive BIS compliance and account status updates on my verified WhatsApp number.
                        </span>
                      </label>
                    </div>

                    <div className="p-3 rounded-lg border border-slate-200 space-y-2.5">
                      <label className="flex items-start justify-between gap-4 cursor-pointer">
                        <div>
                          <div className="flex items-center gap-2 flex-wrap">
                            <p className="font-semibold text-slate-800">Desktop Notifications</p>
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                              desktopPermission === 'granted'
                                ? 'bg-emerald-50 text-emerald-700'
                                : desktopPermission === 'denied'
                                  ? 'bg-red-50 text-red-700'
                                  : 'bg-slate-100 text-slate-700'
                            }`}>
                              Browser: {desktopPermission}
                            </span>
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${capabilities?.webPushConfigured ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
                              {capabilities?.webPushConfigured ? 'Background Push Ready' : 'Foreground Only (VAPID Not Configured)'}
                            </span>
                          </div>
                          <p className="text-slate-500">Show browser desktop alerts when ISense is open (and background push when VAPID is configured).</p>
                        </div>
                        <input
                          type="checkbox"
                          checked={Boolean(notifications.desktopNotifications)}
                          onChange={(e) => setNotifications({ ...notifications, desktopNotifications: e.target.checked })}
                          className="w-4 h-4 text-blue-600 rounded"
                        />
                      </label>
                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-slate-100">
                        <div className="text-slate-500">
                          {desktopPermission === 'denied' && (
                            <span className="text-red-600">Notifications are blocked in browser site settings. Allow notifications for this origin in your browser address bar.</span>
                          )}
                          {desktopPermission === 'unsupported' && (
                            <span>This browser does not support desktop notifications.</span>
                          )}
                          {typeof window !== 'undefined' && !window.isSecureContext && (
                            <span className="text-amber-700">Desktop notifications require HTTPS or localhost.</span>
                          )}
                          {desktopPermission === 'default' && (
                            <span>Grant browser permission to receive desktop alerts.</span>
                          )}
                          {desktopPermission === 'granted' && (
                            <span className="text-emerald-700">Browser permission granted.</span>
                          )}
                        </div>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={handleEnableDesktopNotifications}
                          isLoading={desktopBusy}
                          disabled={desktopPermission === 'unsupported'}
                        >
                          Enable Desktop Notifications
                        </Button>
                      </div>
                    </div>
                  </div>

                  {/* Priority Tiers */}
                  <div className="space-y-2.5">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Priority Levels</h3>
                    {[
                      { key: 'criticalNotifications', label: 'Critical Alerts', desc: 'Reviewer action required, document rejections, and compliance failures.' },
                      { key: 'importantNotifications', label: 'Important Updates', desc: 'Reviewer assignments, document verifications, and application readiness.' },
                      { key: 'routineNotifications', label: 'Routine Updates', desc: 'General upload confirmations and informational activity (In-App only).' },
                    ].map((item) => (
                      <label key={item.key} className="flex items-start justify-between gap-4 p-3 rounded-lg border border-slate-200 hover:bg-slate-50 cursor-pointer">
                        <div>
                          <p className="font-semibold text-slate-800">{item.label}</p>
                          <p className="text-slate-500">{item.desc}</p>
                        </div>
                        <input
                          type="checkbox"
                          checked={Boolean((notifications as any)[item.key])}
                          onChange={(e) => setNotifications({ ...notifications, [item.key]: e.target.checked })}
                          className="w-4 h-4 text-blue-600 rounded"
                        />
                      </label>
                    ))}
                  </div>

                  {/* Event Categories */}
                  <div className="space-y-2.5">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Event Categories</h3>
                    {[
                      { key: 'applicationStatusUpdates', label: 'Application Status Updates', desc: 'Notify when BIS application stages or readiness change.' },
                      { key: 'documentValidationUpdates', label: 'Document Validation Updates', desc: 'Notify when uploaded documents pass or require corrective action.' },
                      { key: 'regulatoryNotifications', label: 'Important Regulatory Notifications', desc: 'Notify when relevant BIS standard or QCO records update.' },
                    ].map((item) => (
                      <label key={item.key} className="flex items-start justify-between gap-4 p-3 rounded-lg border border-slate-200 hover:bg-slate-50 cursor-pointer">
                        <div>
                          <p className="font-semibold text-slate-800">{item.label}</p>
                          <p className="text-slate-500">{item.desc}</p>
                        </div>
                        <input
                          type="checkbox"
                          checked={Boolean((notifications as any)[item.key])}
                          onChange={(e) => setNotifications({ ...notifications, [item.key]: e.target.checked })}
                          className="w-4 h-4 text-blue-600 rounded"
                        />
                      </label>
                    ))}

                    <div className="flex items-center justify-between p-3 rounded-lg border border-slate-200 bg-slate-50">
                      <div>
                        <p className="font-semibold text-slate-800">Security Alerts (Always Enabled)</p>
                        <p className="text-slate-500">Password changes, suspicious logins, and account security notices cannot be disabled.</p>
                      </div>
                      <input type="checkbox" checked disabled className="w-4 h-4 text-slate-400 rounded" />
                    </div>
                  </div>

                  <div className="flex justify-end">
                    <Button variant="primary" size="sm" onClick={handleSaveNotificationsOrPrefs} isLoading={saving}>
                      Save Notification Preferences
                    </Button>
                  </div>
                </div>
              )}

              {activeSection === 'privacy' && (
                <div className="space-y-4 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Privacy &amp; Cookies</h2>
                    <p className="text-slate-500 mt-0.5">
                      Review our data handling policy and manage optional cookie preferences.
                    </p>
                  </div>

                  <div className="p-4 bg-slate-50 rounded-xl border border-slate-200 text-slate-600 leading-relaxed space-y-2">
                    <p>
                      ISense collects only the account, company, and compliance document information required to provide BIS certification assistance. Strictly necessary authentication and CSRF cookies cannot be disabled.
                    </p>
                    <p>
                      Clearing browser cookies signs you out locally and resets browser-side cookie preferences, but does <strong>not</strong> delete your server-side ISense account or application records. Use the Delete Account section to remove your account.
                    </p>
                  </div>

                  <div className="p-4 rounded-xl border border-slate-200 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold text-slate-900">Cookie Preferences (Policy v{POLICY_VERSION})</p>
                        <p className="text-slate-500">
                          Current status:{' '}
                          <span className="font-medium text-slate-800">
                            {consentRecord
                              ? `${consentRecord.decision.replace('_', ' ')} (${new Date(consentRecord.timestamp).toLocaleDateString()})`
                              : 'Not recorded'}
                          </span>
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button variant="outline" size="sm" onClick={handleRejectOptionalCookies}>
                          Reject Optional
                        </Button>
                        <Button variant="outline" size="sm" onClick={handleAcceptAllCookies}>
                          Accept All
                        </Button>
                      </div>
                    </div>

                    <div className="space-y-2 pt-2 border-t border-slate-100">
                      <div className="flex items-center justify-between p-2.5 rounded-lg bg-slate-50 border border-slate-200">
                        <div>
                          <p className="font-semibold text-slate-800">Strictly Necessary Cookies</p>
                          <p className="text-slate-500">Required for authentication, session security, and CSRF protection.</p>
                        </div>
                        <input type="checkbox" checked disabled className="w-4 h-4 rounded" />
                      </div>
                      <label className="flex items-center justify-between p-2.5 rounded-lg border border-slate-200">
                        <div>
                          <p className="font-semibold text-slate-800">Functional Preferences</p>
                          <p className="text-slate-500">Remembers non-essential UI convenience options.</p>
                        </div>
                        <input type="checkbox" checked={cookieFunctional} onChange={(e) => setCookieFunctional(e.target.checked)} className="w-4 h-4 text-blue-600 rounded" />
                      </label>
                      <label className="flex items-center justify-between p-2.5 rounded-lg border border-slate-200">
                        <div>
                          <p className="font-semibold text-slate-800">Analytics</p>
                          <p className="text-slate-500">Optional diagnostics if analytics are enabled.</p>
                        </div>
                        <input type="checkbox" checked={cookieAnalytics} onChange={(e) => setCookieAnalytics(e.target.checked)} className="w-4 h-4 text-blue-600 rounded" />
                      </label>
                      <label className="flex items-center justify-between p-2.5 rounded-lg border border-slate-200">
                        <div>
                          <p className="font-semibold text-slate-800">Marketing</p>
                          <p className="text-slate-500">Optional product update communications.</p>
                        </div>
                        <input type="checkbox" checked={cookieMarketing} onChange={(e) => setCookieMarketing(e.target.checked)} className="w-4 h-4 text-blue-600 rounded" />
                      </label>
                    </div>

                    <div className="flex justify-end">
                      <Button variant="primary" size="sm" onClick={handleSaveCookiePrefs}>
                        Save Customised Preferences
                      </Button>
                    </div>
                  </div>
                </div>
              )}

              {activeSection === 'preferences' && (
                <div className="space-y-4 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Preferences</h2>
                    <p className="text-slate-500 mt-0.5">
                      Set your language, time zone, date format, and appearance preferences.
                    </p>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 max-w-xl">
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Language</label>
                      <select
                        value={preferences.language}
                        onChange={(e) => setPreferences({ ...preferences, language: e.target.value })}
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-800"
                      >
                        <option value="English (en-IN)">English (India)</option>
                        <option value="Hindi (hi-IN)">हिंदी (Hindi)</option>
                        <option value="Tamil (ta-IN)">தமிழ் (Tamil)</option>
                        <option value="Telugu (te-IN)">తెలుగు (Telugu)</option>
                      </select>
                    </div>

                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Time Zone</label>
                      <select
                        value={preferences.timezone}
                        onChange={(e) => setPreferences({ ...preferences, timezone: e.target.value })}
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-800"
                      >
                        <option value="Asia/Kolkata">Asia/Kolkata (IST, UTC+05:30)</option>
                        <option value="UTC">UTC</option>
                        <option value="Asia/Singapore">Asia/Singapore (SGT)</option>
                        <option value="Europe/Berlin">Europe/Berlin (CET)</option>
                        <option value="America/New_York">America/New_York (EST)</option>
                      </select>
                    </div>

                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Date Format</label>
                      <select
                        value={preferences.dateFormat}
                        onChange={(e) => setPreferences({ ...preferences, dateFormat: e.target.value })}
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-800"
                      >
                        <option value="DD/MM/YYYY">DD/MM/YYYY</option>
                        <option value="YYYY-MM-DD">YYYY-MM-DD</option>
                        <option value="MM/DD/YYYY">MM/DD/YYYY</option>
                      </select>
                    </div>

                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Appearance</label>
                      <select
                        value={preferences.appearance}
                        onChange={(e) => setPreferences({ ...preferences, appearance: e.target.value as any })}
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-800"
                      >
                        <option value="light">Light</option>
                        <option value="dark">Dark</option>
                        <option value="system">System</option>
                      </select>
                    </div>
                  </div>

                  <div className="flex justify-end">
                    <Button variant="primary" size="sm" onClick={handleSaveNotificationsOrPrefs} isLoading={saving}>
                      Save Preferences
                    </Button>
                  </div>
                </div>
              )}

              {activeSection === 'support' && (
                <div className="space-y-5 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-slate-900">Help &amp; Support</h2>
                    <p className="text-slate-500 mt-0.5">
                      Frequently asked questions, official BIS resources, and problem reporting.
                    </p>
                  </div>

                  <div className="space-y-2">
                    <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                      <p className="font-semibold text-slate-900">Does ISense submit official BIS applications on my behalf?</p>
                      <p className="text-slate-600 mt-1">
                        No. ISense helps prepare your technical dossier and requirement checklist. Official submissions and certification decisions are handled exclusively on{' '}
                        <a href="https://www.bis.gov.in" target="_blank" rel="noreferrer" className="text-blue-600 underline">
                          bis.gov.in
                        </a>.
                      </p>
                    </div>
                    <div className="p-3 bg-slate-50 rounded-lg border border-slate-200">
                      <p className="font-semibold text-slate-900">Why can I not verify my own uploaded documents?</p>
                      <p className="text-slate-600 mt-1">
                        To maintain compliance integrity, an independent BIS reviewer must verify uploaded documents.
                      </p>
                    </div>
                  </div>

                  <form onSubmit={handleSubmitSupport} className="space-y-3 pt-4 border-t border-slate-200">
                    <h3 className="text-sm font-semibold text-slate-900">Contact Support / Report a Problem</h3>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Category</label>
                        <select
                          value={supportCategory}
                          onChange={(e) => setSupportCategory(e.target.value)}
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-800"
                        >
                          <option value="general">General Question</option>
                          <option value="bug">Report a Problem</option>
                          <option value="verification">Verification / OTP Issue</option>
                          <option value="standards">BIS Standards &amp; Documents</option>
                        </select>
                      </div>
                      <div>
                        <label className="block font-medium text-slate-700 mb-1">Subject</label>
                        <input
                          type="text"
                          required
                          minLength={3}
                          value={supportSubject}
                          onChange={(e) => setSupportSubject(e.target.value)}
                          placeholder="Brief summary"
                          className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900"
                        />
                      </div>
                    </div>
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Description</label>
                      <textarea
                        rows={3}
                        required
                        minLength={10}
                        value={supportDesc}
                        onChange={(e) => setSupportDesc(e.target.value)}
                        placeholder="Describe your question or issue..."
                        className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-slate-900"
                      />
                    </div>
                    <Button type="submit" variant="primary" size="sm" isLoading={supportBusy}>
                      Submit Support Request
                    </Button>
                  </form>
                </div>
              )}

              {activeSection === 'delete' && (
                <div className="space-y-4 text-xs">
                  <div>
                    <h2 className="text-base font-semibold text-rose-800">Delete Account</h2>
                    <p className="text-slate-600 mt-1 leading-relaxed">
                      Deleting your account will remove your active profile, credentials, sessions, applications, and uploaded documents from active ISense storage, and disconnect your WhatsApp link. This action cannot be undone.
                    </p>
                  </div>

                  <div className="p-3 bg-rose-50/70 border border-rose-200 rounded-lg text-rose-900 space-y-1">
                    <p className="font-semibold">Data retention &amp; backup notice:</p>
                    <p>
                      A minimal revocation tombstone prevents deleted accounts from being reactivated via backup restoration. Encrypted operational backups are retained per backup policy until overwritten, and historical audit records are pseudonymised.
                    </p>
                  </div>

                  <div>
                    <Button
                      type="button"
                      variant="danger"
                      size="sm"
                      onClick={() => {
                        setDeletePassword('');
                        setDeleteConfirmText('');
                        setDeleteError('');
                        setShowDeleteModal(true);
                      }}
                      icon={<Trash2 className="w-3.5 h-3.5" />}
                    >
                      Delete Account
                    </Button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {showDeleteModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="delete-account-modal-title"
        >
          <div className="w-full max-w-md bg-white rounded-2xl border border-slate-200 shadow-xl p-6 space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 id="delete-account-modal-title" className="text-base font-semibold text-slate-900">
                  Confirm Account Deletion
                </h3>
                <p className="text-xs text-slate-500 mt-0.5">
                  This action permanently deletes your active account and disconnects linked services.
                </p>
              </div>
              <button
                type="button"
                onClick={() => !deleteBusy && setShowDeleteModal(false)}
                className="text-slate-400 hover:text-slate-600 p-1 rounded"
                aria-label="Close dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {deleteError && (
              <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800 flex items-start gap-2">
                <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{deleteError}</span>
              </div>
            )}

            <form onSubmit={handleConfirmDeleteAccount} className="space-y-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Current Password
                </label>
                <PasswordInput
                  required
                  value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)}
                  placeholder="Enter your current password"
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Type <span className="font-mono font-bold text-rose-700">DELETE</span> to confirm
                </label>
                <input
                  type="text"
                  required
                  value={deleteConfirmText}
                  onChange={(e) => setDeleteConfirmText(e.target.value)}
                  placeholder="DELETE"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-xs font-mono text-slate-900 focus:outline-none focus:ring-2 focus:ring-rose-500"
                />
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setShowDeleteModal(false)}
                  disabled={deleteBusy}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="danger"
                  size="sm"
                  isLoading={deleteBusy}
                  disabled={!deletePassword || deleteConfirmText !== 'DELETE' || deleteBusy}
                >
                  Delete Account Permanently
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};

import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { CheckCircle2, Mail, MessageSquare, ShieldCheck } from 'lucide-react';
import { useAuth } from '../hooks/useAuth';
import { authApi, PendingRegistrationState } from '../services/authApi';
import { Button } from '../components/common/Button';
import { CountryPhoneInput, isValidInternationalPhone } from '../components/common/CountryPhoneInput';
import { PasswordInput } from '../components/common/PasswordInput';
import { hasConsentFor } from '../utils/cookieConsent';

const REGISTER_DRAFT_KEY = 'isense_register_draft';

function loadRegisterDraft(): { fullName: string; organisation: string; email: string; phone: string } {
  try {
    const raw = sessionStorage.getItem(REGISTER_DRAFT_KEY);
    if (!raw) return { fullName: '', organisation: '', email: '', phone: '' };
    const parsed = JSON.parse(raw);
    return {
      fullName: typeof parsed.fullName === 'string' ? parsed.fullName : '',
      organisation: typeof parsed.organisation === 'string' ? parsed.organisation : '',
      email: typeof parsed.email === 'string' ? parsed.email : '',
      phone: typeof parsed.phone === 'string' ? parsed.phone : '',
    };
  } catch {
    return { fullName: '', organisation: '', email: '', phone: '' };
  }
}

interface PasswordStrength {
  label: string;
  barClass: string;
  textClass: string;
  percent: number;
}

function getPasswordStrength(password: string): PasswordStrength {
  if (!password) {
    return {
      label: 'Min 8 characters',
      barClass: 'bg-slate-200',
      textClass: 'text-slate-400',
      percent: 0,
    };
  }
  if (password.length < 8) {
    return {
      label: 'Too short (min 8 chars)',
      barClass: 'bg-rose-500',
      textClass: 'text-rose-600',
      percent: 20,
    };
  }
  const criteriaMet = [
    /[a-z]/.test(password) && /[A-Z]/.test(password),
    /\d/.test(password),
    /[^A-Za-z0-9]/.test(password),
    password.length >= 12,
  ].filter(Boolean).length;

  if (criteriaMet <= 1) {
    return { label: 'Weak', barClass: 'bg-rose-500', textClass: 'text-rose-600', percent: 25 };
  }
  if (criteriaMet === 2) {
    return { label: 'Fair', barClass: 'bg-amber-500', textClass: 'text-amber-600', percent: 50 };
  }
  if (criteriaMet === 3) {
    return { label: 'Good', barClass: 'bg-blue-500', textClass: 'text-blue-600', percent: 75 };
  }
  return { label: 'Strong', barClass: 'bg-emerald-500', textClass: 'text-emerald-600', percent: 100 };
}

type RegStage = 'details' | 'email_otp' | 'whatsapp_otp' | 'completed';

export const Register: React.FC = () => {
  const [initialDraft] = useState(() => loadRegisterDraft());
  const [stage, setStage] = useState<RegStage>('details');
  const [fullName, setFullName] = useState(initialDraft.fullName);
  const [organisation, setOrganisation] = useState(initialDraft.organisation);
  const [email, setEmail] = useState(initialDraft.email);
  const [phone, setPhone] = useState(initialDraft.phone);
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');

  const [pending, setPending] = useState<PendingRegistrationState | null>(null);
  const [regToken, setRegToken] = useState<string>('');
  const [emailOtp, setEmailOtp] = useState('');
  const [waOtp, setWaOtp] = useState('');
  const [emailSent, setEmailSent] = useState(false);
  const [waSent, setWaSent] = useState(false);
  const [cooldown, setCooldown] = useState(0);

  const [editingContact, setEditingContact] = useState(false);
  const [newContactValue, setNewContactValue] = useState('');

  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);

  const { completeVerifiedSession } = useAuth();
  const navigate = useNavigate();
  const passwordStrength = getPasswordStrength(password);

  useEffect(() => {
    if (!hasConsentFor('functional')) return;
    try {
      sessionStorage.setItem(
        REGISTER_DRAFT_KEY,
        JSON.stringify({ fullName, organisation, email, phone })
      );
    } catch {
      // ignore storage quota errors
    }
  }, [fullName, organisation, email, phone]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = window.setTimeout(() => setCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [cooldown]);

  const sendEmailOtp = async (regId: string, tok: string) => {
    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const res = await authApi.requestEmailOtp(regId, tok);
      setEmailSent(true);
      setCooldown(res.cooldownSeconds || 60);
      setInfoMsg(res.message);
    } catch (err: any) {
      setEmailSent(false);
      setError(err.message || 'Unable to send email verification code.');
    } finally {
      setIsLoading(false);
    }
  };

  const sendWhatsAppOtp = async (regId: string, tok: string) => {
    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const res = await authApi.requestWhatsAppOtp(regId, tok);
      setWaSent(true);
      setCooldown(res.cooldownSeconds || 60);
      setInfoMsg(res.message);
    } catch (err: any) {
      setWaSent(false);
      setError(err.message || 'Unable to send WhatsApp verification code.');
    } finally {
      setIsLoading(false);
    }
  };

  const handleInitiate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!organisation.trim()) {
      setError('Company / manufacturer name is required.');
      return;
    }
    if (!isValidInternationalPhone(phone)) {
      setError('Enter a valid international WhatsApp mobile number (e.g. +919876543210).');
      return;
    }
    if (password.length < 8 || password.length > 128) {
      setError('Password must contain between 8 and 128 characters.');
      return;
    }
    if (password !== confirmPassword) {
      setError('Passwords do not match.');
      return;
    }

    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const res = await authApi.initiateRegistration({
        fullName,
        companyName: organisation,
        email,
        phoneNumber: phone,
        password,
      });
      const tok = res.registrationToken || '';
      setPending(res);
      setRegToken(tok);
      if (res.emailVerified && res.whatsappVerified) {
        const authRes = await authApi.completeRegistration(res.registrationId, tok);
        completeVerifiedSession(authRes.user, authRes.token);
        try {
          sessionStorage.removeItem(REGISTER_DRAFT_KEY);
        } catch {
          // ignore
        }
        setStage('completed');
        setIsLoading(false);
        window.setTimeout(() => navigate('/dashboard'), 900);
      } else if (res.emailVerified && !res.whatsappVerified) {
        setStage('whatsapp_otp');
        setIsLoading(false);
        await sendWhatsAppOtp(res.registrationId, tok);
      } else {
        setStage('email_otp');
        setIsLoading(false);
        await sendEmailOtp(res.registrationId, tok);
      }
    } catch (err: any) {
      setIsLoading(false);
      setError(err.message || 'Unable to start registration.');
    }
  };

  const handleVerifyEmail = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pending) return;
    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const updated = await authApi.verifyEmailOtp(pending.registrationId, regToken, emailOtp);
      setPending(updated);
      setEmailOtp('');
      setEditingContact(false);
      setCooldown(0);
      setStage('whatsapp_otp');
      setIsLoading(false);
      await sendWhatsAppOtp(updated.registrationId, regToken);
    } catch (err: any) {
      setIsLoading(false);
      setError(err.message || 'Invalid email verification code.');
    }
  };

  const handleVerifyWhatsApp = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pending) return;
    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const updated = await authApi.verifyWhatsAppOtp(pending.registrationId, regToken, waOtp);
      setPending(updated);
      const authRes = await authApi.completeRegistration(updated.registrationId, regToken);
      completeVerifiedSession(authRes.user, authRes.token);
      try {
        sessionStorage.removeItem(REGISTER_DRAFT_KEY);
      } catch {
        // ignore
      }
      setStage('completed');
      setIsLoading(false);
      window.setTimeout(() => navigate('/dashboard'), 900);
    } catch (err: any) {
      setIsLoading(false);
      setError(err.message || 'WhatsApp verification failed.');
    }
  };

  const handleUpdateContact = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pending || !newContactValue.trim()) return;
    setError(null);
    setInfoMsg(null);
    setIsLoading(true);
    try {
      const payload =
        stage === 'email_otp'
          ? { registrationId: pending.registrationId, registrationToken: regToken, email: newContactValue.trim() }
          : { registrationId: pending.registrationId, registrationToken: regToken, phoneNumber: newContactValue.trim() };
      const updated = await authApi.updatePendingContact(payload);
      setPending(updated);
      setEditingContact(false);
      setNewContactValue('');
      setCooldown(0);
      setIsLoading(false);
      if (stage === 'email_otp') {
        setEmailSent(false);
        await sendEmailOtp(updated.registrationId, regToken);
      } else {
        setWaSent(false);
        await sendWhatsAppOtp(updated.registrationId, regToken);
      }
    } catch (err: any) {
      setIsLoading(false);
      setError(err.message || 'Unable to update contact details.');
    }
  };

  const emailStatusLabel = pending?.emailVerified
    ? 'Verified'
    : stage === 'email_otp' && emailSent
    ? 'Pending'
    : 'Not verified';
  const waStatusLabel = pending?.whatsappVerified
    ? 'Verified'
    : stage === 'whatsapp_otp' && waSent
    ? 'Pending'
    : 'Not verified';

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center p-4 py-8">
      <div className="w-full max-w-lg bg-white rounded-2xl border border-slate-200 p-8 shadow-sm space-y-5">
        <div className="text-center">
          <Link to="/" className="inline-flex items-center gap-2.5 mb-3">
            <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center font-bold text-xl shadow-xs">
              IS
            </div>
            <span className="font-bold text-slate-900 tracking-tight text-2xl">ISense</span>
          </Link>
          <h2 className="text-xl font-bold text-slate-900">Create your ISense account</h2>
          <p className="text-xs text-slate-500 mt-1">
            Email and WhatsApp verification are required before activating your manufacturer account
          </p>
        </div>

        {/* Separate Email & WhatsApp Verification Statuses */}
        {stage !== 'details' && (
          <div className="grid grid-cols-2 gap-2.5 text-xs">
            <div className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                <Mail className="w-3.5 h-3.5 text-blue-600" /> Email
              </span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                  emailStatusLabel === 'Verified'
                    ? 'bg-emerald-100 text-emerald-700'
                    : emailStatusLabel === 'Pending'
                    ? 'bg-amber-100 text-amber-800'
                    : 'bg-slate-200 text-slate-600'
                }`}
              >
                {emailStatusLabel}
              </span>
            </div>
            <div className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                <MessageSquare className="w-3.5 h-3.5 text-emerald-600" /> WhatsApp
              </span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                  waStatusLabel === 'Verified'
                    ? 'bg-emerald-100 text-emerald-700'
                    : waStatusLabel === 'Pending'
                    ? 'bg-amber-100 text-amber-800'
                    : 'bg-slate-200 text-slate-600'
                }`}
              >
                {waStatusLabel}
              </span>
            </div>
          </div>
        )}

        {error && (
          <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">
            {error}
          </div>
        )}

        {infoMsg && (
          <div className="p-3 rounded-lg bg-blue-50 border border-blue-200 text-xs text-blue-800">
            {infoMsg}
          </div>
        )}

        {/* STAGE A: User Details */}
        {stage === 'details' && (
          <form onSubmit={handleInitiate} className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Full Name *</label>
                <input
                  type="text"
                  required
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Rajesh Sharma"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Company / Manufacturer Name *</label>
                <input
                  type="text"
                  required
                  value={organisation}
                  onChange={(e) => setOrganisation(e.target.value)}
                  placeholder="Acme Manufacturing Pvt Ltd"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Email Address *</label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="rajesh@company.com"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">WhatsApp Mobile (with Country Code) *</label>
                <CountryPhoneInput
                  required
                  value={phone}
                  onChange={setPhone}
                  placeholder="9876543210"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Password *</label>
                <PasswordInput
                  required
                  minLength={8}
                  maxLength={128}
                  autoComplete="new-password"
                  value={password}
                  onChange={setPassword}
                  placeholder="••••••••"
                  ariaLabel="Password"
                />
                <div className="mt-2">
                  <div
                    className="h-1.5 w-full bg-slate-200 rounded-full overflow-hidden"
                    role="progressbar"
                    aria-valuenow={passwordStrength.percent}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-label="Password strength"
                  >
                    <div
                      className={`h-full rounded-full transition-all duration-300 ${passwordStrength.barClass}`}
                      style={{ width: `${passwordStrength.percent}%` }}
                    />
                  </div>
                  <div className="flex items-center justify-between mt-1">
                    <span className="text-[11px] text-slate-500">Password strength</span>
                    <span className={`text-[11px] font-medium ${passwordStrength.textClass}`}>
                      {passwordStrength.label}
                    </span>
                  </div>
                </div>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Confirm Password *</label>
                <PasswordInput
                  required
                  minLength={8}
                  maxLength={128}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  placeholder="••••••••"
                  ariaLabel="Confirm Password"
                />
              </div>
            </div>

            <Button type="submit" variant="primary" className="w-full justify-center" isLoading={isLoading}>
              Continue to Email Verification
            </Button>
          </form>
        )}

        {/* STAGE B: Email OTP Verification */}
        {stage === 'email_otp' && pending && (
          <div className="space-y-4">
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs space-y-1">
              <p className="font-semibold text-slate-800">Verify your email address</p>
              <p className="text-slate-600">
                Enter the 6-digit code sent to <strong className="text-slate-900">{pending.maskedEmail}</strong>.
              </p>
            </div>

            {!editingContact ? (
              <form onSubmit={handleVerifyEmail} className="space-y-3">
                <input
                  type="text"
                  inputMode="numeric"
                  pattern="[0-9]{6}"
                  maxLength={6}
                  required
                  value={emailOtp}
                  onChange={(e) => setEmailOtp(e.target.value)}
                  placeholder="Enter 6-digit Email OTP"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2.5 text-center text-base font-mono tracking-[0.35em] text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                <Button type="submit" variant="primary" className="w-full justify-center" isLoading={isLoading}>
                  Verify Email &amp; Continue
                </Button>
                <div className="flex items-center justify-between text-xs pt-1">
                  <button
                    type="button"
                    disabled={isLoading || cooldown > 0}
                    onClick={() => sendEmailOtp(pending.registrationId, regToken)}
                    className="font-semibold text-blue-600 hover:underline disabled:text-slate-400 disabled:no-underline"
                  >
                    {cooldown > 0 ? `Resend in ${cooldown}s` : emailSent ? 'Resend Email OTP' : 'Retry Send Email OTP'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setEditingContact(true);
                      setNewContactValue('');
                    }}
                    className="text-slate-500 hover:text-slate-800"
                  >
                    Change email
                  </button>
                </div>
              </form>
            ) : (
              <form onSubmit={handleUpdateContact} className="space-y-3">
                <input
                  type="email"
                  required
                  value={newContactValue}
                  onChange={(e) => setNewContactValue(e.target.value)}
                  placeholder="Enter corrected email address"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800"
                />
                <div className="flex gap-2">
                  <Button type="submit" variant="primary" size="sm" isLoading={isLoading}>
                    Update &amp; Send OTP
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={() => setEditingContact(false)}>
                    Cancel
                  </Button>
                </div>
              </form>
            )}
          </div>
        )}

        {/* STAGE C: WhatsApp OTP Verification */}
        {stage === 'whatsapp_otp' && pending && (
          <div className="space-y-4">
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs space-y-1">
              <p className="font-semibold text-slate-800">Verify your WhatsApp number</p>
              <p className="text-slate-600">
                Enter the 6-digit code sent via WhatsApp to <strong className="text-slate-900">{pending.maskedPhone}</strong>.
              </p>
            </div>

            {!editingContact ? (
              <form onSubmit={handleVerifyWhatsApp} className="space-y-3">
                <input
                  type="text"
                  inputMode="numeric"
                  pattern="[0-9]{6}"
                  maxLength={6}
                  required
                  value={waOtp}
                  onChange={(e) => setWaOtp(e.target.value)}
                  placeholder="Enter 6-digit WhatsApp OTP"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2.5 text-center text-base font-mono tracking-[0.35em] text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                <Button type="submit" variant="primary" className="w-full justify-center" isLoading={isLoading}>
                  Verify WhatsApp &amp; Activate Account
                </Button>
                <div className="flex items-center justify-between text-xs pt-1">
                  <button
                    type="button"
                    disabled={isLoading || cooldown > 0}
                    onClick={() => sendWhatsAppOtp(pending.registrationId, regToken)}
                    className="font-semibold text-blue-600 hover:underline disabled:text-slate-400 disabled:no-underline"
                  >
                    {cooldown > 0 ? `Resend in ${cooldown}s` : waSent ? 'Resend WhatsApp OTP' : 'Retry Send WhatsApp OTP'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setEditingContact(true);
                      setNewContactValue('');
                    }}
                    className="text-slate-500 hover:text-slate-800"
                  >
                    Change WhatsApp number
                  </button>
                </div>
              </form>
            ) : (
              <form onSubmit={handleUpdateContact} className="space-y-3">
                <input
                  type="tel"
                  required
                  value={newContactValue}
                  onChange={(e) => setNewContactValue(e.target.value)}
                  placeholder="+919876543210 (with country code)"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800"
                />
                <div className="flex gap-2">
                  <Button type="submit" variant="primary" size="sm" isLoading={isLoading}>
                    Update &amp; Send OTP
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={() => setEditingContact(false)}>
                    Cancel
                  </Button>
                </div>
              </form>
            )}
          </div>
        )}

        {/* STAGE D: Completed */}
        {stage === 'completed' && (
          <div className="py-6 text-center space-y-3">
            <div className="w-12 h-12 rounded-full bg-emerald-100 text-emerald-700 flex items-center justify-center mx-auto">
              <ShieldCheck className="w-6 h-6" />
            </div>
            <h3 className="text-base font-bold text-slate-900">Account Verified &amp; Activated</h3>
            <p className="text-xs text-slate-600">
              Both your email and WhatsApp number are verified. Redirecting to your ISense dashboard…
            </p>
            <Button variant="primary" size="sm" onClick={() => navigate('/dashboard')} icon={<CheckCircle2 className="w-4 h-4" />}>
              Go to Dashboard
            </Button>
          </div>
        )}

        <p className="text-center text-xs text-slate-500">
          Already have an account?{' '}
          <Link to="/login" className="font-semibold text-blue-600 hover:underline">
            Login here
          </Link>
        </p>
      </div>
    </div>
  );
};

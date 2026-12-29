







import React, { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { MessageCircle, ShieldCheck, ArrowRight, Mail, AlertCircle, CheckCircle2 } from 'lucide-react';
import { useAuth } from '../hooks/useAuth';
import { Button } from '../components/common/Button';
import { PasswordInput } from '../components/common/PasswordInput';
import { authApi } from '../services/authApi';

export const Login: React.FC = () => {



  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [needsVerification, setNeedsVerification] = useState(false);
  const [challengeToken, setChallengeToken] = useState('');
  const [challengeType, setChallengeType] = useState<'totp' | 'email'>('email');
  const [mfaCode, setMfaCode] = useState('');
  const [passkeyBusy, setPasskeyBusy] = useState(false);
  const { loginWithStatus, completeVerifiedSession } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [accountDeleted] = useState<boolean>(() => {
    const hasFlag = searchParams.get('deleted') === '1' || sessionStorage.getItem('isense_account_deleted') === '1';
    if (hasFlag) {
      try {
        sessionStorage.removeItem('isense_account_deleted');
      } catch {
        // ignore
      }
    }
    return hasFlag;
  });

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isLoading) return;
    setError(null);
    setNeedsVerification(false);
    setIsLoading(true);
    if (challengeToken) {
      try {
        const verified = await authApi.verifyLoginChallenge(challengeToken, mfaCode.trim());
        completeVerifiedSession(verified.user, verified.token);
        navigate('/dashboard');
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Verification failed.');
      } finally {
        setIsLoading(false);
      }
      return;
    }
    const result = await loginWithStatus({ email: email.trim(), password });
    setIsLoading(false);
    if (result.ok) {
      navigate('/dashboard');
      return;
    }
    if (result.requiresMfa && result.challengeToken) {
      setChallengeToken(result.challengeToken);
      setChallengeType(result.challengeType || 'email');
      setPassword('');
      setMfaCode('');
      return;
    }
    const msg = result.error || 'Invalid email or password.';
    setError(msg);
    if (result.status === 403 && msg.toLowerCase().includes('verification')) {
      setNeedsVerification(true);
    }
  };


  const handlePasskeyLogin = async () => {
    setError(null);
    if (!email.trim()) {
      setError('Enter your registered email address first, then choose Sign in with passkey.');
      return;
    }
    setPasskeyBusy(true);
    try {
      const verified = await authApi.authenticateWithPasskey(email.trim());
      completeVerifiedSession(verified.user, verified.token);
      navigate('/dashboard');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Passkey sign-in failed.');
    } finally {
      setPasskeyBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center p-4">
      <div className="w-full max-w-md bg-white rounded-2xl border border-slate-200 p-8 shadow-sm">
        {/* Brand Header */}
        <div className="text-center mb-8">
          <Link to="/" className="inline-flex items-center gap-2.5 mb-3">
            <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center font-bold text-xl shadow-xs">
              IS
            </div>
            <span className="font-bold text-slate-900 tracking-tight text-2xl">ISense</span>
          </Link>
          <h2 className="text-xl font-bold text-slate-900">Sign in to your account</h2>
          <p className="text-xs text-slate-500 mt-1">
            Access your BIS certification dashboard, applications &amp; documents
          </p>
        </div>

        {/* WhatsApp Fast Entry Option */}
        <div className="mb-6">
          <button
            type="button"
            disabled
            className="w-full py-2.5 px-4 rounded-xl border border-slate-200 bg-slate-100 text-slate-500 text-sm font-semibold flex items-center justify-center gap-2 cursor-not-allowed shadow-2xs"
          >
            <MessageCircle className="w-4 h-4 text-emerald-600" />
            <span>WhatsApp Login (Temporarily Unavailable)</span>
          </button>
          <div className="relative my-5">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-slate-200" />
            </div>
            <div className="relative flex justify-center text-xs uppercase">
              <span className="bg-white px-2 text-slate-400 font-medium">Or continue with email</span>
            </div>
          </div>
        </div>

        {/* Form */}
        <form onSubmit={handleLogin} className="space-y-4">
          {accountDeleted && (
            <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-medium flex items-start gap-2.5">
              <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-600 mt-0.5" />
              <div className="flex-1">
                Your ISense account has been deleted from active storage and all active sessions have been revoked.
              </div>
            </div>
          )}
          {error && (
            <div className="p-3 rounded-xl bg-rose-50 border border-rose-200/90 text-rose-800 text-xs font-medium flex items-start gap-2.5 animate-in fade-in">
              <AlertCircle className="w-4 h-4 shrink-0 text-rose-600 mt-0.5" />
              <div className="flex-1 space-y-1">
                <div>{error}</div>
                {needsVerification && (
                  <div>
                    <Link to="/register" className="font-semibold text-blue-700 hover:underline">
                      Complete registration verification →
                    </Link>
                  </div>
                )}
              </div>
            </div>
          )}

          {!challengeToken && (
          <>
          <div>
            <label className="block text-xs font-semibold text-slate-700 mb-1.5">Email Address</label>
            <div className="relative">
              <Mail className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="name@company.com"
                className="w-full bg-white border border-slate-300 rounded-lg pl-9 pr-3 py-2 text-sm text-slate-800 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent transition-all"
              />
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="block text-xs font-semibold text-slate-700">Password</label>
              <Link to="/forgot-password" className="text-xs text-blue-600 hover:underline">Forgot password?</Link>
            </div>
            <PasswordInput
              showLeftIcon
              required
              autoComplete="current-password"
              value={password}
              onChange={setPassword}
              placeholder="••••••••••••"
              ariaLabel="Password"
            />
          </div>
          </>
          )}

          {challengeToken && (
            <div className="space-y-3">
              <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-900">
                {challengeType === 'totp'
                  ? 'This is a new or unrecognised device. Enter the code from your authenticator app, or use one of your saved recovery codes.'
                  : 'This is a new or unrecognised device. We sent a verification code to your registered email address.'}
              </div>
              <label className="block text-xs font-semibold text-slate-700 mb-1.5">
                {challengeType === 'totp' ? 'Authenticator or recovery code' : 'Email verification code'}
              </label>
              <input
                inputMode="numeric"
                autoComplete="one-time-code"
                required
                maxLength={32}
                value={mfaCode}
                onChange={(e) => setMfaCode(e.target.value)}
                placeholder={challengeType === 'totp' ? 'Enter code' : '6-digit code'}
                className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2.5 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
              <button
                type="button"
                onClick={() => { setChallengeToken(''); setMfaCode(''); setError(null); }}
                className="text-xs font-semibold text-blue-600 hover:underline"
              >
                Back to password sign-in
              </button>
            </div>
          )}

          <Button
            type="submit"
            variant="primary"
            className="w-full justify-center mt-2"
            isLoading={isLoading}
          >
            {challengeToken ? 'Verify and Continue' : 'Login to Dashboard'}
          </Button>
          {!challengeToken && (
            <button
              type="button"
              onClick={handlePasskeyLogin}
              disabled={passkeyBusy || isLoading}
              className="w-full rounded-lg border border-slate-300 bg-white hover:bg-slate-50 disabled:opacity-60 text-slate-800 font-semibold text-sm py-2.5 flex items-center justify-center gap-2"
            >
              <ShieldCheck className="w-4 h-4" />
              {passkeyBusy ? 'Waiting for passkey…' : 'Sign in with passkey'}
            </button>
          )}
        </form>

        {/* Unified Platform Note */}
        <div className="mt-6 p-3 bg-slate-50 rounded-lg border border-slate-200/80 text-[11px] text-slate-500 text-center">
          First-time applicant? You can start with WhatsApp guidance or register your account directly.
        </div>

        {/* Register link */}
        <p className="text-center text-xs text-slate-500 mt-6">
          Don't have an account?{' '}
          <Link to="/register" className="font-semibold text-blue-600 hover:underline">
            Create account
          </Link>
        </p>
      </div>
    </div>
  );
};

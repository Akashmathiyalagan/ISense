import React, { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { AlertCircle, CheckCircle } from 'lucide-react';
import { authApi } from '../services/authApi';
import { PasswordInput } from '../components/common/PasswordInput';

export const ResetPassword: React.FC = () => {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const token = searchParams.get('token') || '';

  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [verificationCode, setVerificationCode] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    if (!token) {
      setError('The password reset link is missing its token. Request a new link.');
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

    setIsLoading(true);

    try {
      await authApi.resetPassword(token, password, verificationCode.trim() || undefined);
      setSuccess(true);
      setPassword('');
      setConfirmPassword('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to reset your password.');
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center p-4">
      <div className="w-full max-w-md bg-white rounded-2xl border border-slate-200 p-8 shadow-sm">
        <div className="text-center mb-8">
          <Link to="/" className="inline-flex items-center gap-2.5 mb-3">
            <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center font-bold text-xl">IS</div>
            <span className="font-bold text-slate-900 tracking-tight text-2xl">ISense</span>
          </Link>
          <h2 className="text-xl font-bold text-slate-900">Create a new password</h2>
          <p className="text-xs text-slate-500 mt-2">Choose a strong password for your ISense account.</p>
        </div>

        {success ? (
          <div className="text-center">
            <div className="mb-4 p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm flex items-center gap-2 text-left">
              <CheckCircle className="w-5 h-5 shrink-0" />
              Your password has been reset successfully.
            </div>
            <button
              onClick={() => navigate('/login')}
              className="w-full rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold text-sm py-2.5"
            >
              Continue to Login
            </button>
          </div>
        ) : (
          <>
            {error && (
              <div className="mb-4 p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-xs flex gap-2">
                <AlertCircle className="w-4 h-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            {!token && (
              <div className="mb-4 text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg p-3">
                No reset token was found. Please request a new password reset link.
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">New Password</label>
                <PasswordInput
                  showLeftIcon
                  required
                  minLength={8}
                  maxLength={128}
                  autoComplete="new-password"
                  value={password}
                  onChange={setPassword}
                  placeholder="Enter new password"
                  ariaLabel="New Password"
                />
                <p className="text-[11px] text-slate-500 mt-1">Use 8–128 characters.</p>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Authenticator or recovery code (if enabled)</label>
                <input
                  value={verificationCode}
                  onChange={(e) => setVerificationCode(e.target.value)}
                  maxLength={32}
                  autoComplete="one-time-code"
                  placeholder="Leave blank if two-step verification is not enabled"
                  className="w-full bg-white border border-slate-300 rounded-lg px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                <p className="mt-1 text-[11px] text-slate-500">If your account uses an authenticator app, enter its six-digit code or one unused recovery code.</p>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1.5">Confirm New Password</label>
                <PasswordInput
                  required
                  minLength={8}
                  maxLength={128}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  placeholder="Re-enter new password"
                  ariaLabel="Confirm New Password"
                />
              </div>

              <button
                type="submit"
                disabled={isLoading || !token}
                className="w-full rounded-lg bg-blue-600 hover:bg-blue-700 disabled:opacity-60 text-white font-semibold text-sm py-2.5 transition-colors"
              >
                {isLoading ? 'Resetting...' : 'Reset Password'}
              </button>
            </form>
          </>
        )}

        {!success && (
          <Link to="/login" className="mt-6 block text-center text-xs font-semibold text-blue-600 hover:underline">
            Back to Login
          </Link>
        )}
      </div>
    </div>
  );
};

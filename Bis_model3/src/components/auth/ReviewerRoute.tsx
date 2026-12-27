import React from 'react';
import { ShieldAlert } from 'lucide-react';
import { useAuth } from '../../hooks/useAuth';
import { isAdminRole, isReviewerRole } from '../../utils/roles';

export const ReviewerRoute: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { currentUser, isLoading } = useAuth();

  if (isLoading) {
    return (
      <div className="p-8 text-xs text-slate-500">
        Verifying reviewer permissions...
      </div>
    );
  }

  if (!isReviewerRole(currentUser) && !isAdminRole(currentUser)) {
    return (
      <div className="max-w-lg mx-auto mt-12 bg-white rounded-xl border border-slate-200 p-6 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-rose-500 mx-auto" />
        <h2 className="text-base font-semibold text-slate-900">Reviewer Access Required</h2>
        <p className="text-xs text-slate-500">
          Your account does not have permission to access the BIS Reviewer Queue.
        </p>
      </div>
    );
  }

  return <>{children}</>;
};

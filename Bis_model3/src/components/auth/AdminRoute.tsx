import React from 'react';
import { ShieldAlert } from 'lucide-react';
import { useAuth } from '../../hooks/useAuth';
import { isAdminRole } from '../../utils/roles';

export const AdminRoute: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { currentUser, isLoading } = useAuth();

  if (isLoading) {
    return (
      <div className="p-8 text-xs text-slate-500">
        Verifying administrative permissions...
      </div>
    );
  }

  if (!isAdminRole(currentUser)) {
    return (
      <div className="max-w-lg mx-auto mt-12 bg-white rounded-xl border border-slate-200 p-6 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-rose-500 mx-auto" />
        <h2 className="text-base font-semibold text-slate-900">Administrator Access Required</h2>
        <p className="text-xs text-slate-500">
          Your account does not have permission to access the ISense Admin Console.
        </p>
      </div>
    );
  }

  return <>{children}</>;
};

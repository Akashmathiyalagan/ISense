import React from 'react';
import { Link } from 'react-router-dom';
import { Search, FolderOpen, Sparkles, ChevronRight } from 'lucide-react';

export const QuickActions: React.FC = () => {
  const actions = [
    {
      to: '/standards',
      label: 'BIS Standards',
      description: 'Search Indian Standards and product scope',
      icon: Search,
      iconColor: 'text-blue-600 bg-blue-50 border-blue-100',
    },
    {
      to: '/documents',
      label: 'Documents',
      description: 'Upload lab reports and compliance dossiers',
      icon: FolderOpen,
      iconColor: 'text-amber-600 bg-amber-50 border-amber-100',
    },
    {
      to: '/new-application',
      label: 'New Application',
      description: 'Identify product scope, standards, and requirements',
      icon: Sparkles,
      iconColor: 'text-emerald-600 bg-emerald-50 border-emerald-100',
    },
  ];

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-4 sm:p-5 shadow-xs">
      <div className="mb-3">
        <h3 className="font-semibold text-slate-900 text-sm sm:text-base">Quick Access</h3>
        <p className="text-xs text-slate-500">Direct shortcuts to core compliance workflows</p>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        {actions.map((item) => {
          const Icon = item.icon;
          return (
            <Link
              key={item.to}
              to={item.to}
              className="flex items-center justify-between gap-3 p-3 rounded-lg border border-slate-200 hover:border-blue-300 hover:bg-slate-50/70 transition-colors group"
            >
              <div className="flex items-center gap-3 min-w-0">
                <div
                  className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 border ${item.iconColor}`}
                >
                  <Icon className="w-4 h-4" />
                </div>
                <div className="min-w-0">
                  <p className="text-xs font-semibold text-slate-900 group-hover:text-blue-600 transition-colors truncate">
                    {item.label}
                  </p>
                  <p className="text-[11px] text-slate-500 mt-0.5 truncate">
                    {item.description}
                  </p>
                </div>
              </div>
              <ChevronRight className="w-4 h-4 text-slate-400 group-hover:text-blue-600 shrink-0 transition-colors" />
            </Link>
          );
        })}
      </div>
    </section>
  );
};

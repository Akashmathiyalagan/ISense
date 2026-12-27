import React from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import {
  LayoutDashboard,
  FileText,
  Search,
  Sparkles,
  CheckSquare,
  FolderOpen,
  Bot,
  Compass,
  User,
  Settings,
  ShieldCheck,
  LogOut,
} from 'lucide-react';
import { useAuth } from '../../hooks/useAuth';
import { formatRoleLabel, isAdminRole, isReviewerRole } from '../../utils/roles';

interface SidebarProps {
  onCloseMobile?: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({ onCloseMobile }) => {
  const { currentUser, logout } = useAuth();
  const navigate = useNavigate();


const handleLogout = async () => {
  await logout();
  navigate('/login');

  if (onCloseMobile) {
    onCloseMobile();
  }
};




  const isAdmin = isAdminRole(currentUser);
  const isReviewer = isReviewerRole(currentUser);

  const navLinks = [
    { to: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { to: '/applications', label: 'Applications', icon: FileText },
    { to: '/standards', label: 'BIS Standards', icon: Search },
    { to: '/requirements', label: 'Requirements', icon: CheckSquare },
    { to: '/documents', label: 'Documents', icon: FolderOpen },
    { to: '/ai-assistant', label: 'AI Assistant', icon: Bot },
    { to: '/tracking', label: 'Tracking', icon: Compass },
    { to: '/profile', label: 'Profile', icon: User },
    { to: '/settings', label: 'Settings', icon: Settings },
    ...((isReviewer || isAdmin) ? [
      { to: '/reviewer', label: 'Review Queue', icon: CheckSquare },
    ] : []),
    ...(isAdmin ? [
      { to: '/admin', label: 'Admin Console', icon: ShieldCheck },
      { to: '/admin/dashboard', label: 'Admin Overview', icon: LayoutDashboard },
      { to: '/admin/users', label: 'Users & Manufacturers', icon: User },
      { to: '/admin/reviewers', label: 'Reviewers', icon: CheckSquare },
      { to: '/admin/roles', label: 'Roles & Permissions', icon: ShieldCheck },
      { to: '/admin/regulatory', label: 'Regulatory Sources', icon: Search },
      { to: '/admin/security', label: 'Security Operations', icon: ShieldCheck },
      { to: '/admin/audit-logs', label: 'Audit & Security', icon: ShieldCheck },
      { to: '/admin/health', label: 'System Health', icon: Compass },
    ] : []),
  ];

  return (
    <aside className="w-64 bg-white border-r border-slate-200 flex flex-col h-full select-none">
      {/* Brand Header */}
      <div className="p-5 border-b border-slate-100 flex items-center justify-between">
        <NavLink to="/dashboard" className="flex items-center gap-2.5" onClick={onCloseMobile}>
          <div className="w-9 h-9 rounded-lg bg-blue-600 text-white flex items-center justify-center shadow-xs font-bold text-lg">
            IS
          </div>
          <div>
            <span className="font-bold text-slate-900 tracking-tight text-lg leading-none block">
              ISense
            </span>
            <p className="text-[11px] text-slate-500 font-normal leading-tight mt-0.5">
              BIS Certification Platform
            </p>
          </div>
        </NavLink>
      </div>

      {/* Navigation Links */}
      <div className="flex-1 overflow-y-auto px-3 py-3 space-y-1">
        {navLinks.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              onClick={onCloseMobile}
              className={({ isActive }) =>
                `flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                  isActive
                    ? 'bg-blue-50 text-blue-700 font-semibold'
                    : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
                }`
              }
            >
              <Icon className="w-4 h-4 shrink-0" />
              <span>{item.label}</span>
            </NavLink>
          );
        })}
      </div>

      {/* User profile & Logout */}
      <div className="p-3 border-t border-slate-100 bg-white">
        <div className="flex items-center justify-between gap-2 p-1.5 rounded-lg hover:bg-slate-50">
          <div className="flex items-center gap-2.5 overflow-hidden">
            <div className="w-8 h-8 rounded-full bg-slate-200 text-slate-700 flex items-center justify-center font-semibold text-xs shrink-0">
              {currentUser?.fullName
                ? currentUser.fullName
                    .split(' ')
                    .map((n) => n[0])
                    .join('')
                    .slice(0, 2)
                : 'U'}
            </div>
            <div className="truncate">
              <p className="text-xs font-semibold text-slate-800 truncate">
                {currentUser?.fullName || 'Rajesh Sharma'}
              </p>
              <p className="text-[11px] text-slate-500 truncate">
                {formatRoleLabel(currentUser)}
              </p>
            </div>
          </div>
          <button
            onClick={handleLogout}
            title="Log out"
            className="p-1.5 text-slate-400 hover:text-rose-600 hover:bg-rose-50 rounded-md transition-colors"
            aria-label="Logout"
          >
            <LogOut className="w-4 h-4" />
          </button>
        </div>
      </div>
    </aside>
  );
};

import { User } from '../types/user';

const ADMIN_ROLE_KEYS = new Set([
  'admin',
  'security_admin',
  'security administrator',
  'super_admin',
  'super administrator',
]);

export function getNormalizedRole(user?: Pick<User, 'role' | 'userType'> | null): string {
  return String(user?.role || user?.userType || '').trim().toLowerCase();
}

export function isAdminRole(user?: Pick<User, 'role' | 'userType'> | null): boolean {
  return ADMIN_ROLE_KEYS.has(getNormalizedRole(user));
}

export function isSuperAdminRole(user?: Pick<User, 'role' | 'userType'> | null): boolean {
  const r = getNormalizedRole(user);
  return r === 'super_admin' || r === 'super administrator';
}

export function isReviewerRole(user?: Pick<User, 'role' | 'userType'> | null): boolean {
  return getNormalizedRole(user) === 'reviewer';
}

export function formatRoleLabel(user?: Pick<User, 'role' | 'userType'> | null): string {
  const r = getNormalizedRole(user);
  if (r === 'super_admin' || r === 'super administrator') return 'Super Admin';
  if (r === 'security_admin' || r === 'security administrator') return 'Security Admin';
  if (r === 'admin') return 'Admin';
  if (r === 'reviewer') return 'Reviewer';
  return user?.userType || 'Manufacturer';
}

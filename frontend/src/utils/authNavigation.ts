import type { UserRole } from '../types';

/**
 * Maps an authenticated user role to their authorized dashboard route.
 */
export const getDashboardPathForRole = (role: UserRole | string): string => {
  switch (role) {
    case 'CITIZEN':
      return '/citizen';
    case 'SANITATION_WORKER':
      return '/worker';
    case 'DRIVER':
      return '/driver';
    case 'WARD_SUPERVISOR':
    case 'MUNICIPAL_ADMIN':
      return '/supervisor';
    default:
      return '/login';
  }
};

/**
 * Checks whether a given pathname is an unauthenticated public route.
 */
export const isPublicPath = (path: string): boolean => {
  return (
    path === '/' ||
    path === '/welcome' ||
    path.startsWith('/login') ||
    path === '/register' ||
    path === '/staff-access'
  );
};

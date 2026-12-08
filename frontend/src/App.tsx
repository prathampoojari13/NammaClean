import React, { useEffect, useState } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { Layout } from './components/layout/Layout';
import { WelcomePage } from './pages/WelcomePage';
import { LoginPage } from './pages/LoginPage';
import { RegisterPage } from './pages/RegisterPage';
import { StaffAccessPage } from './pages/StaffAccessPage';
import { CitizenDashboard } from './pages/dashboards/CitizenDashboard';
import { SupervisorDashboard } from './pages/dashboards/SupervisorDashboard';
import { WorkerDashboard } from './pages/dashboards/WorkerDashboard';
import { DriverDashboard } from './pages/dashboards/DriverDashboard';
import { AdminDashboard } from './pages/dashboards/AdminDashboard';
import { NotFoundPage } from './pages/NotFoundPage';
import { apiClient } from './api/client';
import { getDashboardPathForRole, isPublicPath } from './utils/authNavigation';
import type { User, UserRole } from './types';

const ALLOWED_CITIZEN: UserRole[] = ['CITIZEN'];
const ALLOWED_SUPERVISOR: UserRole[] = ['WARD_SUPERVISOR', 'MUNICIPAL_ADMIN'];
const ALLOWED_WORKER: UserRole[] = ['SANITATION_WORKER', 'DRIVER'];
const ALLOWED_DRIVER: UserRole[] = ['DRIVER'];
const ALLOWED_ADMIN: UserRole[] = ['MUNICIPAL_ADMIN'];

export const RootRoute: React.FC = () => {
  const [state, setState] = useState<'checking' | 'unauthenticated' | { role: UserRole }>('checking');

  useEffect(() => {
    let active = true;

    const restoreSession = async () => {
      let token =
        apiClient.getToken() ||
        apiClient.getTokenForAllowedRoles([
          'CITIZEN',
          'SANITATION_WORKER',
          'DRIVER',
          'WARD_SUPERVISOR',
          'MUNICIPAL_ADMIN',
        ]);

      if (!token) {
        token = await apiClient.refreshAccessToken();
      }

      if (!token) {
        if (active) setState('unauthenticated');
        return;
      }

      apiClient.setToken(token);
      const cachedUser = apiClient.getCachedUser(token);
      if (cachedUser && cachedUser.role) {
        if (active) {
          setState({ role: cachedUser.role });
        }
        return;
      }

      try {
        const user = await apiClient.get<User>('/users/me');
        if (active) {
          apiClient.setCachedUser(token, user);
          setState({ role: user.role });
        }
      } catch (err: unknown) {
        if (active) {
          const status =
            typeof err === 'object' && err !== null && 'status' in err
              ? Number((err as { status: unknown }).status)
              : 0;
          if (status === 401 || status === 403) {
            apiClient.setToken(null);
            try {
              localStorage.removeItem('nammaclean.access_token');
              localStorage.removeItem('nammaclean.user_role');
            } catch {
              // Ignore storage errors in restricted contexts
            }
          }
          setState('unauthenticated');
        }
      }
    };

    restoreSession();

    return () => {
      active = false;
    };
  }, []);

  if (state === 'checking') {
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '100vh',
          backgroundColor: '#0B3024',
          color: '#FFFFFF',
        }}
      >
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '1.25rem', fontWeight: 800, letterSpacing: '-0.02em', marginBottom: '0.4rem' }}>
            NammaClean
          </div>
          <div style={{ fontSize: '0.85rem', color: '#74C69D' }}>Verifying session...</div>
        </div>
      </div>
    );
  }

  if (state === 'unauthenticated') {
    return <Navigate to="/login" replace />;
  }

  const destination = getDashboardPathForRole(state.role);
  return <Navigate to={destination} replace />;
};

const RoleRoute: React.FC<{ allowed: UserRole[]; children: React.ReactElement }> = ({ allowed, children }) => {
  const location = useLocation();
  const [state, setState] = useState<'loading' | 'allowed' | 'denied'>(() => {
    try {
      const token = apiClient.getTokenForAllowedRoles(allowed);
      if (!token) return 'loading';
      const cachedUser = apiClient.getCachedUser(token);
      if (cachedUser) {
        return allowed.includes(cachedUser.role) ? 'allowed' : 'denied';
      }
    } catch {
      return 'loading';
    }
    return 'loading';
  });

  useEffect(() => {
    let active = true;

    const verifyAccess = async () => {
      let token = apiClient.getTokenForAllowedRoles(allowed);
      if (!token) {
        const refreshed = await apiClient.refreshAccessToken();
        if (refreshed) {
          const refreshedUser = apiClient.getCachedUser(refreshed);
          if (refreshedUser && allowed.includes(refreshedUser.role)) {
            token = refreshed;
          } else {
            token = apiClient.getTokenForAllowedRoles(allowed);
          }
        }
      }

      if (!token) {
        if (active) setState('denied');
        return;
      }

      apiClient.setToken(token);
      const cachedUser = apiClient.getCachedUser(token);
      if (cachedUser) {
        if (active) {
          setState(allowed.includes(cachedUser.role) ? 'allowed' : 'denied');
        }
        return;
      }

      try {
        const user = await apiClient.get<User>('/users/me');
        if (active) {
          apiClient.setCachedUser(token, user);
          setState(allowed.includes(user.role) ? 'allowed' : 'denied');
        }
      } catch {
        if (active) setState('denied');
      }
    };

    verifyAccess();

    return () => {
      active = false;
    };
  }, [allowed, location.pathname]);

  if (state === 'loading') {
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '100vh',
          backgroundColor: '#0B3024',
          color: '#FFFFFF',
        }}
      >
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '1.25rem', fontWeight: 800, letterSpacing: '-0.02em', marginBottom: '0.4rem' }}>
            NammaClean
          </div>
          <div style={{ fontSize: '0.85rem', color: '#74C69D' }}>Verifying role authorization...</div>
        </div>
      </div>
    );
  }

  if (state === 'denied') return <Navigate to="/login" replace />;
  return children;
};

export const App: React.FC = () => {
  useEffect(() => {
    // Global 401 Unauthorized interceptor listener:
    // If an authenticated session expires while a user is on a protected route,
    // cleanly redirect them to the corresponding login portal with an expiration notice.
    const handleUnauthorized = () => {
      const path = window.location.pathname;
      if (!isPublicPath(path)) {
        let redirectPath = '/login?session_expired=true';
        if (path.startsWith('/supervisor') || path.startsWith('/admin')) {
          redirectPath = '/login/official?session_expired=true';
        } else if (path.startsWith('/worker') || path.startsWith('/driver')) {
          redirectPath = '/login/staff?session_expired=true';
        }
        window.location.replace(redirectPath);
      }
    };

    window.addEventListener('nammaclean:unauthorized', handleUnauthorized);

    // Back-Forward Cache (bfcache) protection:
    // If a cached page is restored via browser back-button after logout, ensure immediate redirect.
    const handlePageShow = (event: PageTransitionEvent) => {
      if (event.persisted) {
        const token = apiClient.getToken();
        const path = window.location.pathname;
        if (!token && !isPublicPath(path)) {
          window.location.replace('/login');
        }
      }
    };
    window.addEventListener('pageshow', handlePageShow);
    return () => {
      window.removeEventListener('nammaclean:unauthorized', handleUnauthorized);
      window.removeEventListener('pageshow', handlePageShow);
    };
  }, []);

  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<RootRoute />} />
        <Route
          path="/citizen"
          element={
            <RoleRoute allowed={ALLOWED_CITIZEN}>
              <CitizenDashboard />
            </RoleRoute>
          }
        />
        <Route
          path="/supervisor"
          element={
            <RoleRoute allowed={ALLOWED_SUPERVISOR}>
              <SupervisorDashboard />
            </RoleRoute>
          }
        />
        <Route
          path="/admin"
          element={
            <RoleRoute allowed={ALLOWED_ADMIN}>
              <AdminDashboard />
            </RoleRoute>
          }
        />
        <Route
          path="/worker"
          element={
            <RoleRoute allowed={ALLOWED_WORKER}>
              <WorkerDashboard />
            </RoleRoute>
          }
        />
        <Route
          path="/driver"
          element={
            <RoleRoute allowed={ALLOWED_DRIVER}>
              <DriverDashboard />
            </RoleRoute>
          }
        />
        <Route element={<Layout />}>
          <Route path="welcome" element={<WelcomePage />} />
          <Route path="login" element={<LoginPage />} />
          <Route path="login/staff" element={<LoginPage />} />
          <Route path="login/official" element={<LoginPage />} />
          <Route path="register" element={<RegisterPage />} />
          <Route path="staff-access" element={<StaffAccessPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
};

export default App;
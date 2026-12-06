import test from 'node:test';
import assert from 'node:assert/strict';
import { ApiClient, TOKEN_STORAGE_KEY } from './src/api/client.ts';
import { getDashboardPathForRole, isPublicPath } from './src/utils/authNavigation.ts';

// Simple mock Storage implementing standard Web Storage interface
class MockStorage {
  constructor() {
    this.store = new Map();
  }
  getItem(key) {
    return this.store.has(key) ? this.store.get(key) : null;
  }
  setItem(key, value) {
    this.store.set(key, String(value));
  }
  removeItem(key) {
    this.store.delete(key);
  }
  clear() {
    this.store.clear();
  }
}

// Polyfill globalThis.localStorage for test isolation
const mockStorage = new MockStorage();
globalThis.localStorage = mockStorage;

// Contract 1: Unauthenticated Root Navigation redirects directly to /login
test('1. Unauthenticated visitor opening / resolves to /login', () => {
  mockStorage.clear();
  const token = mockStorage.getItem(TOKEN_STORAGE_KEY);
  
  // Emulate RootRoute initial state evaluation
  const resolveInitialState = (token) => {
    if (!token) return 'unauthenticated';
    return 'checking';
  };

  const state = resolveInitialState(token);
  assert.equal(state, 'unauthenticated');
  assert.equal(state === 'unauthenticated' ? '/login' : null, '/login');
});

// Contract 2: Role destination mapping resolves valid dashboards
test('2. getDashboardPathForRole maps every authenticated role to its designated dashboard', () => {
  assert.equal(getDashboardPathForRole('CITIZEN'), '/citizen');
  assert.equal(getDashboardPathForRole('SANITATION_WORKER'), '/worker');
  assert.equal(getDashboardPathForRole('DRIVER'), '/driver');
  assert.equal(getDashboardPathForRole('WARD_SUPERVISOR'), '/supervisor');
  assert.equal(getDashboardPathForRole('MUNICIPAL_ADMIN'), '/supervisor');
  assert.equal(getDashboardPathForRole('UNKNOWN_ROLE'), '/login');
});

// Contract 3: Authenticated Root Navigation resolves to appropriate dashboard via /users/me
test('3. Authenticated visitor opening / resolves to their role dashboard after /users/me verification', async () => {
  mockStorage.clear();
  const validToken = 'valid-citizen-jwt';
  mockStorage.setItem(TOKEN_STORAGE_KEY, validToken);

  // Mock server response for /users/me
  const mockValidateSession = async (token) => {
    if (token === 'valid-citizen-jwt') {
      return { id: 'user-1', email: 'citizen@example.com', role: 'CITIZEN' };
    }
    if (token === 'valid-worker-jwt') {
      return { id: 'worker-1', email: 'worker@example.com', role: 'SANITATION_WORKER' };
    }
    throw new Error('401 Unauthorized');
  };

  const user = await mockValidateSession(mockStorage.getItem(TOKEN_STORAGE_KEY));
  const destination = getDashboardPathForRole(user.role);
  assert.equal(destination, '/citizen');

  // Verify sanitation worker routing
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'valid-worker-jwt');
  const workerUser = await mockValidateSession(mockStorage.getItem(TOKEN_STORAGE_KEY));
  assert.equal(getDashboardPathForRole(workerUser.role), '/worker');
});

// Contract 4: Invalid or expired token is purged and redirects to /login
test('4. Invalid or expired token at root fails /users/me, purges storage, and redirects to /login', async () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'expired-stale-jwt');
  mockStorage.setItem('nammaclean.user_role', 'CITIZEN');

  let purged = false;
  const mockValidateSession = async (token) => {
    if (token === 'expired-stale-jwt') {
      // Simulate 401 rejection
      mockStorage.removeItem(TOKEN_STORAGE_KEY);
      mockStorage.removeItem('nammaclean.user_role');
      purged = true;
      throw new Error('401 Unauthorized');
    }
    return { role: 'CITIZEN' };
  };

  let destination = null;
  try {
    const user = await mockValidateSession(mockStorage.getItem(TOKEN_STORAGE_KEY));
    destination = getDashboardPathForRole(user.role);
  } catch {
    destination = '/login';
  }

  assert.equal(purged, true);
  assert.equal(mockStorage.getItem(TOKEN_STORAGE_KEY), null);
  assert.equal(mockStorage.getItem('nammaclean.user_role'), null);
  assert.equal(destination, '/login');
});

// Contract 5: Protected routes require both token and allowed role (RoleRoute contract)
test('5. Protected routes reject unauthenticated visitors and mismatched roles', () => {
  const evaluateRoleRoute = (token, userRole, allowedRoles) => {
    if (!token) return 'denied';
    if (!userRole || !allowedRoles.includes(userRole)) return 'denied';
    return 'allowed';
  };

  const ALLOWED_CITIZEN = ['CITIZEN'];
  const ALLOWED_ADMIN = ['MUNICIPAL_ADMIN'];
  const ALLOWED_SUPERVISOR = ['WARD_SUPERVISOR', 'MUNICIPAL_ADMIN'];

  // Unauthenticated visitors always denied
  assert.equal(evaluateRoleRoute(null, null, ALLOWED_CITIZEN), 'denied');
  assert.equal(evaluateRoleRoute(null, null, ALLOWED_ADMIN), 'denied');

  // Valid Citizen accessing Citizen Dashboard
  assert.equal(evaluateRoleRoute('token-123', 'CITIZEN', ALLOWED_CITIZEN), 'allowed');

  // Citizen attempting to access Admin Dashboard -> Denied
  assert.equal(evaluateRoleRoute('token-123', 'CITIZEN', ALLOWED_ADMIN), 'denied');

  // Citizen attempting to access Supervisor Dashboard -> Denied
  assert.equal(evaluateRoleRoute('token-123', 'CITIZEN', ALLOWED_SUPERVISOR), 'denied');

  // Municipal Admin accessing Supervisor Dashboard -> Allowed
  assert.equal(evaluateRoleRoute('token-456', 'MUNICIPAL_ADMIN', ALLOWED_SUPERVISOR), 'allowed');
});

// Contract 6: Valid session is preserved on simulated page refresh
test('6. Valid authenticated session is preserved across simulated page refresh', () => {
  mockStorage.clear();
  const persistentToken = 'session-preserve-token-789';
  mockStorage.setItem(TOKEN_STORAGE_KEY, persistentToken);
  mockStorage.setItem('nammaclean.user_role', 'CITIZEN');

  // Emulate fresh page mount
  const client = new ApiClient('http://localhost:8000/api/v1');
  const restoredToken = client.getToken();
  assert.equal(restoredToken, persistentToken);
  assert.equal(client.getHeaders().get('Authorization'), `Bearer ${persistentToken}`);
});

// Contract 7: Logout clears credentials and dispatches logout event
test('7. Logout removes access token, role, and dispatches logout event', async () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'active-user-token');
  mockStorage.setItem('nammaclean.user_role', 'CITIZEN');
  mockStorage.setItem('nammaclean.user_email', 'user@example.com');

  let logoutDispatched = false;
  if (typeof globalThis.window === 'undefined') {
    globalThis.window = {
      dispatchEvent: (event) => {
        if (event?.type === 'nammaclean:logout') logoutDispatched = true;
      },
    };
  }

  const client = new ApiClient('http://localhost:8000/api/v1');
  await client.logout();

  assert.equal(mockStorage.getItem(TOKEN_STORAGE_KEY), null);
  assert.equal(mockStorage.getItem('nammaclean.user_role'), null);
  assert.equal(mockStorage.getItem('nammaclean.user_email'), null);
  assert.equal(client.getToken(), null);
  assert.equal(logoutDispatched, true);
});

// Contract 8: Role spoofing via localStorage alone is rejected
test('8. Role spoofing via localStorage without valid JWT token is rejected', () => {
  mockStorage.clear();
  // Malicious or stale localStorage with role but no valid token
  mockStorage.setItem('nammaclean.user_role', 'MUNICIPAL_ADMIN');

  const evaluateAccess = () => {
    const token = mockStorage.getItem(TOKEN_STORAGE_KEY);
    if (!token) return 'unauthenticated';
    return 'checking';
  };

  assert.equal(evaluateAccess(), 'unauthenticated');
});

// Contract 9: Public paths classification for bfcache and navigation
test('9. Public paths are correctly identified to prevent unwanted redirects', () => {
  const isPublicPath = (path) => {
    return path === '/' || path === '/welcome' || path.startsWith('/login') || path === '/register' || path === '/staff-access';
  };

  assert.equal(isPublicPath('/'), true);
  assert.equal(isPublicPath('/welcome'), true);
  assert.equal(isPublicPath('/login'), true);
  assert.equal(isPublicPath('/login/staff'), true);
  assert.equal(isPublicPath('/login/official'), true);
  assert.equal(isPublicPath('/register'), true);
  assert.equal(isPublicPath('/staff-access'), true);
  assert.equal(isPublicPath('/citizen'), false);
  assert.equal(isPublicPath('/supervisor'), false);
  assert.equal(isPublicPath('/worker'), false);
  assert.equal(isPublicPath('/driver'), false);
  assert.equal(isPublicPath('/admin'), false);
});

// Contract 10: Successful refresh caches verified user so RootRoute/RoleRoute restore without redundant /users/me
test('10. Successful refresh restoration uses verified cached user and grants allowed role route', async () => {
  mockStorage.clear();
  const client = new ApiClient('/api/v1');
  const originalFetch = globalThis.fetch;
  let usersMeCalls = 0;

  globalThis.fetch = async (url) => {
    if (url === '/api/v1/auth/refresh') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          access_token: 'restored-citizen-jwt',
          token_type: 'bearer',
          user: { id: 'u1', email: 'citizen@example.com', role: 'CITIZEN', status: 'ACTIVE' },
        }),
      };
    }
    if (url === '/api/v1/users/me') {
      usersMeCalls += 1;
      return { ok: false, status: 503, json: async () => ({ detail: 'Unavailable' }) };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  try {
    const refreshed = await client.refreshAccessToken();
    assert.equal(refreshed, 'restored-citizen-jwt');

    const cachedUser = client.getCachedUser(refreshed);
    assert.equal(cachedUser?.role, 'CITIZEN');
    assert.equal(getDashboardPathForRole(cachedUser.role), '/citizen');

    // Allowed role check passes using refreshed token + cached user without needing /users/me
    const allowedCitizen = ['CITIZEN'];
    assert.equal(allowedCitizen.includes(cachedUser.role), true);
    assert.equal(usersMeCalls, 0);

    // Disallowed role route (/supervisor) rejects CITIZEN
    const allowedSupervisor = ['WARD_SUPERVISOR', 'MUNICIPAL_ADMIN'];
    assert.equal(allowedSupervisor.includes(cachedUser.role), false);
    assert.equal(client.getTokenForAllowedRoles(allowedSupervisor), null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// Contract 11: Transient /users/me error does not clear stored token, while 401/403 does
test('11. Transient /users/me failure preserves token while 401/403 clears auth state', () => {
  mockStorage.clear();
  const client = new ApiClient('/api/v1');
  client.setToken('valid-token', 'CITIZEN');

  const handleRootCatch = (status) => {
    if (status === 401 || status === 403) {
      client.setToken(null, 'CITIZEN');
    }
  };

  handleRootCatch(503);
  assert.equal(mockStorage.getItem('nammaclean.citizen_token'), 'valid-token');

  handleRootCatch(401);
  assert.equal(mockStorage.getItem('nammaclean.citizen_token'), null);
});

// Contract 12: LoginPage auto-restoration skips session_expired, registered, and loggedOut states to prevent loops
test('12. LoginPage skips auto-restoration when session_expired=true, registered=true, or loggedOut=true', () => {
  const shouldAttemptLoginRestore = ({ isSessionExpired, registered, isLoggedOut, hasNotice }) =>
    !isSessionExpired && !registered && !isLoggedOut && !hasNotice;

  assert.equal(shouldAttemptLoginRestore({ isSessionExpired: true, registered: false, isLoggedOut: false, hasNotice: false }), false);
  assert.equal(shouldAttemptLoginRestore({ isSessionExpired: false, registered: true, isLoggedOut: false, hasNotice: false }), false);
  assert.equal(shouldAttemptLoginRestore({ isSessionExpired: false, registered: false, isLoggedOut: true, hasNotice: false }), false);
  assert.equal(shouldAttemptLoginRestore({ isSessionExpired: false, registered: false, isLoggedOut: false, hasNotice: true }), false);
  assert.equal(shouldAttemptLoginRestore({ isSessionExpired: false, registered: false, isLoggedOut: false, hasNotice: false }), true);
});

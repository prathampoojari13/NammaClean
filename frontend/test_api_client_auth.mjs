import test from 'node:test';
import assert from 'node:assert/strict';
import { ApiClient, TOKEN_STORAGE_KEY } from './src/api/client.ts';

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
const originalLocalStorage = globalThis.localStorage;
const mockStorage = new MockStorage();
globalThis.localStorage = mockStorage;

test('1. No token attached when localStorage has no stored token', () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');

  assert.equal(client.getToken(), null);
  const headers = client.getHeaders();
  assert.equal(headers.get('Authorization'), null);
  assert.equal(headers.get('Content-Type'), 'application/json');
});

test('2. Stored token is automatically recovered after a simulated page refresh', () => {
  mockStorage.clear();
  const testToken = 'simulated-refreshed-citizen-jwt-token';
  mockStorage.setItem(TOKEN_STORAGE_KEY, testToken);

  // Instantiate new client instance (simulates fresh module/page load)
  const client = new ApiClient('http://localhost:8000/api/v1');

  assert.equal(client.getToken(), testToken);
  const headers = client.getHeaders();
  assert.equal(headers.get('Authorization'), `Bearer ${testToken}`);
});

test('3. Replaced token updates immediately without stale cached token', () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'initial-token-123');

  const client = new ApiClient('http://localhost:8000/api/v1');
  assert.equal(client.getHeaders().get('Authorization'), 'Bearer initial-token-123');

  // Token is replaced in storage (e.g. login switch or refreshed token)
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'new-token-456');
  assert.equal(client.getHeaders().get('Authorization'), 'Bearer new-token-456');
});

test('4. Removed token clears authorization header without retaining stale credentials', () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'logout-test-token');

  const client = new ApiClient('http://localhost:8000/api/v1');
  assert.equal(client.getHeaders().get('Authorization'), 'Bearer logout-test-token');

  // User logs out (token removed from storage)
  mockStorage.removeItem(TOKEN_STORAGE_KEY);
  assert.equal(client.getToken(), null);
  assert.equal(client.getHeaders().get('Authorization'), null);

  // Explicit setToken(null) also clears
  client.setToken('manual-token');
  assert.equal(client.getHeaders().get('Authorization'), 'Bearer manual-token');
  client.setToken(null);
  assert.equal(client.getHeaders().get('Authorization'), null);
});

test('5. FormData request preserves boundary without forcing application/json', () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'valid-token');
  const client = new ApiClient('http://localhost:8000/api/v1');

  const formData = new FormData();
  formData.append('file', 'test-content');

  const headers = client.getHeaders({}, formData);
  assert.equal(headers.has('Content-Type'), false, 'Content-Type must not be forced on FormData');
  assert.equal(headers.get('Authorization'), 'Bearer valid-token', 'Bearer token must still attach');
});

test('6. Standard JSON request sets Content-Type: application/json', () => {
  const client = new ApiClient('http://localhost:8000/api/v1');
  const headers = client.getHeaders({}, JSON.stringify({ description: 'test' }));

  assert.equal(headers.get('Content-Type'), 'application/json');
});

test('7. Logging into Worker does not overwrite Official portal token (Session Isolation)', () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');

  // Step 1: Official user logs in
  client.setToken('official-jwt-token-bbmp', 'MUNICIPAL_ADMIN');
  assert.equal(mockStorage.getItem('nammaclean.official_token'), 'official-jwt-token-bbmp');

  // Step 2: Worker user logs in concurrently in another portal/tab
  client.setToken('worker-jwt-token-pratik', 'SANITATION_WORKER');
  assert.equal(mockStorage.getItem('nammaclean.worker_token'), 'worker-jwt-token-pratik');

  // Step 3: Official token remains intact in storage and has NOT been corrupted
  assert.equal(mockStorage.getItem('nammaclean.official_token'), 'official-jwt-token-bbmp');

  // Step 4: Token for official roles resolves official token
  const officialToken = client.getTokenForAllowedRoles(['WARD_SUPERVISOR', 'MUNICIPAL_ADMIN']);
  assert.equal(officialToken, 'official-jwt-token-bbmp');

  // Step 5: Token for worker roles resolves worker token
  const workerToken = client.getTokenForAllowedRoles(['SANITATION_WORKER']);
  assert.equal(workerToken, 'worker-jwt-token-pratik');
});

test('8. Portal-scoped logout clears only target portal token', async () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');

  client.setToken('official-jwt-token-bbmp', 'official');
  client.setToken('worker-jwt-token-pratik', 'worker');

  // Worker logs out
  await client.logout('worker');
  assert.equal(mockStorage.getItem('nammaclean.worker_token'), null);
  // Official session is preserved
  assert.equal(mockStorage.getItem('nammaclean.official_token'), 'official-jwt-token-bbmp');
});

test('9. Prevent cross-portal token fallback: Official route cannot resolve Worker-only token', () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');

  // User logs in ONLY as worker
  client.setToken('worker-jwt-token-pratik', 'SANITATION_WORKER');
  assert.equal(mockStorage.getItem('nammaclean.worker_token'), 'worker-jwt-token-pratik');
  assert.equal(mockStorage.getItem('nammaclean.official_token'), null);

  // Official route checks for official token
  const officialToken = client.getTokenForAllowedRoles(['WARD_SUPERVISOR', 'MUNICIPAL_ADMIN']);
  // MUST NOT fall back to the worker token
  assert.equal(officialToken, null);

  // Worker route checks for worker token - MUST succeed
  const workerToken = client.getTokenForAllowedRoles(['SANITATION_WORKER']);
  assert.equal(workerToken, 'worker-jwt-token-pratik');
});

test('10. Request timeout aborts stalled fetch and throws 408 ApiError instead of hanging', async () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');
  const originalFetch = globalThis.fetch;

  globalThis.fetch = (_url, options) =>
    new Promise((_resolve, reject) => {
      options.signal.addEventListener('abort', () => {
        const err = new Error('The operation was aborted');
        err.name = 'AbortError';
        reject(err);
      });
    });

  try {
    await assert.rejects(
      () => client.request('/auth/login', { method: 'POST', timeoutMs: 20 }),
      (err) => err.status === 408 && /timed out/i.test(err.detail),
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('11. In-memory verified user cache is scoped by token and cleared on logout/token clear', async () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');
  const sampleUser = {
    id: 'u-1',
    email: 'citizen@example.com',
    role: 'CITIZEN',
    status: 'ACTIVE',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };

  client.setToken('token-1', 'CITIZEN');
  client.setCachedUser('token-1', sampleUser);
  assert.deepEqual(client.getCachedUser('token-1'), sampleUser);
  assert.equal(client.getCachedUser('token-2'), null);

  await client.logout('citizen');
  assert.equal(client.getCachedUser('token-1'), null);
});

test('12. Caller-provided AbortSignal cancellation preserves AbortError without reporting 408 timeout', async () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');
  const originalFetch = globalThis.fetch;
  const callerController = new AbortController();

  globalThis.fetch = (_url, options) =>
    new Promise((_resolve, reject) => {
      options.signal.addEventListener('abort', () => {
        const err = new Error('Aborted by caller');
        err.name = 'AbortError';
        reject(err);
      });
    });

  try {
    const reqPromise = client.get('/users/me', { signal: callerController.signal });
    callerController.abort();
    await assert.rejects(
      () => reqPromise,
      (err) => err instanceof Error && err.name === 'AbortError',
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('13. Network/CORS fetch failure produces distinguishable message without masking 401 errors', async () => {
  mockStorage.clear();
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;

  globalThis.fetch = () => Promise.reject(new TypeError('Failed to fetch'));

  try {
    const prodClient = new ApiClient('https://nammaclean-backend.onrender.com/api/v1');
    await assert.rejects(
      () => prodClient.post('/auth/login', { email: 'a@b.com', password: 'pw' }),
      (err) => err.status === 0 && /network error or blocked CORS/i.test(err.detail),
    );

    globalThis.window = { location: { protocol: 'https:', pathname: '/login' }, dispatchEvent: () => true };
    const misconfiguredClient = new ApiClient('http://localhost:8000/api/v1');
    await assert.rejects(
      () => misconfiguredClient.post('/auth/login', { email: 'a@b.com', password: 'pw' }),
      (err) => err.status === 0 && /VITE_API_BASE_URL/i.test(err.detail),
    );

    globalThis.fetch = async () => ({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Invalid email or password.' }),
    });
    await assert.rejects(
      () => prodClient.post('/auth/login', { email: 'a@b.com', password: 'wrong' }),
      (err) => err.status === 401 && err.detail === 'Invalid email or password.',
    );
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('14. Expired access token triggers single-flight refresh and retries concurrent requests once', async () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'expired-jwt');
  const client = new ApiClient('/api/v1');
  const originalFetch = globalThis.fetch;

  let refreshCalls = 0;
  let reportsCalls = 0;
  let usersMeCalls = 0;

  globalThis.fetch = async (url, options = {}) => {
    const authHeader = options.headers instanceof Headers ? options.headers.get('Authorization') : null;
    if (url === '/api/v1/auth/refresh') {
      refreshCalls += 1;
      assert.equal(options.credentials, 'include');
      assert.equal(options.headers['X-Requested-With'], 'XMLHttpRequest');
      await new Promise((r) => setTimeout(r, 15));
      return {
        ok: true,
        status: 200,
        json: async () => ({
          access_token: 'fresh-jwt',
          token_type: 'bearer',
          user: { id: 'u1', email: 'c@example.com', role: 'CITIZEN' },
        }),
      };
    }
    if (url === '/api/v1/reports/me') {
      reportsCalls += 1;
      if (authHeader === 'Bearer expired-jwt') {
        return { ok: false, status: 401, json: async () => ({ detail: 'Expired' }) };
      }
      return { ok: true, status: 200, json: async () => [{ id: 'r1' }] };
    }
    if (url === '/api/v1/users/me') {
      usersMeCalls += 1;
      if (authHeader === 'Bearer expired-jwt') {
        return { ok: false, status: 401, json: async () => ({ detail: 'Expired' }) };
      }
      return { ok: true, status: 200, json: async () => ({ id: 'u1', role: 'CITIZEN' }) };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  try {
    const [reports, me] = await Promise.all([
      client.get('/reports/me'),
      client.get('/users/me'),
    ]);
    assert.deepEqual(reports, [{ id: 'r1' }]);
    assert.equal(me.role, 'CITIZEN');
    assert.equal(refreshCalls, 1, 'Concurrent 401s must share one refresh request');
    assert.equal(reportsCalls, 2);
    assert.equal(usersMeCalls, 2);
    assert.equal(client.getToken(), 'fresh-jwt');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('15. Failed refresh aborts without infinite retry loop and rejects request', async () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'expired-jwt');
  const client = new ApiClient('/api/v1');
  const originalFetch = globalThis.fetch;

  let refreshCalls = 0;
  let dataCalls = 0;

  globalThis.fetch = async (url) => {
    if (url === '/api/v1/auth/refresh') {
      refreshCalls += 1;
      return { ok: false, status: 401, json: async () => ({ detail: 'Invalid session' }) };
    }
    dataCalls += 1;
    return { ok: false, status: 401, json: async () => ({ detail: 'Unauthorized' }) };
  };

  try {
    await assert.rejects(() => client.get('/reports/me'), (err) => err.status === 401);
    assert.equal(refreshCalls, 1);
    assert.equal(dataCalls, 1, 'Must not retry when refresh fails');
    assert.equal(client.getToken(), null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('16. Auth endpoints never trigger recursive refresh on 401 and malformed refresh responses are rejected', async () => {
  mockStorage.clear();
  mockStorage.setItem(TOKEN_STORAGE_KEY, 'some-jwt');
  const client = new ApiClient('/api/v1');
  const originalFetch = globalThis.fetch;

  let refreshCalls = 0;
  globalThis.fetch = async (url) => {
    if (url === '/api/v1/auth/refresh') {
      refreshCalls += 1;
      return { ok: true, status: 200, json: async () => ({ access_token: '', user: null }) };
    }
    return { ok: false, status: 401, json: async () => ({ detail: 'Unauthorized' }) };
  };

  try {
    await assert.rejects(() => client.post('/auth/login', { email: 'a@b.com', password: 'pw' }), (err) => err.status === 401);
    assert.equal(refreshCalls, 0);

    const malformed = await client.refreshAccessToken();
    assert.equal(malformed, null);
    assert.equal(client.getToken(), null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('17. Logout sends POST /auth/logout with credentials and CSRF header, and clears local state even on network failure', async () => {
  mockStorage.clear();
  const client = new ApiClient('/api/v1');
  client.setToken('citizen-jwt', 'CITIZEN');
  client.setToken('official-jwt', 'MUNICIPAL_ADMIN');
  const originalFetch = globalThis.fetch;

  let logoutCalled = false;
  globalThis.fetch = async (url, options = {}) => {
    if (url === '/api/v1/auth/logout') {
      logoutCalled = true;
      assert.equal(options.credentials, 'include');
      assert.equal(options.headers['X-Requested-With'], 'XMLHttpRequest');
      throw new TypeError('Network unavailable');
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  try {
    await client.logout('citizen');
    assert.equal(logoutCalled, true);
    assert.equal(mockStorage.getItem('nammaclean.citizen_token'), null);
    assert.equal(mockStorage.getItem('nammaclean.official_token'), 'official-jwt');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('18. postFormDirect uses direct Render base URL without credentials include and keeps Bearer token', async () => {
  mockStorage.clear();
  const client = new ApiClient('/api/v1', 'https://nammaclean-backend.onrender.com/api/v1');
  client.setToken('citizen-jwt', 'CITIZEN');
  const originalFetch = globalThis.fetch;

  let requestedUrl = '';
  let requestedCredentials = undefined;
  let requestedAuth = null;

  globalThis.fetch = async (url, options = {}) => {
    requestedUrl = url;
    requestedCredentials = options.credentials;
    requestedAuth = options.headers instanceof Headers ? options.headers.get('Authorization') : null;
    return { ok: true, status: 201, json: async () => ({ id: 'ev-1' }) };
  };

  try {
    const fd = new FormData();
    fd.append('file', 'bytes');
    const res = await client.postFormDirect('/reports/r1/evidence', fd);
    assert.equal(res.id, 'ev-1');
    assert.equal(requestedUrl, 'https://nammaclean-backend.onrender.com/api/v1/reports/r1/evidence');
    assert.equal(requestedCredentials, undefined);
    assert.equal(requestedAuth, 'Bearer citizen-jwt');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('19. Successful logout clears local state and subsequent refresh does not restore session', async () => {
  mockStorage.clear();
  const client = new ApiClient('/api/v1');
  client.setToken('citizen-jwt', 'CITIZEN');
  const originalFetch = globalThis.fetch;

  let cookieCleared = false;
  let logoutCalls = 0;

  globalThis.fetch = async (url, options = {}) => {
    if (url === '/api/v1/auth/logout') {
      logoutCalls += 1;
      assert.equal(options.method, 'POST');
      assert.equal(options.credentials, 'include');
      assert.equal(options.headers['X-Requested-With'], 'XMLHttpRequest');
      cookieCleared = true;
      return { ok: true, status: 200, json: async () => ({ message: 'Logged out successfully.' }) };
    }
    if (url === '/api/v1/auth/refresh') {
      return {
        ok: false,
        status: cookieCleared ? 401 : 200,
        json: async () => ({ detail: 'Invalid or expired session.' }),
      };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  try {
    await client.logout('citizen');
    assert.equal(logoutCalls, 1);
    assert.equal(client.getToken(), null);
    assert.equal(mockStorage.getItem(TOKEN_STORAGE_KEY), null);
    assert.equal(mockStorage.getItem('nammaclean.citizen_token'), null);

    // Simulated reload after logout: refresh returns 401 and does not restore
    const restored = await client.refreshAccessToken();
    assert.equal(restored, null);
    assert.equal(client.getToken(), null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

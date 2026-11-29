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

test('8. Portal-scoped logout clears only target portal token', () => {
  mockStorage.clear();
  const client = new ApiClient('http://localhost:8000/api/v1');

  client.setToken('official-jwt-token-bbmp', 'official');
  client.setToken('worker-jwt-token-pratik', 'worker');

  // Worker logs out
  client.logout('worker');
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

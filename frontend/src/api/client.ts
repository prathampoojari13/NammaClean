import type { ApiError, User } from '../types/index.ts';

export const DEFAULT_REQUEST_TIMEOUT_MS = 45000;

/**
 * NammaClean API Client
 * Configured with environment-based base URL targeting FastAPI backend.
 */
const API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_BASE_URL) ||
  'http://localhost:8000/api/v1';

export const DIRECT_API_BASE_URL =
  (typeof import.meta !== 'undefined' && import.meta.env?.VITE_DIRECT_API_BASE_URL) ||
  API_BASE_URL;

export const TOKEN_STORAGE_KEY = 'nammaclean.access_token';
export const OFFICIAL_TOKEN_KEY = 'nammaclean.official_token';
export const WORKER_TOKEN_KEY = 'nammaclean.worker_token';
export const DRIVER_TOKEN_KEY = 'nammaclean.driver_token';
export const CITIZEN_TOKEN_KEY = 'nammaclean.citizen_token';

export type PortalScope = 'official' | 'worker' | 'driver' | 'citizen';

export const getStorageKeyForScope = (scope: PortalScope): string => {
  switch (scope) {
    case 'official':
      return OFFICIAL_TOKEN_KEY;
    case 'worker':
      return WORKER_TOKEN_KEY;
    case 'driver':
      return DRIVER_TOKEN_KEY;
    case 'citizen':
      return CITIZEN_TOKEN_KEY;
    default:
      return TOKEN_STORAGE_KEY;
  }
};

export const getScopeForRole = (role: string): PortalScope => {
  switch (role) {
    case 'MUNICIPAL_ADMIN':
    case 'WARD_SUPERVISOR':
      return 'official';
    case 'SANITATION_WORKER':
      return 'worker';
    case 'DRIVER':
      return 'driver';
    case 'CITIZEN':
    default:
      return 'citizen';
  }
};

export const getScopeForPath = (path: string): PortalScope | null => {
  if (path.startsWith('/supervisor') || path.startsWith('/admin') || path.startsWith('/login/official')) {
    return 'official';
  }
  if (path.startsWith('/worker')) {
    return 'worker';
  }
  if (path.startsWith('/driver')) {
    return 'driver';
  }
  if (path.startsWith('/citizen')) {
    return 'citizen';
  }
  return null;
};

const getStorage = (): Storage | null => {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage;
    }
    if (typeof localStorage !== 'undefined') {
      return localStorage;
    }
  } catch {
    return null;
  }
  return null;
};

const isNonRefreshableAuthEndpoint = (endpoint: string): boolean => {
  const pathOnly = endpoint.split('?')[0];
  return (
    pathOnly === '/auth/login' ||
    pathOnly === '/auth/register' ||
    pathOnly === '/auth/refresh' ||
    pathOnly === '/auth/logout'
  );
};

export class ApiClient {
  private baseUrl: string;
  private directBaseUrl: string;
  private token: string | null = null;
  private verifiedUserCache: Map<string, User> = new Map();
  private refreshPromise: Promise<string | null> | null = null;

  constructor(
    baseUrl: string = API_BASE_URL,
    directBaseUrl: string = DIRECT_API_BASE_URL
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.directBaseUrl = directBaseUrl.replace(/\/$/, '');
  }

  getDirectBaseUrl(): string {
    return this.directBaseUrl;
  }

  setCachedUser(token: string, user: User): void {
    if (token && user) {
      this.verifiedUserCache.set(token, user);
    }
  }

  getCachedUser(token: string | null): User | null {
    if (!token) return null;
    return this.verifiedUserCache.get(token) ?? null;
  }

  clearCachedUsers(): void {
    this.verifiedUserCache.clear();
  }

  setToken(token: string | null, roleOrScope?: string): void {
    this.token = token;
    if (!token) {
      this.clearCachedUsers();
    }
    const storage = getStorage();
    if (storage) {
      try {
        if (token) {
          storage.setItem(TOKEN_STORAGE_KEY, token);

          // Infer scope if provided or from window location
          let scope: PortalScope | null = null;
          if (roleOrScope) {
            scope = ['official', 'worker', 'driver', 'citizen'].includes(roleOrScope)
              ? (roleOrScope as PortalScope)
              : getScopeForRole(roleOrScope);
          } else if (typeof window !== 'undefined' && window.location?.pathname) {
            scope = getScopeForPath(window.location.pathname);
          }

          if (scope) {
            storage.setItem(getStorageKeyForScope(scope), token);
          }
        } else {
          this.clearCachedUsers();
          storage.removeItem(TOKEN_STORAGE_KEY);
          let scope: PortalScope | null = null;
          if (roleOrScope) {
            scope = ['official', 'worker', 'driver', 'citizen'].includes(roleOrScope)
              ? (roleOrScope as PortalScope)
              : getScopeForRole(roleOrScope);
          } else if (typeof window !== 'undefined' && window.location?.pathname) {
            scope = getScopeForPath(window.location.pathname);
          }
          if (scope) {
            storage.removeItem(getStorageKeyForScope(scope));
          }
        }
      } catch {
        // Ignore storage errors in restricted contexts
      }
    }
  }

  async logout(scope?: PortalScope): Promise<void> {
    const activeScope =
      scope ||
      (typeof window !== 'undefined' && window.location?.pathname
        ? getScopeForPath(window.location.pathname)
        : null);

    try {
      await fetch(`${this.baseUrl}/auth/logout`, {
        method: 'POST',
        credentials: 'include',
        keepalive: true,
        headers: {
          'Content-Type': 'application/json',
          'X-Requested-With': 'XMLHttpRequest',
        },
      });
    } catch {
      // Clear local session state even if backend revocation request fails
    } finally {
      this.setToken(null, activeScope || undefined);
      this.clearCachedUsers();
      const storage = getStorage();
      if (storage) {
        try {
          storage.removeItem('nammaclean.user_role');
          storage.removeItem('nammaclean.user_email');
          if (activeScope) {
            storage.removeItem(getStorageKeyForScope(activeScope));
          } else {
            storage.removeItem(OFFICIAL_TOKEN_KEY);
            storage.removeItem(WORKER_TOKEN_KEY);
            storage.removeItem(DRIVER_TOKEN_KEY);
            storage.removeItem(CITIZEN_TOKEN_KEY);
          }
        } catch {
          // Ignore storage errors in restricted contexts
        }
      }
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('nammaclean:logout', { detail: { scope: activeScope } }));
      }
    }
  }

  async refreshAccessToken(): Promise<string | null> {
    if (this.refreshPromise) {
      return this.refreshPromise;
    }

    this.refreshPromise = (async () => {
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      const timeoutId = controller
        ? setTimeout(() => controller.abort(), DEFAULT_REQUEST_TIMEOUT_MS)
        : undefined;

      try {
        const response = await fetch(`${this.baseUrl}/auth/refresh`, {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-Requested-With': 'XMLHttpRequest',
          },
          signal: controller ? controller.signal : undefined,
        });

        if (!response.ok) {
          if (response.status === 401 || response.status === 403) {
            this.setToken(null);
            const storage = getStorage();
            if (storage) {
              try {
                storage.removeItem('nammaclean.user_role');
                storage.removeItem('nammaclean.user_email');
              } catch {
                // Ignore storage errors
              }
            }
          }
          return null;
        }

        const data = (await response.json()) as Partial<{
          access_token: unknown;
          user: User;
        }>;
        if (
          !data ||
          typeof data.access_token !== 'string' ||
          !data.access_token.trim() ||
          !data.user ||
          typeof data.user.role !== 'string'
        ) {
          this.setToken(null);
          return null;
        }

        this.setToken(data.access_token, data.user.role);
        this.setCachedUser(data.access_token, data.user);
        return data.access_token;
      } catch {
        return null;
      } finally {
        if (timeoutId !== undefined) {
          clearTimeout(timeoutId);
        }
      }
    })().finally(() => {
      this.refreshPromise = null;
    });

    return this.refreshPromise;
  }

  getToken(): string | null {
    const storage = getStorage();
    if (storage) {
      try {
        // 1. If running in a browser with a known portal path, check portal-scoped token first
        if (typeof window !== 'undefined' && window.location?.pathname) {
          const scope = getScopeForPath(window.location.pathname);
          if (scope) {
            const scopedToken = storage.getItem(getStorageKeyForScope(scope));
            if (scopedToken) {
              this.token = scopedToken;
              return scopedToken;
            }
          }
        }

        // 2. Fall back to standard token key or in-memory token
        const stored = storage.getItem(TOKEN_STORAGE_KEY);
        if (stored) {
          this.token = stored;
          return stored;
        } else if (this.token) {
          // Stored token was removed; do not retain stale in-memory token
          this.token = null;
          return null;
        }
      } catch {
        // Fallback to in-memory token if storage is restricted
      }
    }
    return this.token;
  }

  getTokenForAllowedRoles(allowedRoles: string[]): string | null {
    const storage = getStorage();
    if (!storage) return this.getToken();
    try {
      for (const role of allowedRoles) {
        const scope = getScopeForRole(role);
        const scopedKey = getStorageKeyForScope(scope);
        const scopedToken = storage.getItem(scopedKey);
        if (scopedToken) {
          return scopedToken;
        }
      }
    } catch {
      // Fallback
    }
    return null;
  }

  getHeaders(extraHeaders: HeadersInit = {}, body?: BodyInit | null): Headers {
    const headers = new Headers(extraHeaders);
    const isFormData = typeof FormData !== 'undefined' && body instanceof FormData;
    if (!headers.has('Content-Type') && !isFormData) {
      headers.set('Content-Type', 'application/json');
    }
    const activeToken = this.getToken();
    if (activeToken && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${activeToken}`);
    }
    return headers;
  }

  async request<T>(
    endpoint: string,
    options: RequestInit & { timeoutMs?: number; _retried?: boolean; _useDirectBase?: boolean } = {},
  ): Promise<T> {
    const cleanEndpoint = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
    const targetBase = options._useDirectBase ? this.directBaseUrl : this.baseUrl;
    const url = `${targetBase}${cleanEndpoint}`;
    const {
      timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
      signal: externalSignal,
      _retried = false,
      _useDirectBase = false,
      ...fetchOptions
    } = options;

    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    let timedOut = false;
    let timeoutId: ReturnType<typeof setTimeout> | undefined;

    if (controller && timeoutMs > 0) {
      timeoutId = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, timeoutMs);
    }

    const onExternalAbort = () => {
      controller?.abort();
    };
    if (externalSignal && controller) {
      if (externalSignal.aborted) {
        controller.abort();
      } else {
        externalSignal.addEventListener('abort', onExternalAbort, { once: true });
      }
    }

    const headers = this.getHeaders(fetchOptions.headers || {}, fetchOptions.body);
    const hadBearerToken = headers.has('Authorization');
    const isAuthEndpoint = isNonRefreshableAuthEndpoint(cleanEndpoint);

    const config: RequestInit = {
      ...fetchOptions,
      headers,
      signal: controller ? controller.signal : externalSignal,
      credentials:
        fetchOptions.credentials ??
        (!_useDirectBase && isAuthEndpoint ? 'include' : undefined),
    };

    try {
      const response = await fetch(url, config);

      if (!response.ok) {
        if (response.status === 401) {
          if (!_retried && !isAuthEndpoint && hadBearerToken) {
            const refreshedToken = await this.refreshAccessToken();
            if (refreshedToken) {
              return this.request<T>(endpoint, {
                ...options,
                _retried: true,
              });
            }
          }

          // Automatic 401 interception: clear invalid / expired tokens
          this.setToken(null);
          const storage = getStorage();
          if (storage) {
            try {
              storage.removeItem('nammaclean.user_role');
              storage.removeItem('nammaclean.user_email');
            } catch {
              // Ignore storage errors in restricted contexts
            }
          }
          if (typeof window !== 'undefined' && !isAuthEndpoint) {
            window.dispatchEvent(new CustomEvent('nammaclean:unauthorized'));
          }
        }
        let errorData: ApiError;
        try {
          errorData = await response.json();
        } catch {
          errorData = { detail: response.statusText || 'Unknown network error' };
        }
        errorData.status = response.status;
        throw errorData;
      }

      // Handle 204 No Content
      if (response.status === 204) {
        return {} as T;
      }

      return (await response.json()) as T;
    } catch (err: unknown) {
      if (timedOut) {
        throw {
          detail: 'Request timed out. The server may be waking up or unreachable — please try again.',
          status: 408,
        } as ApiError;
      }
      if (externalSignal?.aborted || (err instanceof Error && err.name === 'AbortError')) {
        throw err;
      }
      if ((err as ApiError).detail) {
        throw err;
      }
      const isHostedHttps =
        typeof window !== 'undefined' && window.location?.protocol === 'https:';
      const pointsToLocalhost =
        this.baseUrl.startsWith('http://localhost') ||
        this.baseUrl.startsWith('http://127.0.0.1');
      if (isHostedHttps && pointsToLocalhost) {
        throw {
          detail:
            'Unable to reach the backend API: this hosted build is missing VITE_API_BASE_URL and is targeting localhost.',
          status: 0,
        } as ApiError;
      }
      throw {
        detail:
          'Unable to reach the NammaClean server due to a network error or blocked CORS origin. Please try again shortly.',
        status: 0,
      } as ApiError;
    } finally {
      if (timeoutId !== undefined) {
        clearTimeout(timeoutId);
      }
      if (externalSignal) {
        externalSignal.removeEventListener('abort', onExternalAbort);
      }
    }
  }

  get<T>(endpoint: string, optionsOrHeaders?: RequestInit | HeadersInit): Promise<T> {
    if (optionsOrHeaders && ('headers' in optionsOrHeaders || 'signal' in optionsOrHeaders || 'cache' in optionsOrHeaders)) {
      return this.request<T>(endpoint, { method: 'GET', ...(optionsOrHeaders as RequestInit) });
    }
    return this.request<T>(endpoint, { method: 'GET', headers: optionsOrHeaders as HeadersInit });
  }

  post<T>(endpoint: string, data?: unknown, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'POST',
      body: data !== undefined ? JSON.stringify(data) : undefined,
      headers,
    });
  }

  postForm<T>(endpoint: string, formData: FormData, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'POST',
      body: formData,
      headers,
    });
  }

  postFormDirect<T>(endpoint: string, formData: FormData, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'POST',
      body: formData,
      headers,
      _useDirectBase: true,
    });
  }

  put<T>(endpoint: string, data?: unknown, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'PUT',
      body: data !== undefined ? JSON.stringify(data) : undefined,
      headers,
    });
  }

  patch<T>(endpoint: string, data?: unknown, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, {
      method: 'PATCH',
      body: data !== undefined ? JSON.stringify(data) : undefined,
      headers,
    });
  }

  delete<T>(endpoint: string, headers?: HeadersInit): Promise<T> {
    return this.request<T>(endpoint, { method: 'DELETE', headers });
  }
}

export const apiClient = new ApiClient();

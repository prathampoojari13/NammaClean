export const DEFAULT_OSRM_BASE_URL = 'https://router.project-osrm.org';

function isValidCoord(lat: unknown, lon: unknown): lat is number {
  return (
    typeof lat === 'number' &&
    typeof lon === 'number' &&
    Number.isFinite(lat) &&
    Number.isFinite(lon) &&
    lat >= -90 &&
    lat <= 90 &&
    lon >= -180 &&
    lon <= 180
  );
}

function geoJsonCoordsToLatLngs(coords: [number, number][]): [number, number][] {
  return coords
    .filter((pt) => Array.isArray(pt) && pt.length >= 2 && isValidCoord(pt[1], pt[0]))
    .map((pt) => [pt[1], pt[0]]);
}

export interface RoadRouteSuccess {
  status: 'ok';
  coordinatesLatLng: [number, number][];
  distanceMeters: number;
  durationSeconds: number;
}

export interface RoadRouteFailure {
  status: 'unavailable' | 'error' | 'rate_limited' | 'invalid_coordinates' | 'aborted';
  message: string;
}

export type RoadRouteResult = RoadRouteSuccess | RoadRouteFailure;

export function resolveOsrmBaseUrl(configuredUrl?: string | null): string {
  const trimmed = (configuredUrl ?? '').trim();
  if (!trimmed) return DEFAULT_OSRM_BASE_URL;
  return trimmed.replace(/\/+$/, '');
}

export function formatTravelDuration(seconds: number): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) {
    return '—';
  }
  if (seconds < 60) {
    return '< 1 min';
  }
  const totalMinutes = Math.round(seconds / 60);
  if (totalMinutes < 60) {
    return `${totalMinutes} min`;
  }
  const hours = Math.floor(totalMinutes / 60);
  const mins = totalMinutes % 60;
  return mins === 0 ? `${hours} hr` : `${hours} hr ${mins} min`;
}

export function buildOsrmDrivingUrl(params: {
  fromLat: number;
  fromLon: number;
  toLat: number;
  toLon: number;
  baseUrl?: string | null;
}): string {
  const base = resolveOsrmBaseUrl(params.baseUrl);
  return `${base}/route/v1/driving/${params.fromLon},${params.fromLat};${params.toLon},${params.toLat}?overview=full&geometries=geojson`;
}

export function parseOsrmRouteResponse(payload: unknown): RoadRouteResult {
  if (!payload || typeof payload !== 'object') {
    return {
      status: 'unavailable',
      message: 'Routing service returned an empty or malformed response.',
    };
  }

  const record = payload as Record<string, unknown>;
  if (record.code !== 'Ok') {
    return {
      status: 'unavailable',
      message: 'No driving route found between your location and this vehicle.',
    };
  }

  const routes = Array.isArray(record.routes) ? record.routes : [];
  if (routes.length === 0 || !routes[0] || typeof routes[0] !== 'object') {
    return {
      status: 'unavailable',
      message: 'No driving route returned by the routing service.',
    };
  }

  const primary = routes[0] as Record<string, unknown>;
  const geometry = primary.geometry as Record<string, unknown> | undefined;
  const rawCoords =
    geometry && geometry.type === 'LineString' && Array.isArray(geometry.coordinates)
      ? (geometry.coordinates as [number, number][])
      : [];

  const coordinatesLatLng = geoJsonCoordsToLatLngs(rawCoords);
  if (coordinatesLatLng.length < 2) {
    return {
      status: 'unavailable',
      message: 'Routing service returned incomplete road geometry.',
    };
  }

  const distance = primary.distance;
  const duration = primary.duration;
  if (
    typeof distance !== 'number' ||
    !Number.isFinite(distance) ||
    distance < 0 ||
    typeof duration !== 'number' ||
    !Number.isFinite(duration) ||
    duration < 0
  ) {
    return {
      status: 'unavailable',
      message: 'Routing service returned incomplete distance or duration metrics.',
    };
  }

  return {
    status: 'ok',
    coordinatesLatLng,
    distanceMeters: distance,
    durationSeconds: duration,
  };
}

export async function fetchRoadRoute(params: {
  fromLat: number;
  fromLon: number;
  toLat: number;
  toLon: number;
  baseUrl?: string | null;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<RoadRouteResult> {
  if (
    !isValidCoord(params.fromLat, params.fromLon) ||
    !isValidCoord(params.toLat, params.toLon)
  ) {
    return {
      status: 'invalid_coordinates',
      message: 'Valid user and vehicle coordinates are required for road routing.',
    };
  }

  const fetchFn = params.fetchImpl ?? fetch;
  const envUrl =
    params.baseUrl !== undefined
      ? params.baseUrl
      : (import.meta as { env?: Record<string, string | undefined> })?.env?.VITE_OSRM_BASE_URL;
  const url = buildOsrmDrivingUrl({
    fromLat: params.fromLat,
    fromLon: params.fromLon,
    toLat: params.toLat,
    toLon: params.toLon,
    baseUrl: envUrl,
  });

  try {
    const response = await fetchFn(url, {
      method: 'GET',
      signal: params.signal,
    });

    if (response.status === 429) {
      return {
        status: 'rate_limited',
        message: 'Routing service is temporarily rate-limited. Straight-line distance is shown.',
      };
    }

    if (!response.ok) {
      return {
        status: 'error',
        message: `Road routing service returned HTTP ${response.status}. Straight-line distance is shown.`,
      };
    }

    const data: unknown = await response.json();
    return parseOsrmRouteResponse(data);
  } catch (err: unknown) {
    if (err instanceof Error && err.name === 'AbortError') {
      return {
        status: 'aborted',
        message: 'Road route request cancelled.',
      };
    }
    return {
      status: 'error',
      message: 'Unable to reach road routing service. Straight-line distance is shown.',
    };
  }
}

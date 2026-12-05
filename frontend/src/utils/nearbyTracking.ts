import type { NearbyVehicleItem, PublicVehicle } from '../types/index.ts';

export const DEFAULT_NEARBY_RADIUS_M = 2000;
export const INACCURATE_GPS_THRESHOLD_M = 1000;

export function isValidWgs84Coordinate(lat: unknown, lon: unknown): boolean {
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

export function formatDistanceMeters(meters: number): string {
  if (!Number.isFinite(meters) || meters < 0) return '—';
  if (meters < 1000) return `${Math.round(meters)} m`;
  return `${(meters / 1000).toFixed(2)} km`;
}

export function haversineDistanceMeters(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number
): number {
  const r = 6371000;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) ** 2;
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return Math.round(r * c);
}

export function normalizeGeolocationError(err: { code?: number; message?: string }): string {
  switch (err.code) {
    case 1: // PERMISSION_DENIED
      return 'Location permission was denied. You can retry or click "Pick Location on Map" to choose a spot manually.';
    case 2: // POSITION_UNAVAILABLE
      return 'Your device could not determine a GPS position. Please check location services or pick a location on the map.';
    case 3: // TIMEOUT
      return 'Location detection timed out. Please retry or pick a location directly on the map.';
    default:
      return err.message || 'Unable to detect your location. You can pick a location on the map instead.';
  }
}

export function sortNearbyVehiclesByDistance<T extends { distance_m: number }>(vehicles: T[]): T[] {
  return [...vehicles].sort((a, b) => a.distance_m - b.distance_m);
}

/**
 * Converts GeoJSON [longitude, latitude] route coordinates to Leaflet [latitude, longitude] tuples.
 */
export function toLeafletRouteLatLngs(
  coords: [number, number][] | null | undefined
): [number, number][] {
  if (!Array.isArray(coords) || coords.length === 0) return [];
  return coords
    .filter((pt) => Array.isArray(pt) && pt.length >= 2 && isValidWgs84Coordinate(pt[1], pt[0]))
    .map((pt) => [pt[1], pt[0]]);
}

/**
 * Fallback helper when an unauthenticated visitor uses Find Nearby Vehicles
 * against already-loaded public map vehicles.
 */
export function buildPublicFallbackNearbyVehicles(
  citizenLat: number,
  citizenLon: number,
  radiusM: number,
  publicVehicles: PublicVehicle[]
): NearbyVehicleItem[] {
  const results: NearbyVehicleItem[] = [];
  for (const v of publicVehicles) {
    if (!v.is_fresh || !isValidWgs84Coordinate(v.latitude, v.longitude)) continue;
    if (v.status === 'MAINTENANCE' || v.status === 'OFFLINE') continue;
    const dist = haversineDistanceMeters(citizenLat, citizenLon, v.latitude!, v.longitude!);
    if (dist <= radiusM) {
      results.push({
        vehicle_id: v.id,
        vehicle_label: `BBMP ${v.vehicle_type.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())}`,
        vehicle_type: v.vehicle_type,
        latitude: v.latitude!,
        longitude: v.longitude!,
        distance_m: dist,
        gps_updated_at: v.last_seen_at || new Date().toISOString(),
        gps_status: v.is_fresh ? 'LIVE' : 'STALE',
        is_simulated: v.is_simulated,
        duty_status: v.status,
        ward_id: null,
        ward_name: null,
        assigned_route_id: null,
        route_name: null,
        route_code: null,
        route_coordinates: null,
        route_stops: [],
        route_assignment_source: 'NONE',
        ward_routes: [],
        next_stop: null,
        eta_minutes: null,
      });
    }
  }
  return sortNearbyVehiclesByDistance(results);
}

/**
 * Synchronizes a currently selected nearby vehicle against the latest API/fallback list.
 * Never overwrites a fresher GPS timestamp with an older one, and explicitly signals
 * when the selected vehicle is no longer present in the latest results.
 */
export function synchronizeSelectedNearbyVehicle(
  current: NearbyVehicleItem | null,
  latestList: NearbyVehicleItem[]
): { vehicle: NearbyVehicleItem | null; removed: boolean } {
  if (!current) {
    return { vehicle: null, removed: false };
  }
  const match = latestList.find((item) => item.vehicle_id === current.vehicle_id);
  if (!match) {
    return { vehicle: null, removed: true };
  }
  const currentTs = Date.parse(current.gps_updated_at);
  const matchTs = Date.parse(match.gps_updated_at);
  if (Number.isFinite(currentTs) && Number.isFinite(matchTs) && matchTs < currentTs) {
    return { vehicle: current, removed: false };
  }
  return { vehicle: match, removed: false };
}

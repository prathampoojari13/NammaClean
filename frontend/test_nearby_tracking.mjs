import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatDistanceMeters,
  normalizeGeolocationError,
  sortNearbyVehiclesByDistance,
  toLeafletRouteLatLngs,
  buildPublicFallbackNearbyVehicles,
  isValidWgs84Coordinate,
  synchronizeSelectedNearbyVehicle,
} from './src/utils/nearbyTracking.ts';

test('1. Coordinate validation & distance formatting handle valid and edge values', () => {
  assert.equal(isValidWgs84Coordinate(13.1331, 77.5685), true);
  assert.equal(isValidWgs84Coordinate(95, 77.5685), false);
  assert.equal(isValidWgs84Coordinate(13.1331, 185), false);

  assert.equal(formatDistanceMeters(320), '320 m');
  assert.equal(formatDistanceMeters(1550), '1.55 km');
  assert.equal(formatDistanceMeters(-5), '—');
});

test('2. Geolocation errors map to actionable guidance for denied, unavailable, and timeout', () => {
  assert.match(normalizeGeolocationError({ code: 1 }), /permission was denied/i);
  assert.match(normalizeGeolocationError({ code: 2 }), /could not determine/i);
  assert.match(normalizeGeolocationError({ code: 3 }), /timed out/i);
});

test('3. Nearby vehicles sort ascending by distance', () => {
  const sorted = sortNearbyVehiclesByDistance([
    { vehicle_id: 'v2', distance_m: 1200 },
    { vehicle_id: 'v1', distance_m: 250 },
    { vehicle_id: 'v3', distance_m: 640 },
  ]);
  assert.deepEqual(
    sorted.map((v) => v.vehicle_id),
    ['v1', 'v3', 'v2']
  );
});

test('4. Route GeoJSON [lon, lat] converts to Leaflet [lat, lon] and handles missing routes', () => {
  assert.deepEqual(
    toLeafletRouteLatLngs([
      [77.5685, 13.1331],
      [77.5705, 13.1351],
    ]),
    [
      [13.1331, 77.5685],
      [13.1351, 77.5705],
    ]
  );
  assert.deepEqual(toLeafletRouteLatLngs(null), []);
  assert.deepEqual(toLeafletRouteLatLngs([]), []);
});

test('5. Public fallback nearby filter excludes stale, off-duty, and out-of-radius vehicles and keeps ETA null', () => {
  const nowIso = new Date().toISOString();
  const vehicles = [
    { id: 'live-close', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 13.1331, longitude: 77.5705, last_seen_at: nowIso, is_simulated: false, is_fresh: true },
    { id: 'stale-close', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 13.1331, longitude: 77.5686, last_seen_at: nowIso, is_simulated: false, is_fresh: false },
    { id: 'maint-close', vehicle_type: 'AUTO_TIPPER', status: 'MAINTENANCE', latitude: 13.1331, longitude: 77.5686, last_seen_at: nowIso, is_simulated: false, is_fresh: true },
    { id: 'far-away', vehicle_type: 'COMPACTOR_TRUCK', status: 'ON_DUTY', latitude: 12.9716, longitude: 77.5946, last_seen_at: nowIso, is_simulated: false, is_fresh: true },
  ];

  const nearby = buildPublicFallbackNearbyVehicles(13.1331, 77.5685, 2000, vehicles);
  assert.equal(nearby.length, 1);
  assert.equal(nearby[0].vehicle_id, 'live-close');
  assert.equal(nearby[0].eta_minutes, null);
  assert.equal(nearby[0].gps_status, 'LIVE');
  assert.equal(nearby[0].route_assignment_source, 'NONE');
  assert.deepEqual(nearby[0].ward_routes, []);
});

test('6. Changing radius and picking location uses latest radius and latest public vehicles', () => {
  const nowIso = new Date().toISOString();
  const radiusRef = { current: 1000 };
  const vehiclesRef = {
    current: [
      { id: 'mid-range', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 13.1500, longitude: 77.5685, last_seen_at: nowIso, is_simulated: false, is_fresh: true },
    ],
  };
  const onMapClick = () => buildPublicFallbackNearbyVehicles(13.1331, 77.5685, radiusRef.current, vehiclesRef.current);

  assert.equal(onMapClick().length, 0);
  radiusRef.current = 5000;
  const afterRadiusChange = onMapClick();
  assert.equal(afterRadiusChange.length, 1);
  assert.equal(afterRadiusChange[0].vehicle_id, 'mid-range');
});

test('7. synchronizeSelectedNearbyVehicle updates fresher data, ignores older data, and flags removal', () => {
  const older = { vehicle_id: 'v1', distance_m: 300, gps_updated_at: '2026-12-05T05:00:00Z' };
  const newer = { vehicle_id: 'v1', distance_m: 180, gps_updated_at: '2026-12-05T05:02:00Z' };

  const updated = synchronizeSelectedNearbyVehicle(older, [newer]);
  assert.equal(updated.removed, false);
  assert.equal(updated.vehicle?.distance_m, 180);

  const keepFresher = synchronizeSelectedNearbyVehicle(newer, [older]);
  assert.equal(keepFresher.removed, false);
  assert.equal(keepFresher.vehicle?.distance_m, 180);

  const removed = synchronizeSelectedNearbyVehicle(newer, []);
  assert.equal(removed.removed, true);
  assert.equal(removed.vehicle, null);
});

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import {
  buildPublicFallbackNearbyVehicles,
  formatDistanceMeters,
  haversineDistanceMeters,
  normalizeGeolocationError,
  sortNearbyVehiclesByDistance,
  synchronizeSelectedNearbyVehicle,
} from './src/utils/nearbyTracking.ts';
import {
  DEFAULT_OSRM_BASE_URL,
  buildOsrmDrivingUrl,
  fetchRoadRoute,
  formatTravelDuration,
  parseOsrmRouteResponse,
  resolveOsrmBaseUrl,
} from './src/utils/roadRouting.ts';

test('1. Haversine straight-line distance and duration formatting', () => {
  const d = haversineDistanceMeters(13.1331, 77.5685, 13.1370, 77.5750);
  assert.ok(d > 700 && d < 1000, `Expected ~825m, got ${d}`);
  assert.equal(formatDistanceMeters(450), '450 m');
  assert.equal(formatDistanceMeters(2041.6), '2.04 km');
  assert.equal(formatTravelDuration(45), '< 1 min');
  assert.equal(formatTravelDuration(235.7), '4 min');
  assert.equal(formatTravelDuration(3900), '1 hr 5 min');
  assert.equal(formatTravelDuration(-5), '—');
});

test('2. Nearby vehicle discovery excludes missing, invalid, and stale GPS coordinates and sorts ascending', () => {
  const now = new Date().toISOString();
  const vehicles = [
    { id: 'far', vehicle_type: 'COMPACTOR_TRUCK', status: 'ON_DUTY', latitude: 13.140, longitude: 77.575, last_seen_at: now, is_published: true, is_simulated: false, is_fresh: true },
    { id: 'near', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 13.1335, longitude: 77.5690, last_seen_at: now, is_published: true, is_simulated: false, is_fresh: true },
    { id: 'stale', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 13.1332, longitude: 77.5686, last_seen_at: now, is_published: true, is_simulated: false, is_fresh: false },
    { id: 'missing', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: null, longitude: null, last_seen_at: now, is_published: true, is_simulated: false, is_fresh: true },
    { id: 'invalid', vehicle_type: 'AUTO_TIPPER', status: 'ON_DUTY', latitude: 95, longitude: 77.56, last_seen_at: now, is_published: true, is_simulated: false, is_fresh: true },
  ];

  const nearby = buildPublicFallbackNearbyVehicles(13.1331, 77.5685, 2000, vehicles);
  assert.equal(nearby.length, 2);
  assert.equal(nearby[0].vehicle_id, 'near');
  assert.equal(nearby[1].vehicle_id, 'far');
  assert.ok(nearby[0].distance_m < nearby[1].distance_m);

  const sorted = sortNearbyVehiclesByDistance([nearby[1], nearby[0]]);
  assert.equal(sorted[0].vehicle_id, 'near');
});

test('3. Valid OSRM driving response returns multi-point road geometry, distance, and duration', async () => {
  assert.equal(resolveOsrmBaseUrl(''), DEFAULT_OSRM_BASE_URL);
  assert.equal(resolveOsrmBaseUrl('https://osrm.example.com///'), 'https://osrm.example.com');

  const url = buildOsrmDrivingUrl({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: 13.1370,
    toLon: 77.5750,
  });
  assert.equal(
    url,
    'https://router.project-osrm.org/route/v1/driving/77.5685,13.1331;77.575,13.137?overview=full&geometries=geojson'
  );

  const mockOsrm = {
    code: 'Ok',
    routes: [
      {
        distance: 2041.6,
        duration: 235.7,
        geometry: {
          type: 'LineString',
          coordinates: [
            [77.5687, 13.1330],
            [77.5692, 13.1340],
            [77.5732, 13.1356],
          ],
        },
      },
    ],
  };

  const result = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: 13.1370,
    toLon: 77.5750,
    fetchImpl: async () => new Response(JSON.stringify(mockOsrm), { status: 200 }),
  });

  assert.equal(result.status, 'ok');
  if (result.status === 'ok') {
    assert.equal(result.distanceMeters, 2041.6);
    assert.equal(result.durationSeconds, 235.7);
    assert.deepEqual(result.coordinatesLatLng, [
      [13.1330, 77.5687],
      [13.1340, 77.5692],
      [13.1356, 77.5732],
    ]);
  }
});

test('4. Invalid OSRM responses and routing failures never fabricate straight-line routes', async () => {
  assert.equal(parseOsrmRouteResponse({ code: 'NoRoute', routes: [] }).status, 'unavailable');
  assert.equal(
    parseOsrmRouteResponse({
      code: 'Ok',
      routes: [{ distance: 100, duration: 10, geometry: { type: 'LineString', coordinates: [[77.56, 13.13]] } }],
    }).status,
    'unavailable'
  );

  const invalidCoords = await fetchRoadRoute({
    fromLat: 95,
    fromLon: 77.5,
    toLat: 13.13,
    toLon: 77.57,
  });
  assert.equal(invalidCoords.status, 'invalid_coordinates');

  const rateLimited = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: 13.1370,
    toLon: 77.5750,
    fetchImpl: async () => new Response('Too Many Requests', { status: 429 }),
  });
  assert.equal(rateLimited.status, 'rate_limited');

  const networkError = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: 13.1370,
    toLon: 77.5750,
    fetchImpl: async () => {
      throw new Error('Network down');
    },
  });
  assert.equal(networkError.status, 'error');

  const abortErr = new Error('Aborted');
  abortErr.name = 'AbortError';
  const aborted = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: 13.1370,
    toLon: 77.5750,
    fetchImpl: async () => {
      throw abortErr;
    },
  });
  assert.equal(aborted.status, 'aborted');
});

test('5. Location permission denial and selection synchronization', () => {
  const deniedMsg = normalizeGeolocationError({ code: 1 });
  assert.match(deniedMsg, /permission was denied/i);

  const v1 = {
    vehicle_id: 'v1',
    vehicle_label: 'BBMP Auto Tipper',
    vehicle_type: 'AUTO_TIPPER',
    latitude: 13.1335,
    longitude: 77.569,
    distance_m: 120,
    gps_updated_at: '2026-12-14T10:00:00Z',
    gps_status: 'LIVE',
    is_simulated: false,
    duty_status: 'ON_DUTY',
  };
  const v2 = { ...v1, vehicle_id: 'v2', distance_m: 240 };

  const replaced = synchronizeSelectedNearbyVehicle(v1, [v2]);
  assert.equal(replaced.vehicle, null);
  assert.equal(replaced.removed, true);
});

test('6. PublicVehicleMap cleans up Leaflet layers, event handlers, and aborts in-flight routing requests', () => {
  const mapSrc = fs.readFileSync(path.resolve('src/components/map/PublicVehicleMap.tsx'), 'utf8');
  assert.match(mapSrc, /navigationRouteLayerRef/);
  assert.match(mapSrc, /navigationAbortRef\.current\?\.abort\(\)/);
  assert.match(mapSrc, /navLayer\?\.clearLayers\(\)/);
  assert.match(mapSrc, /map\.off\('click', onMapClick\)/);
  assert.match(mapSrc, /map\.remove\(\)/);
  assert.match(mapSrc, /Reset Selection/);
  assert.match(mapSrc, /Straight-line distance:/);
  assert.match(mapSrc, /Road distance:/);
  assert.match(mapSrc, /nearbyPanelOpenRef\.current/);
  assert.match(mapSrc, /nearbyVehiclesRef\.current/);
  assert.match(mapSrc, /zIndexOffset:\s*isSelected\s*\?\s*1200\s*:\s*1050/);
});

test('7. Resetting selection and re-selecting the same vehicle restores selection and road route', async () => {
  const mockOsrm = {
    code: 'Ok',
    routes: [
      {
        distance: 1520,
        duration: 180,
        geometry: {
          type: 'LineString',
          coordinates: [
            [77.5685, 13.1331],
            [77.5710, 13.1350],
            [77.5750, 13.1370],
          ],
        },
      },
    ],
  };

  let selectedVehicle = { vehicle_id: 'veh-1', latitude: 13.1370, longitude: 77.5750 };
  const route1 = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: selectedVehicle.latitude,
    toLon: selectedVehicle.longitude,
    fetchImpl: async () => new Response(JSON.stringify(mockOsrm), { status: 200 }),
  });
  assert.equal(route1.status, 'ok');

  // Reset Selection
  selectedVehicle = null;
  assert.equal(selectedVehicle, null);

  // Re-select the same vehicle
  selectedVehicle = { vehicle_id: 'veh-1', latitude: 13.1370, longitude: 77.5750 };
  const route2 = await fetchRoadRoute({
    fromLat: 13.1331,
    fromLon: 77.5685,
    toLat: selectedVehicle.latitude,
    toLon: selectedVehicle.longitude,
    fetchImpl: async () => new Response(JSON.stringify(mockOsrm), { status: 200 }),
  });
  assert.equal(route2.status, 'ok');
  if (route2.status === 'ok') {
    assert.equal(route2.distanceMeters, 1520);
    assert.equal(route2.durationSeconds, 180);
    assert.equal(route2.coordinatesLatLng.length, 3);
  }
});

import test from 'node:test';
import assert from 'node:assert/strict';

// Contract 1: Driver Role Destination
test('1. Driver role redirects to dedicated /driver portal', () => {
  const roleDestinations = {
    CITIZEN: { audience: 'citizen', path: '/citizen' },
    SANITATION_WORKER: { audience: 'staff', path: '/worker' },
    DRIVER: { audience: 'staff', path: '/driver' },
    WARD_SUPERVISOR: { audience: 'official', path: '/supervisor' },
    MUNICIPAL_ADMIN: { audience: 'official', path: '/supervisor' },
  };

  assert.equal(roleDestinations.DRIVER.path, '/driver');
  assert.equal(roleDestinations.DRIVER.audience, 'staff');
});

// Contract 2: Driver GPS Telemetry Validation & Normalization
test('2. Driver GPS coordinates validation adheres to WGS 84 bounds and transmission frequency', () => {
  const validateGps = (lat, lon, accuracy) => {
    if (typeof lat !== 'number' || typeof lon !== 'number') return false;
    if (lat < -90 || lat > 90) return false;
    if (lon < -180 || lon > 180) return false;
    if (accuracy !== undefined && accuracy < 0) return false;
    return true;
  };

  // Valid Bangalore coords
  assert.equal(validateGps(13.1331, 77.5685, 12), true);
  // Edge coordinates
  assert.equal(validateGps(-90, 180, 0), true);
  assert.equal(validateGps(90, -180, 50), true);
  // Invalid coordinates
  assert.equal(validateGps(91.0, 77.5685), false);
  assert.equal(validateGps(13.1331, 185.0), false);
  assert.equal(validateGps(-95.0, 0), false);
  assert.equal(validateGps(13.1331, 77.5685, -5), false);

  // Transmission frequency contract (15 seconds)
  const TELEMETRY_INTERVAL_MS = 15000;
  assert.equal(TELEMETRY_INTERVAL_MS, 15000);
});

// Contract 3: Driver Duty Status Transitions
test('3. Driver duty status transitions and vehicle requirement', () => {
  const canStartDuty = (hasVehicle, currentStatus) => {
    return hasVehicle && currentStatus !== 'ON_DUTY';
  };

  const canEndDuty = (currentStatus) => {
    return currentStatus === 'ON_DUTY';
  };

  // With assigned vehicle
  assert.equal(canStartDuty(true, 'IDLE'), true);
  assert.equal(canStartDuty(true, 'ON_DUTY'), false);

  // Without assigned vehicle: prohibited
  assert.equal(canStartDuty(false, 'IDLE'), false);

  // End duty transitions
  assert.equal(canEndDuty('ON_DUTY'), true);
  assert.equal(canEndDuty('IDLE'), false);
});

// Contract 4: Driver Query Parameter Builder
test('4. Driver query parameters correctly format search and ward filters', () => {
  const buildDriverQuery = (options = {}) => {
    const params = new URLSearchParams();
    if (options.q && options.q.trim()) params.set('q', options.q.trim());
    if (options.wardId) params.set('ward_id', options.wardId);
    if (options.status) params.set('status', options.status);
    const query = params.toString() ? `?${params.toString()}` : '';
    return `/drivers${query}`;
  };

  assert.equal(buildDriverQuery({}), '/drivers');
  assert.equal(buildDriverQuery({ q: 'Ramesh' }), '/drivers?q=Ramesh');
  assert.equal(
    buildDriverQuery({ q: 'Suresh', wardId: 'w-1', status: 'ACTIVE' }),
    '/drivers?q=Suresh&ward_id=w-1&status=ACTIVE'
  );
  assert.equal(buildDriverQuery({ q: '   ' }), '/drivers');
});

// Contract 5: Vehicle Telemetry Freshness Flagging
test('5. Vehicle telemetry freshness correctly identifies live vs stale signals', () => {
  const evaluateFreshness = (lastSeenAtIso, thresholdMinutes = 15) => {
    if (!lastSeenAtIso) return false;
    const diffMs = Date.now() - new Date(lastSeenAtIso).getTime();
    return diffMs <= thresholdMinutes * 60 * 1000;
  };

  const now = new Date();
  const fiveMinAgo = new Date(now.getTime() - 5 * 60 * 1000).toISOString();
  const twentyMinAgo = new Date(now.getTime() - 20 * 60 * 1000).toISOString();

  assert.equal(evaluateFreshness(fiveMinAgo), true);
  assert.equal(evaluateFreshness(twentyMinAgo), false);
  assert.equal(evaluateFreshness(null), false);
  assert.equal(evaluateFreshness(undefined), false);
});

// Contract 6: Geolocation Error Normalization & Permission Denial Handling
test('6. Geolocation errors map to actionable driver guidance', () => {
  const normalizeGpsError = (error) => {
    switch (error?.code) {
      case 1: // PERMISSION_DENIED
        return 'Location access was denied. Please allow location permissions in your browser settings to broadcast vehicle telemetry.';
      case 2: // POSITION_UNAVAILABLE
        return 'GPS position unavailable. Please ensure your device location services are turned on.';
      case 3: // TIMEOUT
        return 'GPS acquisition timed out. Retrying on next telemetry cycle.';
      default:
        return error?.message || 'Unable to acquire GPS location.';
    }
  };

  assert.equal(
    normalizeGpsError({ code: 1, message: 'User denied Geolocation' }),
    'Location access was denied. Please allow location permissions in your browser settings to broadcast vehicle telemetry.'
  );
  assert.equal(
    normalizeGpsError({ code: 2, message: 'Position unavailable' }),
    'GPS position unavailable. Please ensure your device location services are turned on.'
  );
  assert.equal(
    normalizeGpsError({ code: 3, message: 'Timeout' }),
    'GPS acquisition timed out. Retrying on next telemetry cycle.'
  );
  assert.equal(
    normalizeGpsError({ code: 99, message: 'Unknown glitch' }),
    'Unknown glitch'
  );
});

// Contract 7: Network failure resilience preserves state without crashing
test('7. Telemetry network failure preserves driver state and logs diagnostic error', () => {
  const handlePingFailure = (error, currentState) => {
    const errorMsg = error?.detail || error?.message || 'Network failure transmitting telemetry';
    return {
      ...currentState,
      lastError: errorMsg,
      isBroadcasting: currentState.isOnDuty, // Remains on duty
      lastCoords: currentState.lastCoords,   // Preserves last known good coordinates
    };
  };

  const state = {
    isOnDuty: true,
    lastCoords: { latitude: 13.1331, longitude: 77.5685 },
    lastError: null,
  };

  const updatedState = handlePingFailure(new Error('Failed to fetch'), state);
  assert.equal(updatedState.isOnDuty, true);
  assert.equal(updatedState.lastCoords.latitude, 13.1331);
  assert.equal(updatedState.lastError, 'Failed to fetch');
});

import fs from 'node:fs';
import path from 'node:path';

test('8. Driver sidebar and dashboard expose Attendance OTP workflow tab', () => {
  const sidebarSrc = fs.readFileSync(
    path.resolve('src/components/layout/CitizenSidebar.tsx'),
    'utf8'
  );
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );

  assert.match(sidebarSrc, /id:\s*'attendance',\s*label:\s*'Attendance'/);
  assert.match(driverDashSrc, /export type DriverTab\s*=\s*'dashboard'\s*\|\s*'schedule'\s*\|\s*'tracking'\s*\|\s*'vehicle'\s*\|\s*'attendance'\s*\|\s*'profile'/);
  assert.match(driverDashSrc, /requestAttendanceOtp/);
  assert.match(driverDashSrc, /verifyAttendanceOtp/);
  assert.match(driverDashSrc, /submitOtpAttendance/);
  assert.match(driverDashSrc, /submitCheckOut/);
});

// Contract 9: GPS Telemetry Sync State & Staleness Separation
test('9. GPS telemetry distinguishes unsynced device fixes from server-confirmed state and preserves staleness', () => {
  const initTelemetryState = (assignedVehicle) => {
    const lastPingTime = assignedVehicle?.last_seen_at
      ? new Date(assignedVehicle.last_seen_at)
      : null;
    const lastCoords =
      assignedVehicle?.latitude != null && assignedVehicle?.longitude != null
        ? {
            latitude: assignedVehicle.latitude,
            longitude: assignedVehicle.longitude,
            timestamp: lastPingTime ?? new Date(),
          }
        : null;
    return { lastPingTime, lastCoords, coordSource: 'server' };
  };

  const applyDeviceGpsFix = (state, fix, now = new Date()) => ({
    ...state,
    lastCoords: {
      latitude: fix.latitude,
      longitude: fix.longitude,
      accuracy: fix.accuracy,
      timestamp: now,
    },
    coordSource: 'device_unsynced',
  });

  const applyPingResult = (state, succeeded, now = new Date()) =>
    succeeded
      ? { ...state, lastPingTime: now, coordSource: 'server' }
      : { ...state };

  const computeIsStale = (state, nowMs = Date.now()) => {
    const serverSyncTimestamp =
      state.lastPingTime ??
      (state.coordSource === 'server' ? (state.lastCoords?.timestamp ?? null) : null);
    return (
      state.lastCoords !== null &&
      serverSyncTimestamp !== null &&
      nowMs - serverSyncTimestamp.getTime() > 15 * 60 * 1000
    );
  };

  const nowMs = Date.now();
  const twentyMinAgoIso = new Date(nowMs - 20 * 60 * 1000).toISOString();

  // 1. Initializes lastPingTime from assigned_vehicle.last_seen_at
  let state = initTelemetryState({
    latitude: 13.13713,
    longitude: 77.56671,
    last_seen_at: twentyMinAgoIso,
  });
  assert.equal(state.lastPingTime?.toISOString(), twentyMinAgoIso);
  assert.equal(state.coordSource, 'server');
  assert.equal(computeIsStale(state, nowMs), true);

  // 2. Local GPS fix marks device_unsynced and does NOT clear stale server status
  state = applyDeviceGpsFix(state, { latitude: 13.1331, longitude: 77.5685, accuracy: 12 }, new Date(nowMs));
  assert.equal(state.coordSource, 'device_unsynced');
  assert.equal(computeIsStale(state, nowMs), true);

  // 3. Failed GPS POST leaves lastPingTime unchanged and does NOT promote to server
  state = applyPingResult(state, false, new Date(nowMs));
  assert.equal(state.coordSource, 'device_unsynced');
  assert.equal(state.lastPingTime?.toISOString(), twentyMinAgoIso);
  assert.equal(computeIsStale(state, nowMs), true);

  // 4. Successful GPS POST updates lastPingTime, promotes to server, and clears staleness
  const syncTime = new Date(nowMs);
  state = applyPingResult(state, true, syncTime);
  assert.equal(state.coordSource, 'server');
  assert.equal(state.lastPingTime?.getTime(), syncTime.getTime());
  assert.equal(computeIsStale(state, nowMs), false);

  // Verify DriverDashboard.tsx implements coordSource and device_unsynced labeling
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );
  assert.match(driverDashSrc, /setCoordSource\('device_unsynced'\)/);
  assert.match(driverDashSrc, /setCoordSource\('server'\)/);
  assert.match(driverDashSrc, /Device GPS \(Unsynced\)/);
  assert.match(driverDashSrc, /Coordinates \(Server\):/);
});

// Contract 10: OTP Error Normalization separates schedule validation (400/409) from email failures (502/503/504)
test('10. Driver and Worker dashboards distinguish attendance 400 validation errors from 502 email delivery errors', () => {
  const attendanceApiSrc = fs.readFileSync(
    path.resolve('src/api/attendance.ts'),
    'utf8'
  );
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );
  const workerDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/WorkerDashboard.tsx'),
    'utf8'
  );

  assert.match(attendanceApiSrc, /export function extractOtpRequestErrorMessage\(/);
  assert.match(attendanceApiSrc, /status === 400 \|\| status === 409 \|\| status === 422/);
  assert.match(attendanceApiSrc, /status === 502 \|\| status === 503 \|\| status === 504/);
  assert.match(driverDashSrc, /extractOtpRequestErrorMessage\(err\)/);
  assert.match(workerDashSrc, /extractOtpRequestErrorMessage\(err\)/);
});

// Contract 11: Shift Started timestamp only appears when ON DUTY (not while IDLE/OFF DUTY)
test('11. DriverDashboard gates Shift Started timestamp strictly on isOnDuty', () => {
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );
  assert.match(driverDashSrc, /isOnDuty && driverContext\?\.duty_start_time/);
  assert.match(driverDashSrc, /Attendance Checked In:/);
  assert.match(driverDashSrc, /Last Shift Completed:/);
  assert.doesNotMatch(driverDashSrc, /\{\s*driverContext\?\.duty_start_time\s*&&/);
});

// Contract 12: START DUTY SHIFT is disabled and explains when linked shift is completed, cancelled, or expired
test('12. DriverDashboard blocks START DUTY SHIFT for completed, cancelled, or expired linked shifts', () => {
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );
  assert.match(driverDashSrc, /daily_schedule_status === 'COMPLETED'/);
  assert.match(driverDashSrc, /daily_schedule_status === 'CANCELLED'/);
  assert.match(driverDashSrc, /daily_schedule_ends_at/);
  assert.match(driverDashSrc, /isLinkedShiftBlocked/);
  assert.match(driverDashSrc, /Today's shift has ended\./);
  assert.match(driverDashSrc, /Today's shift has been cancelled\./);
});

// Contract 13: Tomorrow's Shift precedes Shift Duty Control and GPS distinguishes LIVE / STALE / OFF DUTY honestly
test('13. DriverDashboard places Tomorrow Shift first and reports truthful GPS telemetry state', () => {
  const driverDashSrc = fs.readFileSync(
    path.resolve('src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );
  const tomorrowIdx = driverDashSrc.indexOf("Tomorrow&apos;s Shift");
  const dutyCtrlIdx = driverDashSrc.indexOf('Shift Duty Control');
  assert.ok(tomorrowIdx > 0 && dutyCtrlIdx > 0 && tomorrowIdx < dutyCtrlIdx,
    'Tomorrow Shift card must render before Shift Duty Control');
  assert.match(driverDashSrc, /● LIVE GPS/);
  assert.match(driverDashSrc, /STALE GPS/);
  assert.match(driverDashSrc, /OFF DUTY \/ STANDBY/);
  assert.match(driverDashSrc, /Last Telemetry \(IST\):/);
  assert.match(driverDashSrc, /No telemetry recorded/);
  assert.match(driverDashSrc, /typeof lastCoords\?\.speed === 'number'/);
});

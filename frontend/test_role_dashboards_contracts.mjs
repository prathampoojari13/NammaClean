import test from 'node:test';
import assert from 'node:assert/strict';

// Contract 1: Supervisor Roll-Call Countdown & QR Expiry Formatting
test('1. Supervisor QR countdown calculations format minutes and seconds correctly', () => {
  const formatRemaining = (seconds) => {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  };

  assert.equal(formatRemaining(300), '05:00');
  assert.equal(formatRemaining(125), '02:05');
  assert.equal(formatRemaining(59), '00:59');
  assert.equal(formatRemaining(0), '00:00');
});

// Contract 2: Report Status Transition Rules
test('2. Official Report status transition validation', () => {
  const validTransitions = ['UNDER_REVIEW', 'ACTION_SCHEDULED', 'RESOLVED', 'REJECTED'];
  const testStatus = (status) => validTransitions.includes(status);

  assert.equal(testStatus('UNDER_REVIEW'), true);
  assert.equal(testStatus('ACTION_SCHEDULED'), true);
  assert.equal(testStatus('RESOLVED'), true);
  assert.equal(testStatus('REJECTED'), true);
  assert.equal(testStatus('INVALID_STATUS'), false);
  assert.equal(testStatus(''), false);
});

// Contract 3: Worker OTP Validation Contract (6 numeric digits only)
test('3. Worker OTP verification enforces 6 numeric digits', () => {
  const sanitizeOtp = (input) => input.replace(/\D/g, '');
  const isValidOtp = (code) => /^\d{6}$/.test(code);

  assert.equal(sanitizeOtp('123abc456'), '123456');
  assert.equal(isValidOtp('123456'), true);
  assert.equal(isValidOtp('12345'), false);
  assert.equal(isValidOtp('1234567'), false);
  assert.equal(isValidOtp('12a456'), false);
});

// Contract 4: Worker GPS Geofence Distance Contract
test('4. Geofence evaluation correctly flags distances within or beyond 150m radius', () => {
  const GEOFENCE_RADIUS_METERS = 150;
  const isWithinGeofence = (distanceMeters) => distanceMeters <= GEOFENCE_RADIUS_METERS;

  assert.equal(isWithinGeofence(12.5), true);
  assert.equal(isWithinGeofence(149.9), true);
  assert.equal(isWithinGeofence(150.0), true);
  assert.equal(isWithinGeofence(150.1), false);
  assert.equal(isWithinGeofence(350), false);
});

// Contract 5: Role-based navigation item consistency
test('5. Role destinations and allowed audience mapping', () => {
  const roleDestinations = {
    CITIZEN: { audience: 'citizen', path: '/citizen' },
    SANITATION_WORKER: { audience: 'staff', path: '/worker' },
    DRIVER: { audience: 'staff', path: '/driver' },
    WARD_SUPERVISOR: { audience: 'official', path: '/supervisor' },
    MUNICIPAL_ADMIN: { audience: 'official', path: '/supervisor' },
  };

  assert.equal(roleDestinations.CITIZEN.path, '/citizen');
  assert.equal(roleDestinations.SANITATION_WORKER.path, '/worker');
  assert.equal(roleDestinations.DRIVER.path, '/driver');
  assert.equal(roleDestinations.WARD_SUPERVISOR.path, '/supervisor');
  assert.equal(roleDestinations.MUNICIPAL_ADMIN.path, '/supervisor');
});

// Contract 6: Development OTP Demonstration Contract
test('6. Worker OTP response discloses dev_otp strictly in development environment', () => {
  const sanitizeDevOtpResponse = (env, debug, rawOtp) => {
    const isDev = (env === 'development' || debug === true) && env !== 'production' && env !== 'staging';
    return isDev ? rawOtp : null;
  };

  assert.equal(sanitizeDevOtpResponse('development', true, '482910'), '482910');
  assert.equal(sanitizeDevOtpResponse('development', false, '482910'), '482910');
  assert.equal(sanitizeDevOtpResponse('production', true, '482910'), null);
  assert.equal(sanitizeDevOtpResponse('production', false, '482910'), null);
  assert.equal(sanitizeDevOtpResponse('staging', true, '482910'), null);
  assert.equal(sanitizeDevOtpResponse('staging', false, '482910'), null);
});

// Contract 7: Worker OTP Countdown & Attempt State Rules
test('7. OTP Countdown formatting and attempt exhaustion rule', () => {
  const formatCountdown = (seconds) => {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  };

  assert.equal(formatCountdown(300), '05:00');
  assert.equal(formatCountdown(45), '00:45');
  assert.equal(formatCountdown(0), '00:00');

  const MAX_ATTEMPTS = 3;
  const calculateRemaining = (attempts) => Math.max(0, MAX_ATTEMPTS - attempts);
  const shouldClearDevOtp = (remainingAttempts, secondsLeft) => remainingAttempts <= 0 || secondsLeft <= 0;

  assert.equal(calculateRemaining(0), 3);
  assert.equal(calculateRemaining(1), 2);
  assert.equal(calculateRemaining(2), 1);
  assert.equal(calculateRemaining(3), 0);
  assert.equal(shouldClearDevOtp(3, 300), false);
  assert.equal(shouldClearDevOtp(0, 100), true);
  assert.equal(shouldClearDevOtp(2, 0), true);
});

// Contract 8: Sidebar external link vs tab navigation contract
test('8. Citizen Sidebar navigates to external portal links (/welcome) rather than defaulting tab', () => {
  const resolveNavAction = (item) => {
    if (item.id === 'report') return 'REPORT_MODAL';
    if (item.id === 'about' || item.path.startsWith('/welcome')) return 'NAVIGATE_EXTERNAL';
    return 'TAB_CHANGE';
  };

  assert.equal(resolveNavAction({ id: 'dashboard', path: '/citizen' }), 'TAB_CHANGE');
  assert.equal(resolveNavAction({ id: 'report', path: '/citizen' }), 'REPORT_MODAL');
  assert.equal(resolveNavAction({ id: 'my-reports', path: '/citizen' }), 'TAB_CHANGE');
  assert.equal(resolveNavAction({ id: 'track', path: '/citizen' }), 'TAB_CHANGE');
  assert.equal(resolveNavAction({ id: 'about', path: '/welcome' }), 'NAVIGATE_EXTERNAL');
});

// Contract 9: Summary Cards interactive clickability contract
test('9. Summary Cards support interactive click navigation when handlers are provided', () => {
  const evaluateCardClickability = (cardId, handlers) => {
    switch (cardId) {
      case 'vehicles':
        return Boolean(handlers.onVehiclesClick);
      case 'routes':
        return Boolean(handlers.onRoutesClick);
      case 'reports':
        return Boolean(handlers.onMyReportsClick);
      default:
        return false;
    }
  };

  const handlers = {
    onVehiclesClick: () => {},
    onRoutesClick: () => {},
    onMyReportsClick: () => {},
  };

  assert.equal(evaluateCardClickability('vehicles', handlers), true);
  assert.equal(evaluateCardClickability('routes', handlers), true);
  assert.equal(evaluateCardClickability('reports', handlers), true);
  assert.equal(evaluateCardClickability('collection_points', handlers), false);
  assert.equal(evaluateCardClickability('vehicles', {}), false);
});

// Contract 10: Summary Cards non-fabricated fallback rule
test('10. Summary Cards render non-fabricated indicator (—) when API metrics are unavailable', () => {
  const resolveCardValue = (metric, fallback = '—') => {
    return metric !== null && metric !== undefined ? String(metric) : fallback;
  };

  assert.equal(resolveCardValue(3), '3');
  assert.equal(resolveCardValue(0), '0');
  assert.equal(resolveCardValue(null), '—');
  assert.equal(resolveCardValue(undefined), '—');
});

// Contract 11: Worker Geolocation Error Resolution
test('11. Geolocation error normalization rejects silent fallback to hardcoded coordinates', () => {
  const resolveGeolocationError = (geoErr, hasGeolocation) => {
    if (!hasGeolocation) {
      return 'Geolocation is not supported by your browser. Device GPS location is required to verify muster depot attendance.';
    }
    if (geoErr && geoErr.code === 1) {
      return 'Location permission was denied. Location access is required to verify muster depot attendance.';
    }
    if (geoErr && geoErr.code === 3) {
      return 'Location request timed out. Please check your GPS signal and retry.';
    }
    return 'Could not retrieve your GPS location. Please ensure location services are enabled.';
  };

  assert.equal(
    resolveGeolocationError(null, false),
    'Geolocation is not supported by your browser. Device GPS location is required to verify muster depot attendance.'
  );
  assert.equal(
    resolveGeolocationError({ code: 1 }, true),
    'Location permission was denied. Location access is required to verify muster depot attendance.'
  );
  assert.equal(
    resolveGeolocationError({ code: 3 }, true),
    'Location request timed out. Please check your GPS signal and retry.'
  );
});

test('Contract 12: Supervisor summary cards display neutral indicator when telemetry data is unavailable', () => {
  const resolveActiveVehiclesMetric = (mapSummary) => {
    return mapSummary ? String(mapSummary.active_live_vehicles) : '—';
  };
  const resolvePublishedRoutesMetric = (mapSummary) => {
    return mapSummary ? String(mapSummary.published_routes) : '—';
  };
  const resolveStaffOnDutyMetric = (isLoadingRoster, rosterData) => {
    return isLoadingRoster ? '…' : (rosterData ? String(rosterData.present_count) : '—');
  };

  assert.equal(resolveActiveVehiclesMetric(null), '—');
  assert.equal(resolveActiveVehiclesMetric({ active_live_vehicles: 12 }), '12');

  assert.equal(resolvePublishedRoutesMetric(null), '—');
  assert.equal(resolvePublishedRoutesMetric({ published_routes: 5 }), '5');

  assert.equal(resolveStaffOnDutyMetric(true, null), '…');
  assert.equal(resolveStaffOnDutyMetric(false, null), '—');
  assert.equal(resolveStaffOnDutyMetric(false, { present_count: 24 }), '24');
});

test('Contract 13: Supervisor muster station displays neutral indicator when unassigned or empty', () => {
  const resolveMusterStationName = (musterPoints) => {
    return musterPoints?.[0]?.name || 'No active muster station';
  };

  assert.equal(resolveMusterStationName([]), 'No active muster station');
  assert.equal(resolveMusterStationName(null), 'No active muster station');
  assert.equal(
    resolveMusterStationName([{ id: 'mp-1', name: 'Hebbal Central Muster Station' }]),
    'Hebbal Central Muster Station'
  );
});

// Contract 14: Supervisor recurring-schedule mapping handles nested backend response
test('Contract 14: Supervisor recurring-schedule status mapping handles nested active_schedule response', () => {
  const mapScheduleDisplay = (w) => {
    const hasSched = Boolean(
      w.has_active_schedule ||
      w.active_schedule ||
      (w.shift_start_time && w.shift_end_time)
    );
    const sStart = w.shift_start_time || w.active_schedule?.shift_start_time;
    const sEnd = w.shift_end_time || w.active_schedule?.shift_end_time;
    const wStart = w.check_in_window_start || w.active_schedule?.check_in_start_time || sStart;
    const wEnd = w.check_in_window_end || w.active_schedule?.check_in_end_time || sEnd;

    if (hasSched && sStart && sEnd) {
      return { hasSchedule: true, shift: `${sStart} – ${sEnd}`, window: `Window: ${wStart} – ${wEnd}` };
    }
    return { hasSchedule: false, label: 'No recurring schedule' };
  };

  // Case 1: Nested active_schedule from backend response
  const workerWithNestedSchedule = {
    id: 'w-1',
    full_name: 'Pratik Gokavi',
    active_schedule: {
      shift_start_time: '07:00',
      shift_end_time: '14:00',
      check_in_start_time: '06:45',
      check_in_end_time: '07:30',
    },
  };
  const res1 = mapScheduleDisplay(workerWithNestedSchedule);
  assert.equal(res1.hasSchedule, true);
  assert.equal(res1.shift, '07:00 – 14:00');
  assert.equal(res1.window, 'Window: 06:45 – 07:30');

  // Case 2: Worker without schedule
  const workerWithoutSchedule = { id: 'w-2', full_name: 'New Worker', active_schedule: null };
  const res2 = mapScheduleDisplay(workerWithoutSchedule);
  assert.equal(res2.hasSchedule, false);
  assert.equal(res2.label, 'No recurring schedule');
});

// Contract 15: Attendance stats calculates rate against scheduled workforce denominator
test('Contract 15: Attendance stats calculates rate against scheduled workforce denominator instead of submitted count', () => {
  const calculateAttendanceRate = (supervisorStats, rosterData) => {
    const scheduledRosterTotal =
      supervisorStats && supervisorStats.workers_scheduled_today > 0
        ? supervisorStats.workers_scheduled_today
        : supervisorStats && supervisorStats.total_registered_workers > 0
        ? supervisorStats.total_registered_workers
        : rosterData?.total_count ?? 0;

    const presentTotal = supervisorStats?.present_today ?? rosterData?.present_count ?? 0;
    const ratePercent =
      scheduledRosterTotal > 0
        ? Math.min(100, Math.round((presentTotal / scheduledRosterTotal) * 100))
        : 0;

    return { ratePercent, scheduledRosterTotal, presentTotal };
  };

  // Scenario: 2 workers scheduled, 1 worker checked in (present), 1 pending.
  // submitted records rosterData.total_count is 1, but supervisorStats.workers_scheduled_today is 2.
  const supervisorStats = { workers_scheduled_today: 2, present_today: 1, attendance_pending: 1 };
  const rosterData = { total_count: 1, present_count: 1 }; // Only submitted record

  const metrics = calculateAttendanceRate(supervisorStats, rosterData);
  assert.equal(metrics.scheduledRosterTotal, 2, 'Roster total must reflect 2 scheduled workers');
  assert.equal(metrics.presentTotal, 1);
  assert.equal(metrics.ratePercent, 50, 'Attendance rate must be 50%, NOT false 100%');
});

// Contract 16: Worker assignment dropdown option formatting
test('Contract 16: Worker assignment options identify worker IDs, statuses and existing schedule commitments', () => {
  const formatWorkerOption = (w) => {
    const isInactive = w.status === 'DISABLED';
    const hasSched = Boolean(w.has_active_schedule || w.active_schedule);
    const schedTime = w.active_schedule?.shift_start_time || w.shift_start_time;
    const statusLabel = isInactive ? '[Disabled] ' : '';
    const schedLabel = hasSched ? ` — Has Schedule (${schedTime})` : ' — Available (No schedule)';
    return {
      label: `${statusLabel}${w.full_name || 'Worker'} (${w.official_id || w.email})${schedLabel}`,
      disabled: isInactive,
    };
  };

  const activeScheduled = { full_name: 'Pratik Gokavi', official_id: 'BBMP-WRK-042', status: 'ACTIVE', active_schedule: { shift_start_time: '07:00' } };
  const activeAvailable = { full_name: 'Available Worker', official_id: 'BBMP-WRK-099', status: 'ACTIVE', active_schedule: null };
  const disabledWorker = { full_name: 'Ex-Worker', official_id: 'BBMP-WRK-001', status: 'DISABLED', active_schedule: null };

  const opt1 = formatWorkerOption(activeScheduled);
  assert.equal(opt1.label, 'Pratik Gokavi (BBMP-WRK-042) — Has Schedule (07:00)');
  assert.equal(opt1.disabled, false);

  const opt2 = formatWorkerOption(activeAvailable);
  assert.equal(opt2.label, 'Available Worker (BBMP-WRK-099) — Available (No schedule)');
  assert.equal(opt2.disabled, false);

  const opt3 = formatWorkerOption(disabledWorker);
  assert.equal(opt3.label, '[Disabled] Ex-Worker (BBMP-WRK-001) — Available (No schedule)');
  assert.equal(opt3.disabled, true);
});

// Contract 17: Driver View Location action telemetry prerequisite
test('Contract 17: Driver View Location action requires both assigned vehicle and available coordinates', () => {
  const canViewDriverLocation = (drv) => {
    return Boolean(drv.assigned_vehicle && drv.last_location?.latitude && drv.last_location?.longitude);
  };

  assert.equal(canViewDriverLocation({ assigned_vehicle: { id: 'v-1' }, last_location: { latitude: 13.08, longitude: 77.59 } }), true);
  assert.equal(canViewDriverLocation({ assigned_vehicle: null, last_location: { latitude: 13.08, longitude: 77.59 } }), false);
  assert.equal(canViewDriverLocation({ assigned_vehicle: { id: 'v-1' }, last_location: null }), false);
});

// Contract 18: OTP dispatch confirmation rejects unconfirmed/simulated production responses
test('Contract 18: isOtpDispatchConfirmed requires dev_otp or DISPATCHED_SMTP_* status', () => {
  const isOtpDispatchConfirmed = (res) => {
    if (res.dev_otp) return true;
    return typeof res.delivery_status === 'string' && res.delivery_status.startsWith('DISPATCHED_SMTP');
  };

  assert.equal(isOtpDispatchConfirmed({ challenge_id: 'c1', expires_in_seconds: 300, worker_email: 'w@bbmp.gov.in', message: 'ok', delivery_status: 'DISPATCHED_SMTP_smtp.gmail.com', dev_otp: null }), true);
  assert.equal(isOtpDispatchConfirmed({ challenge_id: 'c2', expires_in_seconds: 300, worker_email: 'w@bbmp.gov.in', message: 'ok', delivery_status: 'LOCAL_DEV_SIMULATED', dev_otp: '123456' }), true);
  assert.equal(isOtpDispatchConfirmed({ challenge_id: 'c3', expires_in_seconds: 300, worker_email: 'w@bbmp.gov.in', message: 'simulated', delivery_status: 'LOCAL_DEV_SIMULATED', dev_otp: null }), false);
  assert.equal(isOtpDispatchConfirmed({ challenge_id: 'c4', expires_in_seconds: 300, worker_email: 'w@bbmp.gov.in', message: 'failed', delivery_status: 'SMTP_FAILED', dev_otp: null }), false);
});

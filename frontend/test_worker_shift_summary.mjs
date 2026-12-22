import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  evaluateShiftReminders,
  formatCountdown,
  formatIstDateWithWeekday,
  getKolkataDateIso,
  getShiftWindowInfo,
  getTomorrowShift,
  resolveWorkerShiftSummary,
} from './src/utils/workerShiftUtils.ts';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const workerDashSource = fs.readFileSync(
  path.join(__dirname, 'src/pages/dashboards/WorkerDashboard.tsx'),
  'utf8'
);
const myCardSource = fs.readFileSync(
  path.join(__dirname, 'src/components/dashboard/MyDailyScheduleCard.tsx'),
  'utf8'
);

function makeSchedule(overrides = {}) {
  return {
    id: overrides.id || 'sched-1',
    ward_id: 'ward-4',
    ward_name: 'Ward 4',
    ward_code: 'BBMP-W004',
    work_date: '2026-12-23',
    shift_start_time: '08:00',
    shift_end_time: '14:00',
    is_overnight: false,
    status: 'PUBLISHED',
    driver_id: null,
    driver_name: null,
    driver_email: null,
    vehicle_id: 'veh-1',
    vehicle_registration: 'KA-50-P-0401',
    vehicle_type: 'AUTO_TIPPER',
    route_id: 'route-1',
    route_name: 'Yelahanka Corridor Route',
    route_code: 'R004',
    muster_point_id: 'mp-1',
    muster_point_name: 'BMSIT&M Muster Depot',
    notes: null,
    created_by: null,
    published_at: null,
    started_at: null,
    completed_at: null,
    cancelled_at: null,
    created_at: '2026-12-22T10:00:00Z',
    updated_at: '2026-12-22T10:00:00Z',
    workers: [],
    attendance_linked_count: 0,
    ...overrides,
  };
}

test('1. No shift today but a shift tomorrow resolves UPCOMING_ONLY with countdown', () => {
  // 2026-12-22 19:25 IST (13:55 UTC) -> 12h 35m until 2026-12-23 08:00 IST
  const now = new Date('2026-12-22T19:25:00+05:30');
  const tomorrowShift = makeSchedule({ work_date: '2026-12-23', shift_start_time: '08:00' });

  const summary = resolveWorkerShiftSummary([tomorrowShift], now);
  assert.equal(summary.mode, 'UPCOMING_ONLY');
  assert.equal(summary.todayShift, null);
  assert.equal(summary.nextUpcomingShift?.id, 'sched-1');
  assert.equal(summary.nextShiftHeading, 'Next Shift: Tomorrow, 08:00 AM');
  assert.equal(summary.countdownText, 'Starts in 12 hours 35 minutes');
  assert.equal(summary.windowInfo?.state, 'NOT_OPEN');
  assert.equal(summary.windowInfo?.label, 'Not Open Yet');
  assert.equal(summary.windowInfo?.opensLabel, '08:00 AM IST');
  assert.equal(summary.windowInfo?.closesLabel, '08:30 AM IST');
});

test('2. Today assigned shift resolves TODAY_ACTIVE with live window states', () => {
  const todayShift = makeSchedule({ work_date: '2026-12-22', shift_start_time: '08:00', shift_end_time: '14:00' });

  const before = resolveWorkerShiftSummary([todayShift], new Date('2026-12-22T07:45:00+05:30'));
  assert.equal(before.mode, 'TODAY_ACTIVE');
  assert.equal(before.windowInfo?.state, 'NOT_OPEN');
  assert.equal(before.countdownText, 'Starts in 15 minutes');

  const open = resolveWorkerShiftSummary([todayShift], new Date('2026-12-22T08:10:00+05:30'));
  assert.equal(open.mode, 'TODAY_ACTIVE');
  assert.equal(open.windowInfo?.state, 'OPEN');
  assert.equal(open.windowInfo?.label, 'Open Now');
  assert.equal(open.countdownText, null);

  const expired = resolveWorkerShiftSummary([todayShift], new Date('2026-12-22T08:30:00+05:30'));
  assert.equal(expired.mode, 'TODAY_ACTIVE');
  assert.equal(expired.windowInfo?.state, 'EXPIRED');
  assert.equal(expired.windowInfo?.label, 'Window Expired');
  assert.equal(expired.countdownText, null);
});

test('3. Exact IST 30-minute half-open [start, start + 30 min) boundaries', () => {
  const sched = makeSchedule({ work_date: '2026-12-23', shift_start_time: '08:00' });
  assert.equal(getShiftWindowInfo(sched, new Date('2026-12-23T07:59:59+05:30')).state, 'NOT_OPEN');
  assert.equal(getShiftWindowInfo(sched, new Date('2026-12-23T08:00:00+05:30')).state, 'OPEN');
  assert.equal(getShiftWindowInfo(sched, new Date('2026-12-23T08:29:59+05:30')).state, 'OPEN');
  assert.equal(getShiftWindowInfo(sched, new Date('2026-12-23T08:30:00+05:30')).state, 'EXPIRED');
});

test('4. No upcoming shifts resolves NONE', () => {
  const now = new Date('2026-12-22T12:00:00+05:30');
  const summary = resolveWorkerShiftSummary([], now);
  assert.equal(summary.mode, 'NONE');
  assert.equal(summary.primaryShift, null);
  assert.equal(summary.countdownText, null);
  assert.equal(summary.nextUpcomingShift, null);
});

test('5. Cancelled and Draft shifts are excluded; Completed shifts are never upcoming', () => {
  const now = new Date('2026-12-22T12:00:00+05:30');
  const cancelled = makeSchedule({ id: 'c1', work_date: '2026-12-23', status: 'CANCELLED' });
  const draft = makeSchedule({ id: 'd1', work_date: '2026-12-23', status: 'DRAFT' });
  const completedFuture = makeSchedule({ id: 'done1', work_date: '2026-12-22', status: 'COMPLETED' });

  const s1 = resolveWorkerShiftSummary([cancelled, draft], now);
  assert.equal(s1.mode, 'NONE');
  assert.equal(s1.upcomingShifts.length, 0);

  const s2 = resolveWorkerShiftSummary([completedFuture, cancelled], now);
  assert.equal(s2.mode, 'TODAY_COMPLETED');
  assert.equal(s2.upcomingShifts.length, 0);
  assert.equal(s2.nextUpcomingShift, null);
  assert.equal(s2.windowInfo?.state, 'CLOSED');
});

test('6. Countdown updates cleanly and stops at zero', () => {
  const startMs = Date.parse('2026-12-23T08:00:00+05:30');
  assert.equal(formatCountdown(startMs, Date.parse('2026-12-23T06:59:00+05:30')), 'Starts in 1 hour 1 minute');
  assert.equal(formatCountdown(startMs, Date.parse('2026-12-23T07:59:10+05:30')), 'Starts in 1 minute');
  assert.equal(formatCountdown(startMs, Date.parse('2026-12-23T08:00:00+05:30')), null);
  assert.equal(formatCountdown(startMs, Date.parse('2026-12-23T08:05:00+05:30')), null);
});

test('7. Overnight shifts and IST midnight boundary behave correctly', () => {
  // 2026-12-22T18:30:00Z is 2026-12-23 00:00:00 IST
  assert.equal(getKolkataDateIso(new Date('2026-12-22T18:29:59Z')), '2026-12-22');
  assert.equal(getKolkataDateIso(new Date('2026-12-22T18:30:00Z')), '2026-12-23');

  const overnight = makeSchedule({
    id: 'ov-1',
    work_date: '2026-12-22',
    shift_start_time: '22:00',
    shift_end_time: '06:00',
    is_overnight: true,
    status: 'IN_PROGRESS',
  });
  // At 02:00 AM IST on Dec 23, the overnight shift from Dec 22 is still active today
  const summary = resolveWorkerShiftSummary([overnight], new Date('2026-12-23T02:00:00+05:30'));
  assert.equal(summary.mode, 'TODAY_ACTIVE');
  assert.equal(summary.todayShift?.id, 'ov-1');
});

test('8. Upcoming recurring occurrence is picked when today has no shift', () => {
  const now = new Date('2026-12-22T20:00:00+05:30');
  const occ1 = makeSchedule({ id: 'occ-24', work_date: '2026-12-24', shift_start_time: '08:00', parent_schedule_id: 'tmpl' });
  const occ2 = makeSchedule({ id: 'occ-23', work_date: '2026-12-23', shift_start_time: '08:00', parent_schedule_id: 'tmpl' });
  const summary = resolveWorkerShiftSummary([occ1, occ2], now);
  assert.equal(summary.mode, 'UPCOMING_ONLY');
  assert.equal(summary.nextUpcomingShift?.id, 'occ-23');
});

test('9. WorkerDashboard UI wires summary sections, live window labels, and OTP action guard', () => {
  assert.match(workerDashSource, /No Shift Today/);
  assert.match(workerDashSource, /No Upcoming Shifts/);
  assert.match(workerDashSource, /canMarkAttendanceNow/);
  assert.match(workerDashSource, /Mark Attendance \(Email OTP & GPS\)/);
  assert.match(workerDashSource, /Attendance History/);
  assert.match(workerDashSource, /Check-in opens:/);
  assert.match(workerDashSource, /Check-in closes:/);
  assert.match(workerDashSource, /window\.setInterval/);
  assert.match(myCardSource, /Check-in opens:/);
  assert.match(myCardSource, /Check-in closes:/);
});

test('10. getTomorrowShift and evaluateShiftReminders handle IST dates, cancellation, and checked-in suppression', () => {
  const driverDashSource = fs.readFileSync(
    path.join(__dirname, 'src/pages/dashboards/DriverDashboard.tsx'),
    'utf8'
  );

  // Format weekday cleanly in IST
  assert.match(formatIstDateWithWeekday('2026-12-23'), /Wednesday/);
  assert.match(formatIstDateWithWeekday('2026-12-23'), /23 Dec 2026/);

  const tomorrowPub = makeSchedule({
    id: 'tmr-1',
    work_date: '2026-12-23',
    shift_start_time: '08:00',
    shift_end_time: '14:00',
    status: 'PUBLISHED',
  });
  const tomorrowCancelled = makeSchedule({
    id: 'tmr-c',
    work_date: '2026-12-23',
    shift_start_time: '08:00',
    status: 'CANCELLED',
  });
  const todayShift = makeSchedule({
    id: 'tod-1',
    work_date: '2026-12-22',
    shift_start_time: '08:00',
    shift_end_time: '14:00',
    status: 'PUBLISHED',
  });

  // Evening Dec 22 IST: tomorrow shift returned, cancelled excluded
  const eveNow = new Date('2026-12-22T20:00:00+05:30');
  assert.equal(getTomorrowShift([tomorrowCancelled, tomorrowPub], eveNow)?.id, 'tmr-1');
  assert.equal(getTomorrowShift([tomorrowCancelled], eveNow), null);
  const prevDayRems = evaluateShiftReminders([tomorrowPub, tomorrowCancelled], eveNow, false);
  assert.equal(prevDayRems.length, 1);
  assert.equal(prevDayRems[0].stage, 'PREV_DAY');
  assert.equal(prevDayRems[0].key, 'tmr-1_PREV_DAY');

  // 20 min before shift start (07:40 IST) -> BEFORE_30M reminder
  const before30 = evaluateShiftReminders([todayShift], new Date('2026-12-22T07:40:00+05:30'), false);
  assert.equal(before30.length, 1);
  assert.equal(before30[0].stage, 'BEFORE_30M');

  // Check-in window open (08:05 IST) -> WINDOW_OPEN reminder when not checked in, suppressed once checked in
  const openNoCheckIn = evaluateShiftReminders([todayShift], new Date('2026-12-22T08:05:00+05:30'), false);
  assert.equal(openNoCheckIn.length, 1);
  assert.equal(openNoCheckIn[0].stage, 'WINDOW_OPEN');
  assert.equal(openNoCheckIn[0].targetTab, 'attendance');

  const openAlreadyCheckedIn = evaluateShiftReminders([todayShift], new Date('2026-12-22T08:05:00+05:30'), true);
  assert.equal(openAlreadyCheckedIn.length, 0);

  // DriverDashboard wires Tomorrow's Shift section and browser reminder opt-in honestly
  assert.match(driverDashSource, /Tomorrow&apos;s Shift/);
  assert.match(driverDashSource, /No shift is currently scheduled for tomorrow/);
  assert.match(driverDashSource, /Enable Browser Reminders/);
  assert.match(driverDashSource, /background mobile push notifications require server-side Web Push \(VAPID\) configuration/i);
  assert.match(driverDashSource, /nammaclean_reminder_sent_/);
});

import type { DailyScheduleItem } from '../api/dailySchedules';

export const KOLKATA_TIMEZONE = 'Asia/Kolkata';
export const CHECK_IN_WINDOW_MINUTES = 30;
const CHECK_IN_WINDOW_MS = CHECK_IN_WINDOW_MINUTES * 60 * 1000;

export type ShiftWindowState = 'NOT_OPEN' | 'OPEN' | 'EXPIRED' | 'CLOSED';

export interface ShiftWindowInfo {
  opensAtMs: number;
  closesAtMs: number;
  opensLabel: string;
  closesLabel: string;
  state: ShiftWindowState;
  label: string;
}

export type WorkerShiftSummaryMode =
  | 'TODAY_ACTIVE'
  | 'TODAY_COMPLETED'
  | 'UPCOMING_ONLY'
  | 'NONE';

export interface WorkerShiftSummary {
  mode: WorkerShiftSummaryMode;
  todayIso: string;
  todayShift: DailyScheduleItem | null;
  nextUpcomingShift: DailyScheduleItem | null;
  primaryShift: DailyScheduleItem | null;
  upcomingShifts: DailyScheduleItem[];
  completedShifts: DailyScheduleItem[];
  windowInfo: ShiftWindowInfo | null;
  countdownText: string | null;
  nextShiftHeading: string | null;
}

/**
 * Returns YYYY-MM-DD in Asia/Kolkata timezone.
 */
export function getKolkataDateIso(date: Date = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: KOLKATA_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date);
}

/**
 * Adds whole days to a YYYY-MM-DD date string without timezone drift.
 */
export function addDaysToDateIso(dateIso: string, days: number): string {
  const [y, m, d] = dateIso.split('-').map(Number);
  const utc = new Date(Date.UTC(y, m - 1, d + days));
  return utc.toISOString().slice(0, 10);
}

/**
 * Formats an instant (ISO string or epoch ms) as e.g. "08:00 AM IST".
 */
export function formatIstTime(isoOrMs: string | number): string {
  const d = typeof isoOrMs === 'number' ? new Date(isoOrMs) : new Date(isoOrMs);
  if (Number.isNaN(d.getTime())) return '—';
  const time = new Intl.DateTimeFormat('en-US', {
    timeZone: KOLKATA_TIMEZONE,
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  }).format(d);
  return `${time} IST`;
}

/**
 * Formats a HH:mm (24h) string as e.g. "08:00 AM".
 */
export function formatTime24To12(hhmm: string): string {
  const parts = hhmm.split(':');
  if (parts.length < 2) return hhmm;
  const h = Number(parts[0]);
  const m = Number(parts[1]);
  if (Number.isNaN(h) || Number.isNaN(m)) return hhmm;
  const period = h >= 12 ? 'PM' : 'AM';
  const hour12 = h % 12 === 0 ? 12 : h % 12;
  return `${String(hour12).padStart(2, '0')}:${String(m).padStart(2, '0')} ${period}`;
}

/**
 * Parses a schedule's start timestamp in UTC ms using Asia/Kolkata (+05:30).
 * Prefers backend-provided check_in_opens_at when valid.
 */
export function getShiftStartUtcMs(schedule: DailyScheduleItem): number {
  if (schedule.check_in_opens_at) {
    const parsed = Date.parse(schedule.check_in_opens_at);
    if (!Number.isNaN(parsed)) return parsed;
  }
  const timePart = schedule.shift_start_time.length === 5
    ? `${schedule.shift_start_time}:00`
    : schedule.shift_start_time;
  return Date.parse(`${schedule.work_date}T${timePart}+05:30`);
}

/**
 * Parses a schedule's end timestamp in UTC ms using Asia/Kolkata (+05:30).
 * Handles overnight shifts (shift_end_time < shift_start_time) by adding 1 day.
 */
export function getShiftEndUtcMs(schedule: DailyScheduleItem): number {
  const endDateIso =
    schedule.is_overnight || schedule.shift_end_time < schedule.shift_start_time
      ? addDaysToDateIso(schedule.work_date, 1)
      : schedule.work_date;
  const timePart = schedule.shift_end_time.length === 5
    ? `${schedule.shift_end_time}:00`
    : schedule.shift_end_time;
  return Date.parse(`${endDateIso}T${timePart}+05:30`);
}

/**
 * Parses a schedule's 30-minute check-in window close timestamp in UTC ms.
 * Prefers backend-provided check_in_closes_at when valid.
 */
export function getShiftWindowCloseUtcMs(schedule: DailyScheduleItem): number {
  if (schedule.check_in_closes_at) {
    const parsed = Date.parse(schedule.check_in_closes_at);
    if (!Number.isNaN(parsed)) return parsed;
  }
  return getShiftStartUtcMs(schedule) + CHECK_IN_WINDOW_MS;
}

/**
 * Evaluates the half-open 30-minute attendance check-in window [opens, closes)
 * strictly in UTC ms derived from Asia/Kolkata schedule times.
 */
export function getShiftWindowInfo(
  schedule: DailyScheduleItem,
  now: Date = new Date()
): ShiftWindowInfo {
  const opensAtMs = getShiftStartUtcMs(schedule);
  const closesAtMs = getShiftWindowCloseUtcMs(schedule);
  const opensLabel = formatIstTime(opensAtMs);
  const closesLabel = formatIstTime(closesAtMs);

  if (
    schedule.status !== 'PUBLISHED' &&
    schedule.status !== 'IN_PROGRESS'
  ) {
    return {
      opensAtMs,
      closesAtMs,
      opensLabel,
      closesLabel,
      state: 'CLOSED',
      label: 'Closed',
    };
  }

  const nowMs = now.getTime();
  if (nowMs < opensAtMs) {
    return {
      opensAtMs,
      closesAtMs,
      opensLabel,
      closesLabel,
      state: 'NOT_OPEN',
      label: 'Not Open Yet',
    };
  }
  if (nowMs < closesAtMs) {
    return {
      opensAtMs,
      closesAtMs,
      opensLabel,
      closesLabel,
      state: 'OPEN',
      label: 'Open Now',
    };
  }
  return {
    opensAtMs,
    closesAtMs,
    opensLabel,
    closesLabel,
    state: 'EXPIRED',
    label: 'Window Expired',
  };
}

/**
 * Formats a work date relative to today's IST date ("Today", "Tomorrow", or "24 Dec 2026").
 */
export function formatShiftDateLabel(workDateIso: string, todayIso: string): string {
  if (workDateIso === todayIso) return 'Today';
  if (workDateIso === addDaysToDateIso(todayIso, 1)) return 'Tomorrow';
  const [y, m, d] = workDateIso.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d, 12, 0, 0));
  return new Intl.DateTimeFormat('en-IN', {
    timeZone: KOLKATA_TIMEZONE,
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }).format(dt);
}

/**
 * Formats remaining time until targetMs.
 * Returns null once nowMs >= targetMs so future countdown stops at shift start.
 */
export function formatCountdown(targetMs: number, nowMs: number): string | null {
  const diffMs = targetMs - nowMs;
  if (Number.isNaN(diffMs) || diffMs <= 0) return null;

  const totalMinutes = Math.ceil(diffMs / 60_000);
  const days = Math.floor(totalMinutes / (60 * 24));
  const hours = Math.floor((totalMinutes % (60 * 24)) / 60);
  const minutes = totalMinutes % 60;

  const parts: string[] = [];
  if (days > 0) parts.push(`${days} ${days === 1 ? 'day' : 'days'}`);
  if (hours > 0) parts.push(`${hours} ${hours === 1 ? 'hour' : 'hours'}`);
  if (minutes > 0 || parts.length === 0) {
    parts.push(`${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`);
  }
  return `Starts in ${parts.join(' ')}`;
}

/**
 * Resolves today's shift, next upcoming shift, and countdown from the worker's
 * assigned daily schedules. Cancelled, draft, and completed shifts are never
 * treated as upcoming.
 */
export function resolveWorkerShiftSummary(
  schedules: DailyScheduleItem[],
  now: Date = new Date()
): WorkerShiftSummary {
  const todayIso = getKolkataDateIso(now);
  const nowMs = now.getTime();

  const eligibleActive = schedules
    .filter((s) => s.status === 'PUBLISHED' || s.status === 'IN_PROGRESS')
    .sort((a, b) => getShiftStartUtcMs(a) - getShiftStartUtcMs(b));

  const completedShifts = schedules
    .filter((s) => s.status === 'COMPLETED')
    .sort((a, b) => getShiftStartUtcMs(b) - getShiftStartUtcMs(a));

  // Today's active shift includes an overnight shift from yesterday still in progress / active
  const todayActiveCandidates = eligibleActive.filter((s) => {
    if (s.work_date === todayIso) return true;
    const isOvernightActive =
      (s.is_overnight || s.shift_end_time < s.shift_start_time) &&
      getShiftStartUtcMs(s) <= nowMs &&
      getShiftEndUtcMs(s) > nowMs;
    return isOvernightActive;
  });

  const todayActiveShift =
    todayActiveCandidates.find((s) => s.status === 'IN_PROGRESS') ||
    todayActiveCandidates.find((s) => getShiftWindowInfo(s, now).state === 'OPEN') ||
    todayActiveCandidates.find((s) => getShiftWindowInfo(s, now).state === 'NOT_OPEN') ||
    todayActiveCandidates[0] ||
    null;

  const todayCompletedShift =
    completedShifts.find((s) => s.work_date === todayIso) || null;

  // Upcoming shifts strictly exclude COMPLETED, CANCELLED, and DRAFT
  const upcomingShifts = eligibleActive.filter(
    (s) => s.status === 'PUBLISHED' && getShiftStartUtcMs(s) > nowMs
  );

  const nextUpcomingShift =
    upcomingShifts.find((s) => s.id !== todayActiveShift?.id) ||
    (todayActiveShift ? null : upcomingShifts[0] || null);

  let mode: WorkerShiftSummaryMode;
  let primaryShift: DailyScheduleItem | null;
  if (todayActiveShift) {
    mode = 'TODAY_ACTIVE';
    primaryShift = todayActiveShift;
  } else if (todayCompletedShift) {
    mode = 'TODAY_COMPLETED';
    primaryShift = todayCompletedShift;
  } else if (nextUpcomingShift) {
    mode = 'UPCOMING_ONLY';
    primaryShift = nextUpcomingShift;
  } else {
    mode = 'NONE';
    primaryShift = null;
  }

  const windowInfo = primaryShift ? getShiftWindowInfo(primaryShift, now) : null;

  let countdownText: string | null = null;
  let nextShiftHeading: string | null = null;

  if (mode === 'UPCOMING_ONLY' && nextUpcomingShift) {
    countdownText = formatCountdown(getShiftStartUtcMs(nextUpcomingShift), nowMs);
    nextShiftHeading = `Next Shift: ${formatShiftDateLabel(
      nextUpcomingShift.work_date,
      todayIso
    )}, ${formatTime24To12(nextUpcomingShift.shift_start_time)}`;
  } else if (mode === 'TODAY_ACTIVE' && todayActiveShift && windowInfo?.state === 'NOT_OPEN') {
    countdownText = formatCountdown(getShiftStartUtcMs(todayActiveShift), nowMs);
    nextShiftHeading = `Today's Shift: ${formatTime24To12(todayActiveShift.shift_start_time)}`;
  } else if (mode === 'TODAY_COMPLETED' && nextUpcomingShift) {
    countdownText = formatCountdown(getShiftStartUtcMs(nextUpcomingShift), nowMs);
    nextShiftHeading = `Next Shift: ${formatShiftDateLabel(
      nextUpcomingShift.work_date,
      todayIso
    )}, ${formatTime24To12(nextUpcomingShift.shift_start_time)}`;
  }

  return {
    mode,
    todayIso,
    todayShift: todayActiveShift || todayCompletedShift,
    nextUpcomingShift: nextUpcomingShift || null,
    primaryShift,
    upcomingShifts,
    completedShifts,
    windowInfo,
    countdownText,
    nextShiftHeading,
  };
}

export type ShiftReminderStage = 'PREV_DAY' | 'BEFORE_30M' | 'WINDOW_OPEN';

export interface ShiftReminder {
  key: string;
  scheduleId: string;
  stage: ShiftReminderStage;
  title: string;
  message: string;
  workDate: string;
  targetTab: 'attendance' | 'schedule' | 'dashboard';
}

/**
 * Formats a YYYY-MM-DD date with weekday in Asia/Kolkata, e.g. "Wednesday, 23 Dec 2026".
 */
export function formatIstDateWithWeekday(workDateIso: string): string {
  const [y, m, d] = workDateIso.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d, 12, 0, 0));
  return new Intl.DateTimeFormat('en-IN', {
    timeZone: KOLKATA_TIMEZONE,
    weekday: 'long',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }).format(dt);
}

/**
 * Returns the earliest published/in-progress shift scheduled strictly for
 * tomorrow in Asia/Kolkata. Excludes DRAFT, CANCELLED, and COMPLETED shifts.
 */
export function getTomorrowShift(
  schedules: DailyScheduleItem[],
  now: Date = new Date()
): DailyScheduleItem | null {
  const tomorrowIso = addDaysToDateIso(getKolkataDateIso(now), 1);
  const matches = schedules
    .filter(
      (s) =>
        s.work_date === tomorrowIso &&
        (s.status === 'PUBLISHED' || s.status === 'IN_PROGRESS')
    )
    .sort((a, b) => getShiftStartUtcMs(a) - getShiftStartUtcMs(b));
  return matches[0] || null;
}

/**
 * Evaluates in-app / browser-tab reminders for a driver's assigned daily shifts.
 * Automatically suppresses reminders for CANCELLED, DRAFT, and COMPLETED shifts,
 * and suppresses attendance-check-in reminders once valid attendance is recorded.
 */
export function evaluateShiftReminders(
  schedules: DailyScheduleItem[],
  now: Date = new Date(),
  hasCheckedInToday: boolean = false
): ShiftReminder[] {
  const todayIso = getKolkataDateIso(now);
  const tomorrowIso = addDaysToDateIso(todayIso, 1);
  const nowMs = now.getTime();
  const reminders: ShiftReminder[] = [];

  for (const sched of schedules) {
    if (sched.status !== 'PUBLISHED' && sched.status !== 'IN_PROGRESS') {
      continue;
    }

    const startMs = getShiftStartUtcMs(sched);
    const windowInfo = getShiftWindowInfo(sched, now);
    const startLabel = formatTime24To12(sched.shift_start_time);
    const endLabel = formatTime24To12(sched.shift_end_time);

    // 1. Check-in window currently open (suppress if already checked in today)
    if (
      sched.work_date === todayIso &&
      windowInfo.state === 'OPEN' &&
      !hasCheckedInToday
    ) {
      reminders.push({
        key: `${sched.id}_WINDOW_OPEN`,
        scheduleId: sched.id,
        stage: 'WINDOW_OPEN',
        title: 'Attendance Check-In Open Now',
        message: `Your shift (${startLabel} – ${endLabel} IST) has started. Mark attendance via Email OTP & GPS before ${windowInfo.closesLabel}, then start duty.`,
        workDate: sched.work_date,
        targetTab: 'attendance',
      });
      continue;
    }

    // 2. 30 minutes before shift starts (suppress if already checked in today)
    const diffMs = startMs - nowMs;
    if (
      diffMs > 0 &&
      diffMs <= 30 * 60 * 1000 &&
      !(sched.work_date === todayIso && hasCheckedInToday)
    ) {
      const minsLeft = Math.max(1, Math.ceil(diffMs / 60_000));
      reminders.push({
        key: `${sched.id}_BEFORE_30M`,
        scheduleId: sched.id,
        stage: 'BEFORE_30M',
        title: `Shift Starts in ${minsLeft} Minute${minsLeft === 1 ? '' : 's'}`,
        message: `Prepare for your ${startLabel} – ${endLabel} IST shift. Check-in opens at ${windowInfo.opensLabel} and closes at ${windowInfo.closesLabel}.`,
        workDate: sched.work_date,
        targetTab: 'schedule',
      });
      continue;
    }

    // 3. Previous-day reminder for tomorrow's published shift
    if (sched.work_date === tomorrowIso && sched.status === 'PUBLISHED') {
      reminders.push({
        key: `${sched.id}_PREV_DAY`,
        scheduleId: sched.id,
        stage: 'PREV_DAY',
        title: 'Tomorrow Shift Scheduled',
        message: `You are scheduled tomorrow (${formatIstDateWithWeekday(sched.work_date)}) from ${startLabel} to ${endLabel} IST. Check-in opens at ${windowInfo.opensLabel}.`,
        workDate: sched.work_date,
        targetTab: 'schedule',
      });
    }
  }

  return reminders;
}

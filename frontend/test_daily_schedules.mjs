import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const dailyApiSource = fs.readFileSync(
  path.join(__dirname, 'src/api/dailySchedules.ts'),
  'utf8'
);
const schedulingPanelSource = fs.readFileSync(
  path.join(__dirname, 'src/components/dashboard/DailyWorkforceSchedulingPanel.tsx'),
  'utf8'
);
const myScheduleCardSource = fs.readFileSync(
  path.join(__dirname, 'src/components/dashboard/MyDailyScheduleCard.tsx'),
  'utf8'
);
const supervisorDashSource = fs.readFileSync(
  path.join(__dirname, 'src/pages/dashboards/SupervisorDashboard.tsx'),
  'utf8'
);
const driverDashSource = fs.readFileSync(
  path.join(__dirname, 'src/pages/dashboards/DriverDashboard.tsx'),
  'utf8'
);
const workerDashSource = fs.readFileSync(
  path.join(__dirname, 'src/pages/dashboards/WorkerDashboard.tsx'),
  'utf8'
);
const sidebarSource = fs.readFileSync(
  path.join(__dirname, 'src/components/layout/CitizenSidebar.tsx'),
  'utf8'
);

test('dailySchedules API module exposes CRUD, lifecycle, availability, and /me helpers', () => {
  for (const fn of [
    'fetchDailySchedules',
    'fetchMyDailySchedules',
    'fetchDailyScheduleAvailability',
    'createDailySchedule',
    'updateDailySchedule',
    'publishDailySchedule',
    'startDailySchedule',
    'completeDailySchedule',
    'cancelDailySchedule',
    'deleteDailySchedule',
    'stopDailyScheduleRecurrence',
  ]) {
    assert.match(dailyApiSource, new RegExp(`export async function ${fn}\\(`));
  }
  assert.match(dailyApiSource, /\/daily-schedules\/me/);
  assert.match(dailyApiSource, /\/daily-schedules\/availability/);
  assert.match(dailyApiSource, /\/stop-recurrence/);
});

test('SupervisorDashboard wires Workforce Scheduling tab and panel', () => {
  assert.match(supervisorDashSource, /'daily-schedules'/);
  assert.match(supervisorDashSource, /DailyWorkforceSchedulingPanel/);
  // Regression guard: onTabChange must not filter out 'daily-schedules' with a stale hardcoded list
  assert.doesNotMatch(
    supervisorDashSource,
    /\['dashboard',\s*'vehicles',\s*'drivers',\s*'reports',\s*'workers',\s*'attendance',\s*'analytics'\]\.includes\(tab\)/
  );
  assert.match(supervisorDashSource, /validTabs\.includes\(tab as SupervisorTab\)/);
  assert.match(schedulingPanelSource, /Save Draft/);
  assert.match(schedulingPanelSource, /Save &amp; Publish/);
  assert.match(schedulingPanelSource, /Overnight shift/);
  // Regression guard: SupervisorDashboard must not fire 404 requests with a hardcoded fake ward UUID
  assert.doesNotMatch(
    supervisorDashSource,
    /useState<string>\('44444444-4444-4444-4444-444444440004'\)/
  );
  assert.match(supervisorDashSource, /fetchWardsForSelection\(\)/);
});

test('DriverDashboard, WorkerDashboard, and CitizenSidebar wire My Work Schedule', () => {
  assert.match(sidebarSource, /id:\s*'schedule',\s*label:\s*'My Work Schedule'/);
  assert.match(sidebarSource, /id:\s*'daily-schedules',\s*label:\s*'Workforce Scheduling'/);
  assert.match(driverDashSource, /activeTab === 'schedule'/);
  assert.match(driverDashSource, /MyDailyScheduleCard/);
  assert.match(workerDashSource, /MyDailyScheduleCard/);
  assert.match(myScheduleCardSource, /fetchMyDailySchedules/);
  assert.match(myScheduleCardSource, /Check-in opens:/);
  assert.match(myScheduleCardSource, /Check-in closes:/);
  assert.match(schedulingPanelSource, /Repeat Daily \(Recurring Shift Template\)/);
  assert.match(schedulingPanelSource, /Recurring Template/);
  assert.match(schedulingPanelSource, /Daily Occurrence/);
  assert.match(schedulingPanelSource, /Check-in Open \(30m\)/);
  assert.match(schedulingPanelSource, /Window Expired/);
  assert.match(schedulingPanelSource, /Stop Recurrence/);
  assert.match(schedulingPanelSource, /Cancel Shift/);
  assert.match(schedulingPanelSource, /Delete Shift/);
  assert.match(schedulingPanelSource, /Edit Shift/);
  assert.match(schedulingPanelSource, /Edit Recurring Schedule/);
  assert.match(schedulingPanelSource, /Edit Recurring Schedule Instead/);
  assert.match(schedulingPanelSource, /Save Recurring Schedule/);
  assert.match(schedulingPanelSource, /Apply changes to eligible future shifts/);
  assert.match(schedulingPanelSource, /fetchDailySchedule\(sched\.parent_schedule_id\)/);
  assert.match(schedulingPanelSource, /\(!editingScheduleId \|\| editScope === 'recurring'\)/);
  assert.match(schedulingPanelSource, /Save Changes/);
  // Regression guard: officer scheduling card must not expose premature Start Shift button
  assert.doesNotMatch(schedulingPanelSource, /<span>Start Shift<\/span>|>[\s]*Start Shift[\s]*</);
  assert.match(schedulingPanelSource, /Complete/);
  assert.match(dailyApiSource, /updateRecurringDailySchedule/);
  assert.match(dailyApiSource, /\/recurring/);
  assert.match(schedulingPanelSource, /Delete this daily shift\?/);
  assert.match(schedulingPanelSource, /Keep Shift/);
  assert.match(schedulingPanelSource, /Completed shifts and operational attendance history must be preserved/);
  assert.match(schedulingPanelSource, /Future recurring occurrences will not be changed/);
  assert.match(schedulingPanelSource, /Shift start time and end time cannot be identical/);
  // Regression guard: legacy weekly timetable must be removed from WorkerDashboard schedule tab
  assert.doesNotMatch(workerDashSource, /Weekly Recurring Schedule & Shift Rules/);
  assert.doesNotMatch(workerDashSource, /Standard weekly recurring schedule applies/);
  assert.doesNotMatch(workerDashSource, /Standard Recurring Weekly Timetable/);
  assert.doesNotMatch(workerDashSource, /'07:00 - 14:00'/);
  // Fleet Monitoring & GPS Telemetry console polish
  assert.match(supervisorDashSource, /Fleet Monitoring &amp; GPS Telemetry/);
  assert.match(supervisorDashSource, /Total Vehicles Monitored/);
  assert.match(supervisorDashSource, /Fresh Signals/);
  assert.match(supervisorDashSource, /Stale Signals/);
  assert.match(supervisorDashSource, /No Signal/);
  assert.match(supervisorDashSource, /On-Duty Vehicles/);
  assert.match(supervisorDashSource, /Demonstration platform &middot; No live BBMP GPS integration\./);
  // Navigation bug regression guard: all tab buttons must use goToTab (updating both state and URL ?tab=)
  assert.match(supervisorDashSource, /const goToTab = useCallback/);
  assert.match(supervisorDashSource, /Daily Schedules/);
  assert.match(supervisorDashSource, /Attendance &amp; Roll-Call/);
  assert.match(supervisorDashSource, /Fleet Monitoring/);
  assert.doesNotMatch(supervisorDashSource, /onClick=\{\(\) => setActiveTab\(/);
  assert.doesNotMatch(supervisorDashSource, /\[searchParams,\s*activeTab\]/);
  // Edit Profile entry point wired consistently across Driver, Worker, and Officer dashboards
  const editProfileModalSource = fs.readFileSync(
    path.join(__dirname, 'src/components/dashboard/EditProfileModal.tsx'),
    'utf8'
  );
  const citizenBannerSource = fs.readFileSync(
    path.join(__dirname, 'src/components/dashboard/CitizenBanner.tsx'),
    'utf8'
  );
  assert.match(citizenBannerSource, /onEditProfile/);
  assert.match(citizenBannerSource, /Edit Profile/);
  assert.match(driverDashSource, /EditProfileModal/);
  assert.match(workerDashSource, /EditProfileModal/);
  assert.match(supervisorDashSource, /EditProfileModal/);
  assert.match(supervisorDashSource, /activeTab === 'profile'/);
  assert.doesNotMatch(driverDashSource, /onEditProfile=\{\(\) => setIsEditProfileOpen\(true\)\}/);
  assert.doesNotMatch(workerDashSource, /onEditProfile=\{\(\) => setIsEditProfileOpen\(true\)\}/);
  assert.doesNotMatch(supervisorDashSource, /onEditProfile=\{\(\) => setIsEditProfileOpen\(true\)\}/);
  assert.match(editProfileModalSource, /\/users\/me/);
  assert.match(editProfileModalSource, /Save Changes/);
  assert.match(editProfileModalSource, /createPortal\(/);
  assert.match(editProfileModalSource, /zIndex:\s*9999/);
  assert.doesNotMatch(editProfileModalSource, /ward_id:/);
  assert.doesNotMatch(editProfileModalSource, /role:/);
});

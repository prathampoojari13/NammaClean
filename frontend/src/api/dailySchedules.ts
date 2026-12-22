import { apiClient } from './client';

export type DailyScheduleStatus =
  | 'DRAFT'
  | 'PUBLISHED'
  | 'IN_PROGRESS'
  | 'COMPLETED'
  | 'CANCELLED';

export interface DailyScheduleWorkerItem {
  id: string;
  worker_id: string;
  worker_name: string | null;
  worker_email: string | null;
  official_id: string | null;
  assigned_at: string;
}

export interface DailyScheduleItem {
  id: string;
  ward_id: string;
  ward_name: string | null;
  ward_code: string | null;
  work_date: string;
  shift_start_time: string;
  shift_end_time: string;
  is_overnight: boolean;
  is_recurring?: boolean;
  recurrence_end_date?: string | null;
  recurrence_days_of_week?: number[] | null;
  parent_schedule_id?: string | null;
  check_in_opens_at?: string | null;
  check_in_closes_at?: string | null;
  check_in_window_state?: 'NOT_OPEN' | 'OPEN' | 'EXPIRED' | 'CLOSED';
  is_expired?: boolean;
  driver_id: string | null;
  driver_name: string | null;
  driver_email: string | null;
  vehicle_id: string | null;
  vehicle_registration: string | null;
  vehicle_type: string | null;
  route_id: string | null;
  route_name: string | null;
  route_code: string | null;
  muster_point_id: string | null;
  muster_point_name: string | null;
  status: DailyScheduleStatus;
  notes: string | null;
  created_by: string | null;
  published_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  cancelled_at: string | null;
  created_at: string;
  updated_at: string;
  workers: DailyScheduleWorkerItem[];
  attendance_linked_count: number;
}

export interface DailyScheduleListResponse {
  items: DailyScheduleItem[];
  total: number;
}

export interface DailyScheduleCreatePayload {
  ward_id: string;
  work_date: string;
  shift_start_time: string;
  shift_end_time: string;
  driver_id?: string | null;
  vehicle_id?: string | null;
  route_id?: string | null;
  muster_point_id?: string | null;
  worker_ids?: string[];
  notes?: string | null;
  is_recurring?: boolean;
  recurrence_end_date?: string | null;
  recurrence_days_of_week?: number[] | null;
}

export interface DailyScheduleUpdatePayload {
  work_date?: string;
  shift_start_time?: string;
  shift_end_time?: string;
  driver_id?: string | null;
  vehicle_id?: string | null;
  route_id?: string | null;
  muster_point_id?: string | null;
  worker_ids?: string[];
  notes?: string | null;
  is_recurring?: boolean;
  recurrence_end_date?: string | null;
  recurrence_days_of_week?: number[] | null;
}

export interface ResourceAvailabilityItem {
  id: string;
  full_name: string | null;
  email: string;
  official_id: string | null;
  role: string;
  assigned_schedule_count: number;
}

export interface VehicleAvailabilityItem {
  id: string;
  registration_number: string;
  vehicle_type: string;
  status: string;
  assigned_schedule_count: number;
}

export interface RouteOptionItem {
  id: string;
  name: string;
  route_code: string | null;
  is_active: boolean;
}

export interface MusterPointOptionItem {
  id: string;
  name: string;
  geofence_radius_meters: number;
  is_active: boolean;
}

export interface DailyScheduleAvailabilityResponse {
  ward_id: string;
  work_date: string;
  drivers: ResourceAvailabilityItem[];
  workers: ResourceAvailabilityItem[];
  vehicles: VehicleAvailabilityItem[];
  routes: RouteOptionItem[];
  muster_points: MusterPointOptionItem[];
}

export async function fetchDailySchedules(params?: {
  ward_id?: string;
  work_date?: string;
  work_date_from?: string;
  work_date_to?: string;
  status?: DailyScheduleStatus | '';
}): Promise<DailyScheduleListResponse> {
  const qs = new URLSearchParams();
  if (params?.ward_id) qs.set('ward_id', params.ward_id);
  if (params?.work_date) qs.set('work_date', params.work_date);
  if (params?.work_date_from) qs.set('work_date_from', params.work_date_from);
  if (params?.work_date_to) qs.set('work_date_to', params.work_date_to);
  if (params?.status) qs.set('status', params.status);
  const query = qs.toString();
  return apiClient.get<DailyScheduleListResponse>(
    query ? `/daily-schedules?${query}` : '/daily-schedules'
  );
}

export async function fetchMyDailySchedules(params?: {
  work_date?: string;
  work_date_from?: string;
  work_date_to?: string;
}): Promise<DailyScheduleListResponse> {
  const qs = new URLSearchParams();
  if (params?.work_date) qs.set('work_date', params.work_date);
  if (params?.work_date_from) qs.set('work_date_from', params.work_date_from);
  if (params?.work_date_to) qs.set('work_date_to', params.work_date_to);
  const query = qs.toString();
  return apiClient.get<DailyScheduleListResponse>(
    query ? `/daily-schedules/me?${query}` : '/daily-schedules/me'
  );
}

export async function fetchDailyScheduleAvailability(
  wardId: string,
  workDate: string
): Promise<DailyScheduleAvailabilityResponse> {
  const qs = new URLSearchParams({ ward_id: wardId, work_date: workDate });
  return apiClient.get<DailyScheduleAvailabilityResponse>(
    `/daily-schedules/availability?${qs.toString()}`
  );
}

export async function createDailySchedule(
  payload: DailyScheduleCreatePayload
): Promise<DailyScheduleItem> {
  return apiClient.post<DailyScheduleItem>('/daily-schedules', payload);
}

export async function updateDailySchedule(
  scheduleId: string,
  payload: DailyScheduleUpdatePayload
): Promise<DailyScheduleItem> {
  return apiClient.patch<DailyScheduleItem>(`/daily-schedules/${scheduleId}`, payload);
}

export async function publishDailySchedule(scheduleId: string): Promise<DailyScheduleItem> {
  return apiClient.post<DailyScheduleItem>(`/daily-schedules/${scheduleId}/publish`);
}

export async function startDailySchedule(scheduleId: string): Promise<DailyScheduleItem> {
  return apiClient.post<DailyScheduleItem>(`/daily-schedules/${scheduleId}/start`);
}

export async function completeDailySchedule(scheduleId: string): Promise<DailyScheduleItem> {
  return apiClient.post<DailyScheduleItem>(`/daily-schedules/${scheduleId}/complete`);
}

export async function cancelDailySchedule(
  scheduleId: string,
  reason?: string
): Promise<DailyScheduleItem> {
  const payload = reason && reason.trim() ? { reason: reason.trim() } : {};
  return apiClient.post<DailyScheduleItem>(`/daily-schedules/${scheduleId}/cancel`, payload);
}

export async function deleteDailySchedule(
  scheduleId: string
): Promise<{ deleted: boolean; id: string }> {
  return apiClient.delete<{ deleted: boolean; id: string }>(`/daily-schedules/${scheduleId}`);
}

export interface DailyScheduleRecurringUpdatePayload {
  shift_start_time?: string;
  shift_end_time?: string;
  driver_id?: string | null;
  vehicle_id?: string | null;
  route_id?: string | null;
  muster_point_id?: string | null;
  worker_ids?: string[];
  notes?: string | null;
  is_recurring?: boolean;
  recurrence_end_date?: string | null;
  recurrence_days_of_week?: number[] | null;
  apply_to_future?: boolean;
}

export interface DailyScheduleRecurringUpdateResponse {
  schedule: DailyScheduleItem;
  updated_future_count: number;
  skipped_future_count: number;
  skipped_conflicts: string[];
}

export async function fetchDailySchedule(scheduleId: string): Promise<DailyScheduleItem> {
  return apiClient.get<DailyScheduleItem>(`/daily-schedules/${scheduleId}`);
}

export async function updateRecurringDailySchedule(
  scheduleId: string,
  payload: DailyScheduleRecurringUpdatePayload
): Promise<DailyScheduleRecurringUpdateResponse> {
  return apiClient.patch<DailyScheduleRecurringUpdateResponse>(
    `/daily-schedules/${scheduleId}/recurring`,
    payload
  );
}

export async function stopDailyScheduleRecurrence(
  scheduleId: string,
  effectiveDate?: string
): Promise<DailyScheduleItem> {
  const payload = effectiveDate ? { effective_date: effectiveDate } : {};
  return apiClient.post<DailyScheduleItem>(
    `/daily-schedules/${scheduleId}/stop-recurrence`,
    payload
  );
}

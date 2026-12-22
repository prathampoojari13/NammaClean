import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Calendar,
  CheckCircle2,
  Clock,
  Edit3,
  MapPin,
  Play,
  Plus,
  RefreshCw,
  Send,
  StopCircle,
  Trash2,
  Truck,
  Users,
  XCircle,
} from 'lucide-react';
import { Button } from '../ui/Button';
import { Alert } from '../ui/Alert';
import { Spinner } from '../ui/Spinner';
import {
  cancelDailySchedule,
  completeDailySchedule,
  createDailySchedule,
  deleteDailySchedule,
  fetchDailySchedule,
  fetchDailyScheduleAvailability,
  fetchDailySchedules,
  publishDailySchedule,
  startDailySchedule,
  stopDailyScheduleRecurrence,
  updateDailySchedule,
  updateRecurringDailySchedule,
  type DailyScheduleAvailabilityResponse,
  type DailyScheduleItem,
  type DailyScheduleStatus,
} from '../../api/dailySchedules';

interface WardOption {
  id: string;
  name: string;
}

interface DailyWorkforceSchedulingPanelProps {
  wardId: string;
  wardName?: string;
  wardsList?: WardOption[];
  onWardChange?: (wardId: string) => void;
}

function getTodayIso(): string {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

const STATUS_BADGE_STYLES: Record<DailyScheduleStatus, { bg: string; color: string; border: string }> = {
  DRAFT: { bg: '#F1F5F9', color: '#475569', border: '#CBD5E1' },
  PUBLISHED: { bg: '#DBEAFE', color: '#1D4ED8', border: '#93C5FD' },
  IN_PROGRESS: { bg: '#FEF3C7', color: '#B45309', border: '#FCD34D' },
  COMPLETED: { bg: '#DCFCE7', color: '#15803D', border: '#86EFAC' },
  CANCELLED: { bg: '#FEE2E2', color: '#B91C1C', border: '#FCA5A5' },
};

export const DailyWorkforceSchedulingPanel: React.FC<DailyWorkforceSchedulingPanelProps> = ({
  wardId,
  wardName,
  wardsList,
  onWardChange,
}) => {
  const [filterDate, setFilterDate] = useState<string>(getTodayIso());
  const [filterStatus, setFilterStatus] = useState<DailyScheduleStatus | ''>('');
  const [schedules, setSchedules] = useState<DailyScheduleItem[]>([]);
  const [availability, setAvailability] = useState<DailyScheduleAvailabilityResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DailyScheduleItem | null>(null);
  const [deleteErrorMsg, setDeleteErrorMsg] = useState<string | null>(null);

  // Form state
  const formRef = useRef<HTMLDivElement | null>(null);
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [editingScheduleId, setEditingScheduleId] = useState<string | null>(null);
  const [editingSchedule, setEditingSchedule] = useState<DailyScheduleItem | null>(null);
  const [editScope, setEditScope] = useState<'single' | 'recurring'>('single');
  const [applyToFuture, setApplyToFuture] = useState<boolean>(true);
  const [formErrorMsg, setFormErrorMsg] = useState<string | null>(null);
  const [workDate, setWorkDate] = useState<string>(getTodayIso());
  const [shiftStartTime, setShiftStartTime] = useState<string>('07:00');
  const [shiftEndTime, setShiftEndTime] = useState<string>('14:00');
  const [driverId, setDriverId] = useState<string>('');
  const [vehicleId, setVehicleId] = useState<string>('');
  const [routeId, setRouteId] = useState<string>('');
  const [musterPointId, setMusterPointId] = useState<string>('');
  const [selectedWorkerIds, setSelectedWorkerIds] = useState<string[]>([]);
  const [notes, setNotes] = useState<string>('');
  const [isRecurring, setIsRecurring] = useState<boolean>(false);
  const [recurrenceEndDate, setRecurrenceEndDate] = useState<string>('');
  const [recurrenceDays, setRecurrenceDays] = useState<number[]>([1, 2, 3, 4, 5, 6, 7]);

  const isOvernightPreview = shiftStartTime && shiftEndTime && shiftEndTime < shiftStartTime;

  const loadData = useCallback(async () => {
    if (!wardId) return;
    setIsLoading(true);
    setErrorMsg(null);
    try {
      const [schedRes, availRes] = await Promise.all([
        fetchDailySchedules({
          ward_id: wardId,
          work_date: filterDate || undefined,
          status: filterStatus,
        }),
        fetchDailyScheduleAvailability(wardId, filterDate || getTodayIso()),
      ]);
      setSchedules(schedRes.items);
      setAvailability(availRes);
    } catch (err: any) {
      setErrorMsg(err?.detail || err?.response?.data?.detail || err?.message || 'Failed to load daily schedules.');
    } finally {
      setIsLoading(false);
    }
  }, [wardId, filterDate, filterStatus]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const resetForm = () => {
    setEditingScheduleId(null);
    setEditingSchedule(null);
    setEditScope('single');
    setApplyToFuture(true);
    setFormErrorMsg(null);
    setWorkDate(filterDate || getTodayIso());
    setShiftStartTime('07:00');
    setShiftEndTime('14:00');
    setDriverId('');
    setVehicleId('');
    setRouteId('');
    setMusterPointId('');
    setSelectedWorkerIds([]);
    setNotes('');
    setIsRecurring(false);
    setRecurrenceEndDate('');
    setRecurrenceDays([1, 2, 3, 4, 5, 6, 7]);
  };

  const openCreateForm = () => {
    resetForm();
    setIsFormOpen(true);
    setErrorMsg(null);
    setSuccessMsg(null);
  };

  const openEditForm = (item: DailyScheduleItem, mode: 'single' | 'recurring' = 'single') => {
    if (mode === 'recurring') {
      if (!item.is_recurring || item.status === 'CANCELLED') {
        setErrorMsg('Only an active or completed recurring template can be edited as a recurring schedule.');
        return;
      }
    } else if (item.status !== 'DRAFT' && item.status !== 'PUBLISHED') {
      setErrorMsg(`Cannot edit a schedule in '${item.status.replace('_', ' ')}' status.`);
      return;
    }
    setEditingScheduleId(item.id);
    setEditingSchedule(item);
    setEditScope(mode);
    setApplyToFuture(true);
    setFormErrorMsg(null);
    setWorkDate(item.work_date);
    setShiftStartTime(item.shift_start_time);
    setShiftEndTime(item.shift_end_time);
    setDriverId(item.driver_id || '');
    setVehicleId(item.vehicle_id || '');
    setRouteId(item.route_id || '');
    setMusterPointId(item.muster_point_id || '');
    setSelectedWorkerIds(item.workers.map((w) => w.worker_id));
    setNotes(item.notes || '');
    setIsRecurring(Boolean(item.is_recurring));
    setRecurrenceEndDate(item.recurrence_end_date || '');
    setRecurrenceDays(
      item.recurrence_days_of_week && item.recurrence_days_of_week.length > 0
        ? item.recurrence_days_of_week
        : [1, 2, 3, 4, 5, 6, 7]
    );
    setIsFormOpen(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    window.setTimeout(() => {
      formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 0);
  };

  const toggleWorkerSelection = (wid: string) => {
    setSelectedWorkerIds((prev) =>
      prev.includes(wid) ? prev.filter((id) => id !== wid) : [...prev, wid]
    );
  };

  const handleSave = async (publishImmediately: boolean) => {
    if (isSubmitting) return;
    if (!workDate || !shiftStartTime || !shiftEndTime) {
      setFormErrorMsg('Work date, shift start time, and shift end time are required.');
      return;
    }
    if (shiftStartTime === shiftEndTime) {
      setFormErrorMsg('Shift start time and end time cannot be identical.');
      return;
    }
    if (isRecurring && recurrenceEndDate && recurrenceEndDate < workDate) {
      setFormErrorMsg('Recurrence end date cannot be before the shift work date.');
      return;
    }

    setIsSubmitting(true);
    setFormErrorMsg(null);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      let saved: DailyScheduleItem;
      if (editingScheduleId && editScope === 'recurring') {
        const recRes = await updateRecurringDailySchedule(editingScheduleId, {
          shift_start_time: shiftStartTime,
          shift_end_time: shiftEndTime,
          driver_id: driverId || null,
          vehicle_id: vehicleId || null,
          route_id: routeId || null,
          muster_point_id: musterPointId || null,
          worker_ids: selectedWorkerIds,
          notes: notes.trim() || null,
          is_recurring: isRecurring,
          recurrence_end_date: isRecurring && recurrenceEndDate ? recurrenceEndDate : null,
          recurrence_days_of_week: isRecurring ? recurrenceDays : null,
          apply_to_future: applyToFuture,
        });
        saved = recRes.schedule;
        const conflictNote =
          recRes.skipped_conflicts.length > 0
            ? ` Conflicts skipped on: ${recRes.skipped_conflicts.join(', ')}.`
            : '';
        setSuccessMsg(
          `Recurring schedule updated. ${recRes.updated_future_count} future occurrence(s) updated, ${recRes.skipped_future_count} skipped.${conflictNote}`
        );
        setIsFormOpen(false);
        resetForm();
        await loadData();
        return;
      } else if (editingScheduleId) {
        saved = await updateDailySchedule(editingScheduleId, {
          work_date: workDate,
          shift_start_time: shiftStartTime,
          shift_end_time: shiftEndTime,
          driver_id: driverId || null,
          vehicle_id: vehicleId || null,
          route_id: routeId || null,
          muster_point_id: musterPointId || null,
          worker_ids: selectedWorkerIds,
          notes: notes.trim() || null,
          is_recurring: isRecurring,
          recurrence_end_date: isRecurring && recurrenceEndDate ? recurrenceEndDate : null,
          recurrence_days_of_week: isRecurring ? recurrenceDays : null,
        });
      } else {
        saved = await createDailySchedule({
          ward_id: wardId,
          work_date: workDate,
          shift_start_time: shiftStartTime,
          shift_end_time: shiftEndTime,
          driver_id: driverId || null,
          vehicle_id: vehicleId || null,
          route_id: routeId || null,
          muster_point_id: musterPointId || null,
          worker_ids: selectedWorkerIds,
          notes: notes.trim() || null,
          is_recurring: isRecurring,
          recurrence_end_date: isRecurring && recurrenceEndDate ? recurrenceEndDate : null,
          recurrence_days_of_week: isRecurring ? recurrenceDays : null,
        });
      }

      if (publishImmediately && saved.status === 'DRAFT') {
        saved = await publishDailySchedule(saved.id);
        setSuccessMsg(`Schedule for ${saved.work_date} (${saved.shift_start_time}-${saved.shift_end_time}) saved and published.`);
      } else {
        setSuccessMsg(`Schedule for ${saved.work_date} (${saved.shift_start_time}-${saved.shift_end_time}) saved.`);
      }

      setIsFormOpen(false);
      resetForm();
      await loadData();
    } catch (err: any) {
      const msg = err?.detail || err?.response?.data?.detail || err?.message || 'Unable to save schedule.';
      setFormErrorMsg(msg);
      setErrorMsg(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  const openDeleteDialog = (item: DailyScheduleItem) => {
    setDeleteErrorMsg(null);
    setDeleteTarget(item);
  };

  const closeDeleteDialog = () => {
    if (isSubmitting) return;
    setDeleteTarget(null);
    setDeleteErrorMsg(null);
  };

  const confirmDeleteShift = async () => {
    if (!deleteTarget || isSubmitting) return;
    setIsSubmitting(true);
    setDeleteErrorMsg(null);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      await deleteDailySchedule(deleteTarget.id);
      const removedLabel = `${deleteTarget.work_date} (${deleteTarget.shift_start_time}–${deleteTarget.shift_end_time})`;
      setDeleteTarget(null);
      setSuccessMsg(`Draft shift ${removedLabel} deleted.`);
      await loadData();
    } catch (err: any) {
      const msg =
        err?.detail ||
        err?.response?.data?.detail ||
        err?.message ||
        'Unable to delete this shift.';
      setDeleteErrorMsg(msg);
      setErrorMsg(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  const canPermanentlyDelete = (sched: DailyScheduleItem) =>
    sched.status === 'DRAFT' && sched.attendance_linked_count === 0;

  const handleAction = async (
    action: 'publish' | 'start' | 'complete' | 'cancel' | 'delete' | 'stop-recurrence',
    scheduleId: string
  ) => {
    let cancelReason: string | undefined;
    let effectiveDate: string | undefined;

    if (action === 'cancel') {
      const confirmed = window.confirm(
        'Cancel this daily shift? Attendance history will be preserved.'
      );
      if (!confirmed) return;
      const entered = window.prompt('Optional cancellation reason (leave blank to skip):', '');
      if (entered === null) return;
      cancelReason = entered.trim() || undefined;
    } else if (action === 'delete') {
      const confirmed = window.confirm(
        'Permanently delete this draft schedule? This cannot be undone.'
      );
      if (!confirmed) return;
    } else if (action === 'stop-recurrence') {
      const confirmed = window.confirm(
        'Stop future recurring occurrences for this shift template? Past and existing occurrences will be preserved.'
      );
      if (!confirmed) return;
      const entered = window.prompt(
        'Effective end date (YYYY-MM-DD, leave blank for today IST):',
        getTodayIso()
      );
      if (entered === null) return;
      effectiveDate = entered.trim() || undefined;
    }

    setIsSubmitting(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      if (action === 'publish') {
        await publishDailySchedule(scheduleId);
        setSuccessMsg('Schedule published.');
      } else if (action === 'start') {
        await startDailySchedule(scheduleId);
        setSuccessMsg('Schedule started.');
      } else if (action === 'complete') {
        await completeDailySchedule(scheduleId);
        setSuccessMsg('Schedule completed.');
      } else if (action === 'cancel') {
        await cancelDailySchedule(scheduleId, cancelReason);
        setSuccessMsg('Schedule cancelled. Attendance history preserved.');
      } else if (action === 'delete') {
        await deleteDailySchedule(scheduleId);
        setSuccessMsg('Draft schedule deleted.');
      } else if (action === 'stop-recurrence') {
        await stopDailyScheduleRecurrence(scheduleId, effectiveDate);
        setSuccessMsg('Future recurring shift generation stopped.');
      }
      await loadData();
    } catch (err: any) {
      setErrorMsg(err?.detail || err?.response?.data?.detail || err?.message || `Failed to ${action} schedule.`);
    } finally {
      setIsSubmitting(false);
    }
  };

  const availableDriversCount = availability?.drivers.filter((d) => d.assigned_schedule_count === 0).length ?? 0;
  const availableWorkersCount = availability?.workers.filter((w) => w.assigned_schedule_count === 0).length ?? 0;
  const availableVehiclesCount = availability?.vehicles.filter((v) => v.assigned_schedule_count === 0).length ?? 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
      {/* Header & Controls */}
      <div
        style={{
          backgroundColor: '#FFFFFF',
          borderRadius: '16px',
          padding: '1.5rem',
          border: '1px solid #D5E3D7',
          boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '1rem',
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 750, color: '#183B2A' }}>
            Daily Workforce Scheduling
          </h2>
          <p style={{ margin: '0.25rem 0 0', fontSize: '0.88rem', color: '#5A7565' }}>
            Assign drivers, sanitation workers, vehicles, routes, and muster stations for {wardName || 'selected ward'}.
          </p>
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.75rem' }}>
          {wardsList && wardsList.length > 1 && onWardChange && (
            <select
              value={wardId}
              onChange={(e) => onWardChange(e.target.value)}
              aria-label="Select Ward"
              style={{
                padding: '0.5rem 0.75rem',
                borderRadius: '10px',
                border: '1px solid #CBD5E1',
                fontSize: '0.88rem',
                backgroundColor: '#FFFFFF',
              }}
            >
              {wardsList.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          )}

          <input
            type="date"
            value={filterDate}
            onChange={(e) => setFilterDate(e.target.value)}
            aria-label="Schedule Work Date"
            style={{
              padding: '0.5rem 0.75rem',
              borderRadius: '10px',
              border: '1px solid #CBD5E1',
              fontSize: '0.88rem',
            }}
          />

          <select
            value={filterStatus}
            onChange={(e) => setFilterStatus(e.target.value as DailyScheduleStatus | '')}
            aria-label="Filter Schedule Status"
            style={{
              padding: '0.5rem 0.75rem',
              borderRadius: '10px',
              border: '1px solid #CBD5E1',
              fontSize: '0.88rem',
              backgroundColor: '#FFFFFF',
            }}
          >
            <option value="">All Statuses</option>
            <option value="DRAFT">Draft</option>
            <option value="PUBLISHED">Published</option>
            <option value="IN_PROGRESS">In Progress</option>
            <option value="COMPLETED">Completed</option>
            <option value="CANCELLED">Cancelled</option>
          </select>

          <Button variant="secondary" onClick={loadData} disabled={isLoading}>
            <RefreshCw size={16} />
            Refresh
          </Button>

          <Button onClick={openCreateForm}>
            <Plus size={16} />
            New Daily Shift
          </Button>
        </div>
      </div>

      {/* Availability Summary Strip */}
      {availability && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
            gap: '0.85rem',
          }}
        >
          <div style={{ backgroundColor: '#FFFFFF', padding: '1rem 1.25rem', borderRadius: '14px', border: '1px solid #D5E3D7' }}>
            <div style={{ fontSize: '0.78rem', color: '#5A7565', fontWeight: 600 }}>Drivers Unassigned ({filterDate})</div>
            <div style={{ fontSize: '1.35rem', fontWeight: 800, color: '#183B2A', marginTop: '0.2rem' }}>
              {availableDriversCount} / {availability.drivers.length}
            </div>
          </div>
          <div style={{ backgroundColor: '#FFFFFF', padding: '1rem 1.25rem', borderRadius: '14px', border: '1px solid #D5E3D7' }}>
            <div style={{ fontSize: '0.78rem', color: '#5A7565', fontWeight: 600 }}>Workers Unassigned ({filterDate})</div>
            <div style={{ fontSize: '1.35rem', fontWeight: 800, color: '#183B2A', marginTop: '0.2rem' }}>
              {availableWorkersCount} / {availability.workers.length}
            </div>
          </div>
          <div style={{ backgroundColor: '#FFFFFF', padding: '1rem 1.25rem', borderRadius: '14px', border: '1px solid #D5E3D7' }}>
            <div style={{ fontSize: '0.78rem', color: '#5A7565', fontWeight: 600 }}>Vehicles Unassigned ({filterDate})</div>
            <div style={{ fontSize: '1.35rem', fontWeight: 800, color: '#183B2A', marginTop: '0.2rem' }}>
              {availableVehiclesCount} / {availability.vehicles.length}
            </div>
          </div>
          <div style={{ backgroundColor: '#FFFFFF', padding: '1rem 1.25rem', borderRadius: '14px', border: '1px solid #D5E3D7' }}>
            <div style={{ fontSize: '0.78rem', color: '#5A7565', fontWeight: 600 }}>Shifts Scheduled</div>
            <div style={{ fontSize: '1.35rem', fontWeight: 800, color: '#1B4D3E', marginTop: '0.2rem' }}>
              {schedules.length}
            </div>
          </div>
        </div>
      )}

      {errorMsg && <Alert type="danger">{errorMsg}</Alert>}
      {successMsg && <Alert type="success">{successMsg}</Alert>}

      {/* Create / Edit Form */}
      {isFormOpen && (
        <div
          ref={formRef}
          role="region"
          aria-label={
            editingScheduleId
              ? editScope === 'recurring'
                ? 'Edit Recurring Schedule'
                : 'Edit Shift'
              : 'Create Daily Work Schedule'
          }
          style={{
            backgroundColor: '#FFFFFF',
            borderRadius: '16px',
            padding: '1.5rem',
            border: editingScheduleId && editScope === 'recurring'
              ? '2px solid #6D28D9'
              : '2px solid #1B4D3E',
            boxShadow: editingScheduleId && editScope === 'recurring'
              ? '0 6px 20px rgba(109, 40, 217, 0.12)'
              : '0 6px 20px rgba(27, 77, 62, 0.08)',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
            <h3
              style={{
                margin: 0,
                fontSize: '1.1rem',
                fontWeight: 750,
                color: editingScheduleId && editScope === 'recurring' ? '#5B21B6' : '#183B2A',
              }}
            >
              {editingScheduleId
                ? editScope === 'recurring'
                  ? 'Edit Recurring Schedule'
                  : `Edit Shift (${editingSchedule?.status.replace('_', ' ') || 'DRAFT'})`
                : 'Create Daily Work Schedule'}
            </h3>
            <button
              type="button"
              onClick={() => setIsFormOpen(false)}
              disabled={isSubmitting}
              style={{
                background: 'transparent',
                border: 'none',
                color: '#64748B',
                cursor: 'pointer',
                fontWeight: 600,
              }}
            >
              Close
            </button>
          </div>

          {editingSchedule && editScope === 'recurring' && (
            <div style={{ marginBottom: '1rem', padding: '0.7rem 0.9rem', borderRadius: '10px', backgroundColor: '#F5F3FF', border: '1px solid #DDD6FE', color: '#5B21B6', fontSize: '0.82rem' }}>
              <strong>Recurring Template ({editingSchedule.work_date} &bull; {editingSchedule.status.replace('_', ' ')}):</strong>{' '}
              Updating this template sets defaults for future generated shifts. Completed historical shifts, in-progress shifts, cancelled shifts, and linked attendance records are never modified.
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', marginTop: '0.45rem', fontWeight: 700, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={applyToFuture}
                  onChange={(e) => setApplyToFuture(e.target.checked)}
                />
                Apply changes to eligible future shifts (DRAFT/PUBLISHED without attendance or conflicts)
              </label>
            </div>
          )}
          {editingSchedule?.status === 'PUBLISHED' && editScope === 'single' && (
            <div style={{ marginBottom: '1rem', padding: '0.65rem 0.85rem', borderRadius: '10px', backgroundColor: '#EFF6FF', border: '1px solid #BFDBFE', color: '#1E40AF', fontSize: '0.82rem' }}>
              Editing a <strong>PUBLISHED</strong> shift keeps its published status and revalidates all assignments and scheduling conflicts. Linked attendance records are never modified.
            </div>
          )}
          {editingSchedule && editScope === 'single' && !editingSchedule.is_recurring && editingSchedule.parent_schedule_id && (
            <div style={{ marginBottom: '1rem', padding: '0.65rem 0.85rem', borderRadius: '10px', backgroundColor: '#FFFBEB', border: '1px solid #FDE68A', color: '#92400E', fontSize: '0.82rem', display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '0.6rem' }}>
              <span>
                <strong>Scope:</strong> Edit this occurrence only ({editingSchedule.work_date}). Future recurring occurrences will not be changed.
              </span>
              <Button
                variant="secondary"
                disabled={isSubmitting}
                onClick={async () => {
                  if (!editingSchedule.parent_schedule_id) return;
                  try {
                    const parent = await fetchDailySchedule(editingSchedule.parent_schedule_id);
                    openEditForm(parent, 'recurring');
                  } catch (err: any) {
                    setFormErrorMsg(err?.detail || 'Unable to load parent recurring schedule.');
                  }
                }}
                style={{ fontSize: '0.78rem', padding: '4px 10px' }}
              >
                Edit Recurring Schedule Instead
              </Button>
            </div>
          )}
          {formErrorMsg && (
            <div style={{ marginBottom: '1rem' }}>
              <Alert type="danger">{formErrorMsg}</Alert>
            </div>
          )}

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
              gap: '1rem',
            }}
          >
            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Work Date *
              </label>
              <input
                type="date"
                value={workDate}
                onChange={(e) => setWorkDate(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1' }}
              />
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Shift Start Time (IST) *
              </label>
              <input
                type="time"
                value={shiftStartTime}
                onChange={(e) => setShiftStartTime(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1' }}
              />
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Shift End Time (IST) *
              </label>
              <input
                type="time"
                value={shiftEndTime}
                onChange={(e) => setShiftEndTime(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1' }}
              />
              {isOvernightPreview && (
                <div style={{ fontSize: '0.75rem', color: '#B45309', marginTop: '0.25rem', fontWeight: 600 }}>
                  Overnight shift (ends next calendar day)
                </div>
              )}
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Assigned Driver
              </label>
              <select
                value={driverId}
                onChange={(e) => setDriverId(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', backgroundColor: '#FFFFFF' }}
              >
                <option value="">-- Optional / Unassigned --</option>
                {availability?.drivers.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.full_name || d.email}
                    {d.assigned_schedule_count > 0 ? ` (${d.assigned_schedule_count} shift today)` : ''}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Assigned Vehicle
              </label>
              <select
                value={vehicleId}
                onChange={(e) => setVehicleId(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', backgroundColor: '#FFFFFF' }}
              >
                <option value="">-- Optional / Unassigned --</option>
                {availability?.vehicles.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.registration_number} ({v.vehicle_type})
                    {v.assigned_schedule_count > 0 ? ` [${v.assigned_schedule_count} shift]` : ''}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Collection Route
              </label>
              <select
                value={routeId}
                onChange={(e) => setRouteId(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', backgroundColor: '#FFFFFF' }}
              >
                <option value="">-- Optional / Unassigned --</option>
                {availability?.routes.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} {r.route_code ? `(${r.route_code})` : ''}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
                Muster Station
              </label>
              <select
                value={musterPointId}
                onChange={(e) => setMusterPointId(e.target.value)}
                style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', backgroundColor: '#FFFFFF' }}
              >
                <option value="">-- Optional / Default Ward Muster --</option>
                {availability?.muster_points.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} ({m.geofence_radius_meters}m)
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Sanitation Workers Multi-Select */}
          <div style={{ marginTop: '1rem' }}>
            <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.5rem' }}>
              Sanitation Workers ({selectedWorkerIds.length} selected)
            </label>
            {availability && availability.workers.length > 0 ? (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))',
                  gap: '0.5rem',
                  maxHeight: '180px',
                  overflowY: 'auto',
                  padding: '0.75rem',
                  borderRadius: '12px',
                  border: '1px solid #E2E8F0',
                  backgroundColor: '#F8FAFC',
                }}
              >
                {availability.workers.map((w) => {
                  const checked = selectedWorkerIds.includes(w.id);
                  return (
                    <label
                      key={w.id}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '0.5rem',
                        padding: '0.45rem 0.6rem',
                        borderRadius: '8px',
                        backgroundColor: checked ? '#E8F5E9' : '#FFFFFF',
                        border: checked ? '1px solid #1B4D3E' : '1px solid #E2E8F0',
                        cursor: 'pointer',
                        fontSize: '0.83rem',
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleWorkerSelection(w.id)}
                      />
                      <span style={{ fontWeight: 600, color: '#183B2A' }}>
                        {w.full_name || w.email}
                      </span>
                      {w.assigned_schedule_count > 0 && (
                        <span style={{ fontSize: '0.72rem', color: '#B45309', marginLeft: 'auto' }}>
                          ({w.assigned_schedule_count} shift)
                        </span>
                      )}
                    </label>
                  );
                })}
              </div>
            ) : (
              <div style={{ fontSize: '0.83rem', color: '#64748B' }}>
                No active sanitation workers assigned to this ward.
              </div>
            )}
          </div>

          {(!editingScheduleId || editScope === 'recurring') && (
          <div style={{ marginTop: '1rem', padding: '0.85rem 1rem', borderRadius: '12px', backgroundColor: editScope === 'recurring' ? '#F5F3FF' : '#F8FAFC', border: editScope === 'recurring' ? '1px solid #DDD6FE' : '1px solid #E2E8F0' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.86rem', fontWeight: 700, color: '#183B2A', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={isRecurring}
                onChange={(e) => setIsRecurring(e.target.checked)}
              />
              Repeat Daily (Recurring Shift Template)
            </label>
            {isRecurring && (
              <div style={{ marginTop: '0.75rem', display: 'flex', flexWrap: 'wrap', gap: '1rem', alignItems: 'center' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 600, color: '#475569', marginBottom: '0.25rem' }}>
                    Recurrence End Date (optional)
                  </label>
                  <input
                    type="date"
                    value={recurrenceEndDate}
                    min={workDate}
                    onChange={(e) => setRecurrenceEndDate(e.target.value)}
                    style={{ padding: '0.45rem 0.65rem', borderRadius: '8px', border: '1px solid #CBD5E1', fontSize: '0.84rem' }}
                  />
                </div>
                <div>
                  <div style={{ fontSize: '0.78rem', fontWeight: 600, color: '#475569', marginBottom: '0.25rem' }}>
                    Active Days (IST)
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem' }}>
                    {[
                      { id: 1, label: 'Mon' },
                      { id: 2, label: 'Tue' },
                      { id: 3, label: 'Wed' },
                      { id: 4, label: 'Thu' },
                      { id: 5, label: 'Fri' },
                      { id: 6, label: 'Sat' },
                      { id: 7, label: 'Sun' },
                    ].map((day) => {
                      const active = recurrenceDays.includes(day.id);
                      return (
                        <button
                          key={day.id}
                          type="button"
                          onClick={() =>
                            setRecurrenceDays((prev) =>
                              prev.includes(day.id)
                                ? prev.length > 1
                                  ? prev.filter((d) => d !== day.id)
                                  : prev
                                : [...prev, day.id].sort((a, b) => a - b)
                            )
                          }
                          style={{
                            padding: '0.28rem 0.55rem',
                            borderRadius: '8px',
                            fontSize: '0.76rem',
                            fontWeight: 700,
                            border: active ? '1px solid #1B4D3E' : '1px solid #CBD5E1',
                            backgroundColor: active ? '#1B4D3E' : '#FFFFFF',
                            color: active ? '#FFFFFF' : '#475569',
                            cursor: 'pointer',
                          }}
                        >
                          {day.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}
          </div>
          )}

          <div style={{ marginTop: '1rem' }}>
            <label style={{ display: 'block', fontSize: '0.82rem', fontWeight: 600, color: '#334155', marginBottom: '0.35rem' }}>
              Shift Notes
            </label>
            <textarea
              rows={2}
              maxLength={500}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Optional instructions for driver or sanitation crew..."
              style={{ width: '100%', padding: '0.55rem 0.75rem', borderRadius: '10px', border: '1px solid #CBD5E1', fontFamily: 'inherit' }}
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.75rem', marginTop: '1.25rem', flexWrap: 'wrap' }}>
            <Button variant="secondary" onClick={() => setIsFormOpen(false)} disabled={isSubmitting}>
              Cancel
            </Button>
            {editingScheduleId ? (
              <>
                <Button
                  onClick={() => handleSave(false)}
                  disabled={isSubmitting}
                  style={
                    editScope === 'recurring'
                      ? { backgroundColor: '#6D28D9', borderColor: '#6D28D9', color: '#FFFFFF' }
                      : undefined
                  }
                >
                  {isSubmitting
                    ? 'Saving...'
                    : editScope === 'recurring'
                      ? 'Save Recurring Schedule'
                      : 'Save Changes'}
                </Button>
                {editScope === 'single' && editingSchedule?.status === 'DRAFT' && (
                  <Button onClick={() => handleSave(true)} disabled={isSubmitting}>
                    <Send size={15} />
                    Save &amp; Publish
                  </Button>
                )}
              </>
            ) : (
              <>
                <Button variant="secondary" onClick={() => handleSave(false)} disabled={isSubmitting}>
                  {isSubmitting ? 'Saving...' : 'Save Draft'}
                </Button>
                <Button onClick={() => handleSave(true)} disabled={isSubmitting}>
                  <Send size={15} />
                  Save &amp; Publish
                </Button>
              </>
            )}
          </div>
        </div>
      )}

      {/* Schedule List */}
      {isLoading ? (
        <div style={{ display: 'flex', justifyContent: 'center', padding: '2rem' }}>
          <Spinner />
        </div>
      ) : schedules.length === 0 ? (
        <div
          style={{
            backgroundColor: '#FFFFFF',
            borderRadius: '16px',
            padding: '2.5rem',
            textAlign: 'center',
            border: '1px dashed #CBD5E1',
            color: '#64748B',
          }}
        >
          <Calendar size={32} color="#94A3B8" style={{ marginBottom: '0.5rem' }} />
          <div style={{ fontWeight: 700, color: '#334155', marginBottom: '0.25rem' }}>
            No daily schedules found for {filterDate || 'the selected filter'}
          </div>
          <div style={{ fontSize: '0.85rem' }}>
            Click &ldquo;New Daily Shift&rdquo; to assign a driver, vehicle, route, muster station, and sanitation crew.
          </div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
          {schedules.map((sched) => {
            const badge = STATUS_BADGE_STYLES[sched.status];
            const canEdit = sched.status === 'DRAFT' || sched.status === 'PUBLISHED';
            const canCancel = sched.status === 'DRAFT' || sched.status === 'PUBLISHED' || sched.status === 'IN_PROGRESS';

            return (
              <div
                key={sched.id}
                style={{
                  backgroundColor: '#FFFFFF',
                  borderRadius: '16px',
                  padding: '1.25rem 1.5rem',
                  border: '1px solid #D5E3D7',
                  boxShadow: '0 2px 6px rgba(0,0,0,0.03)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '0.85rem',
                }}
              >
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem' }}>
                  <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.65rem' }}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem', fontWeight: 750, color: '#183B2A', fontSize: '1rem' }}>
                      <Clock size={16} color="#1B4D3E" />
                      {sched.work_date} &bull; {sched.shift_start_time} &ndash; {sched.shift_end_time}
                    </span>
                    {sched.is_overnight && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#FEF3C7', color: '#92400E' }}>
                        Overnight
                      </span>
                    )}
                    {sched.is_recurring && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#EDE9FE', color: '#6D28D9' }}>
                        Recurring Template
                      </span>
                    )}
                    {!sched.is_recurring && sched.parent_schedule_id && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#E0F2FE', color: '#0369A1' }}>
                        Daily Occurrence
                      </span>
                    )}
                    {sched.check_in_window_state === 'OPEN' && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#DCFCE7', color: '#166534' }}>
                        Check-in Open (30m)
                      </span>
                    )}
                    {sched.check_in_window_state === 'NOT_OPEN' && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#F1F5F9', color: '#475569' }}>
                        Check-in Not Open
                      </span>
                    )}
                    {sched.check_in_window_state === 'EXPIRED' && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.2rem 0.55rem', borderRadius: '999px', backgroundColor: '#FEE2E2', color: '#991B1B' }}>
                        Window Expired
                      </span>
                    )}
                    <span
                      style={{
                        fontSize: '0.75rem',
                        fontWeight: 700,
                        padding: '0.22rem 0.65rem',
                        borderRadius: '999px',
                        backgroundColor: badge.bg,
                        color: badge.color,
                        border: `1px solid ${badge.border}`,
                      }}
                    >
                      {sched.status.replace('_', ' ')}
                    </span>
                    {sched.attendance_linked_count > 0 && (
                      <span style={{ fontSize: '0.75rem', fontWeight: 600, color: '#15803D', backgroundColor: '#F0FDF4', padding: '0.2rem 0.55rem', borderRadius: '999px', border: '1px solid #BBF7D0' }}>
                        {sched.attendance_linked_count} checked in
                      </span>
                    )}
                  </div>

                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
                    {canEdit && (
                      <Button variant="secondary" onClick={() => openEditForm(sched)} disabled={isSubmitting}>
                        <Edit3 size={14} />
                        Edit Shift
                      </Button>
                    )}
                    {sched.status === 'DRAFT' && (
                      <Button onClick={() => handleAction('publish', sched.id)} disabled={isSubmitting}>
                        <Send size={14} />
                        Publish
                      </Button>
                    )}
                    {sched.status === 'PUBLISHED' && (
                      <Button onClick={() => handleAction('start', sched.id)} disabled={isSubmitting}>
                        <Play size={14} />
                        Start Shift
                      </Button>
                    )}
                    {sched.status === 'IN_PROGRESS' && (
                      <Button onClick={() => handleAction('complete', sched.id)} disabled={isSubmitting}>
                        <CheckCircle2 size={14} />
                        Complete
                      </Button>
                    )}
                    {((sched.is_recurring && sched.status !== 'CANCELLED') || (!sched.is_recurring && sched.parent_schedule_id)) && (
                      <Button
                        variant="secondary"
                        onClick={async () => {
                          if (sched.is_recurring) {
                            openEditForm(sched, 'recurring');
                            return;
                          }
                          if (!sched.parent_schedule_id) return;
                          try {
                            const parent = await fetchDailySchedule(sched.parent_schedule_id);
                            openEditForm(parent, 'recurring');
                          } catch (err: any) {
                            setErrorMsg(err?.detail || 'Unable to load parent recurring schedule.');
                          }
                        }}
                        disabled={isSubmitting}
                        style={{
                          borderColor: '#C4B5FD',
                          color: '#5B21B6',
                          backgroundColor: '#F5F3FF',
                        }}
                      >
                        <Edit3 size={14} />
                        Edit Recurring Schedule
                      </Button>
                    )}
                    {sched.is_recurring && sched.status !== 'CANCELLED' && (
                      <Button
                        variant="secondary"
                        onClick={() => handleAction('stop-recurrence', sched.id)}
                        disabled={isSubmitting}
                      >
                        <StopCircle size={14} />
                        Stop Recurrence
                      </Button>
                    )}
                    {canCancel && (
                      <Button variant="secondary" onClick={() => handleAction('cancel', sched.id)} disabled={isSubmitting}>
                        <XCircle size={14} />
                        Cancel Shift
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      onClick={() => openDeleteDialog(sched)}
                      disabled={isSubmitting}
                      style={{
                        borderColor: '#FCA5A5',
                        color: '#B91C1C',
                        backgroundColor: '#FEF2F2',
                      }}
                    >
                      <Trash2 size={14} />
                      Delete Shift
                    </Button>
                  </div>
                </div>

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
                    gap: '0.75rem',
                    fontSize: '0.85rem',
                  }}
                >
                  <div>
                    <div style={{ color: '#64748B', fontSize: '0.75rem', fontWeight: 600 }}>Driver</div>
                    <div style={{ fontWeight: 700, color: '#1E293B' }}>
                      {sched.driver_name || sched.driver_email || 'Unassigned'}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: '#64748B', fontSize: '0.75rem', fontWeight: 600 }}>Vehicle</div>
                    <div style={{ fontWeight: 700, color: '#1E293B', display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <Truck size={14} color="#1B4D3E" />
                      {sched.vehicle_registration
                        ? `${sched.vehicle_registration} (${sched.vehicle_type || ''})`
                        : 'Unassigned'}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: '#64748B', fontSize: '0.75rem', fontWeight: 600 }}>Collection Route</div>
                    <div style={{ fontWeight: 700, color: '#1E293B' }}>
                      {sched.route_name
                        ? `${sched.route_name}${sched.route_code ? ` (${sched.route_code})` : ''}`
                        : 'Unassigned'}
                    </div>
                  </div>
                  <div>
                    <div style={{ color: '#64748B', fontSize: '0.75rem', fontWeight: 600 }}>Muster Station</div>
                    <div style={{ fontWeight: 700, color: '#1E293B', display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <MapPin size={14} color="#1B4D3E" />
                      {sched.muster_point_name || 'Default Ward Muster'}
                    </div>
                  </div>
                </div>

                <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.45rem', fontSize: '0.82rem' }}>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', fontWeight: 600, color: '#475569' }}>
                    <Users size={14} />
                    Crew ({sched.workers.length}):
                  </span>
                  {sched.workers.length === 0 ? (
                    <span style={{ color: '#94A3B8' }}>No sanitation workers assigned</span>
                  ) : (
                    sched.workers.map((w) => (
                      <span
                        key={w.id}
                        style={{
                          padding: '0.2rem 0.55rem',
                          borderRadius: '999px',
                          backgroundColor: '#F1F5F9',
                          color: '#1E293B',
                          fontWeight: 600,
                        }}
                      >
                        {w.worker_name || w.worker_email}
                      </span>
                    ))
                  )}
                </div>

                {sched.notes && (
                  <div style={{ fontSize: '0.82rem', color: '#475569', backgroundColor: '#F8FAFC', padding: '0.55rem 0.75rem', borderRadius: '8px' }}>
                    <strong>Notes:</strong> {sched.notes}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Delete Shift Confirmation / History Protection Dialog */}
      {deleteTarget && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="delete-shift-dialog-title"
          style={{
            position: 'fixed',
            inset: 0,
            backgroundColor: 'rgba(15, 23, 42, 0.5)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '1rem',
            zIndex: 1000,
          }}
        >
          <div
            style={{
              backgroundColor: '#FFFFFF',
              borderRadius: '16px',
              padding: '1.5rem',
              width: 'min(100%, 480px)',
              boxShadow: '0 20px 50px rgba(15, 23, 42, 0.25)',
              border: '1px solid #E2E8F0',
              display: 'flex',
              flexDirection: 'column',
              gap: '1rem',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
              <div
                style={{
                  padding: '8px',
                  borderRadius: '10px',
                  backgroundColor: '#FEE2E2',
                  color: '#B91C1C',
                }}
              >
                <Trash2 size={18} />
              </div>
              <h3
                id="delete-shift-dialog-title"
                style={{ margin: 0, fontSize: '1.1rem', fontWeight: 750, color: '#0F172A' }}
              >
                {canPermanentlyDelete(deleteTarget)
                  ? 'Delete this daily shift?'
                  : 'Shift cannot be permanently deleted'}
              </h3>
            </div>

            <div
              style={{
                backgroundColor: '#F8FAFC',
                borderRadius: '12px',
                border: '1px solid #E2E8F0',
                padding: '0.85rem 1rem',
                fontSize: '0.85rem',
                display: 'flex',
                flexDirection: 'column',
                gap: '0.35rem',
                color: '#334155',
              }}
            >
              <div>
                <strong>Date &amp; Time:</strong> {deleteTarget.work_date} &bull;{' '}
                {deleteTarget.shift_start_time} – {deleteTarget.shift_end_time} IST
              </div>
              <div>
                <strong>Status:</strong> {deleteTarget.status.replace('_', ' ')}
              </div>
              <div>
                <strong>Driver:</strong>{' '}
                {deleteTarget.driver_name || deleteTarget.driver_email || 'Unassigned'}
              </div>
              <div>
                <strong>Vehicle:</strong>{' '}
                {deleteTarget.vehicle_registration
                  ? `${deleteTarget.vehicle_registration}${deleteTarget.vehicle_type ? ` (${deleteTarget.vehicle_type})` : ''}`
                  : 'Unassigned'}
              </div>
              <div>
                <strong>Route:</strong>{' '}
                {deleteTarget.route_name
                  ? `${deleteTarget.route_name}${deleteTarget.route_code ? ` (${deleteTarget.route_code})` : ''}`
                  : 'Unassigned'}
              </div>
              <div>
                <strong>Operational Ward:</strong>{' '}
                {deleteTarget.ward_name || wardName || deleteTarget.ward_code || 'Assigned Ward'}
              </div>
            </div>

            {canPermanentlyDelete(deleteTarget) ? (
              <div
                style={{
                  fontSize: '0.84rem',
                  color: '#991B1B',
                  backgroundColor: '#FEF2F2',
                  border: '1px solid #FECACA',
                  borderRadius: '10px',
                  padding: '0.65rem 0.85rem',
                }}
              >
                Deleting this draft shift will remove its assignments and visibility. If this shift is a recurring template with generated occurrences, deletion will be blocked to preserve future shifts.
              </div>
            ) : (
              <div
                style={{
                  fontSize: '0.84rem',
                  color: '#92400E',
                  backgroundColor: '#FFFBEB',
                  border: '1px solid #FDE68A',
                  borderRadius: '10px',
                  padding: '0.65rem 0.85rem',
                }}
              >
                {deleteTarget.status === 'COMPLETED'
                  ? 'Completed shifts and operational attendance history must be preserved and cannot be permanently deleted.'
                  : deleteTarget.attendance_linked_count > 0
                    ? 'This shift has linked attendance records and cannot be permanently deleted.'
                    : deleteTarget.status === 'CANCELLED'
                      ? 'This shift is already cancelled and retained for audit history.'
                      : 'Only DRAFT shifts with no attendance or generated occurrences can be permanently deleted. Use Cancel Shift to stop this published/in-progress shift while preserving audit history.'}
              </div>
            )}

            {deleteErrorMsg && <Alert type="danger">{deleteErrorMsg}</Alert>}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.65rem', flexWrap: 'wrap' }}>
              <Button variant="secondary" onClick={closeDeleteDialog} disabled={isSubmitting}>
                Keep Shift
              </Button>
              {canPermanentlyDelete(deleteTarget) ? (
                <Button
                  onClick={confirmDeleteShift}
                  disabled={isSubmitting}
                  style={{
                    backgroundColor: '#DC2626',
                    borderColor: '#DC2626',
                    color: '#FFFFFF',
                  }}
                >
                  <Trash2 size={14} />
                  {isSubmitting ? 'Deleting...' : 'Delete Shift'}
                </Button>
              ) : (
                (deleteTarget.status === 'PUBLISHED' || deleteTarget.status === 'IN_PROGRESS') && (
                  <Button
                    variant="secondary"
                    disabled={isSubmitting}
                    onClick={async () => {
                      const id = deleteTarget.id;
                      setDeleteTarget(null);
                      await handleAction('cancel', id);
                    }}
                  >
                    <XCircle size={14} />
                    Cancel Shift Instead
                  </Button>
                )
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

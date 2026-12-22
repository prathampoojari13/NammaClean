import React, { useCallback, useEffect, useState } from 'react';
import { CalendarCheck, Clock, MapPin, RefreshCw, Route as RouteIcon, Truck, Users } from 'lucide-react';
import { Button } from '../ui/Button';
import { Alert } from '../ui/Alert';
import { Spinner } from '../ui/Spinner';
import {
  fetchMyDailySchedules,
  type DailyScheduleItem,
  type DailyScheduleStatus,
} from '../../api/dailySchedules';
import {
  formatShiftDateLabel,
  formatTime24To12,
  getKolkataDateIso,
  getShiftWindowInfo,
} from '../../utils/workerShiftUtils';

interface MyDailyScheduleCardProps {
  title?: string;
  compact?: boolean;
  schedules?: DailyScheduleItem[];
  onRefresh?: () => void;
  now?: Date;
}

const STATUS_BADGE: Record<DailyScheduleStatus, { bg: string; color: string; border: string }> = {
  DRAFT: { bg: '#F1F5F9', color: '#475569', border: '#CBD5E1' },
  PUBLISHED: { bg: '#DBEAFE', color: '#1D4ED8', border: '#93C5FD' },
  IN_PROGRESS: { bg: '#FEF3C7', color: '#B45309', border: '#FCD34D' },
  COMPLETED: { bg: '#DCFCE7', color: '#15803D', border: '#86EFAC' },
  CANCELLED: { bg: '#FEE2E2', color: '#B91C1C', border: '#FCA5A5' },
};

export const MyDailyScheduleCard: React.FC<MyDailyScheduleCardProps> = ({
  title = 'Assigned Daily Work Schedules',
  compact = false,
  schedules: controlledSchedules,
  onRefresh,
  now: controlledNow,
}) => {
  const [internalSchedules, setInternalSchedules] = useState<DailyScheduleItem[]>([]);
  const [isLoading, setIsLoading] = useState(controlledSchedules === undefined);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [internalNow, setInternalNow] = useState<Date>(() => new Date());

  const isControlled = controlledSchedules !== undefined;
  const schedules = isControlled ? controlledSchedules : internalSchedules;
  const now = controlledNow ?? internalNow;
  const todayIso = getKolkataDateIso(now);

  useEffect(() => {
    if (controlledNow) return;
    const timer = window.setInterval(() => setInternalNow(new Date()), 60_000);
    return () => window.clearInterval(timer);
  }, [controlledNow]);

  const loadSchedules = useCallback(async () => {
    if (isControlled) {
      onRefresh?.();
      return;
    }
    setIsLoading(true);
    setErrorMsg(null);
    try {
      const res = await fetchMyDailySchedules();
      setInternalSchedules(res.items);
    } catch (err: any) {
      setErrorMsg(err?.detail || err?.response?.data?.detail || err?.message || 'Failed to load daily schedules.');
    } finally {
      setIsLoading(false);
    }
  }, [isControlled, onRefresh]);

  useEffect(() => {
    if (!isControlled) {
      loadSchedules();
    } else {
      setIsLoading(false);
    }
  }, [isControlled, loadSchedules]);

  const visibleSchedules = schedules.filter(
    (s) => s.status === 'PUBLISHED' || s.status === 'IN_PROGRESS' || s.status === 'COMPLETED'
  );
  const displayed = compact ? visibleSchedules.slice(0, 3) : visibleSchedules;

  return (
    <div
      style={{
        backgroundColor: '#FFFFFF',
        borderRadius: '16px',
        padding: '1.5rem',
        border: '1px solid #D5E3D7',
        boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
      }}
    >
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.75rem',
          marginBottom: '1rem',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem' }}>
          <CalendarCheck size={20} color="#1B4D3E" />
          <h2 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 750, color: '#183B2A' }}>
            {title}
          </h2>
        </div>
        <Button variant="secondary" onClick={loadSchedules} disabled={isLoading}>
          <RefreshCw size={15} />
          Refresh
        </Button>
      </div>

      {errorMsg && <Alert type="danger">{errorMsg}</Alert>}

      {isLoading ? (
        <div style={{ display: 'flex', justifyContent: 'center', padding: '1.5rem' }}>
          <Spinner />
        </div>
      ) : displayed.length === 0 ? (
        <div
          style={{
            padding: '1.25rem',
            borderRadius: '12px',
            backgroundColor: '#F8FAFC',
            border: '1px dashed #CBD5E1',
            color: '#64748B',
            fontSize: '0.9rem',
          }}
        >
          No upcoming or completed daily shifts are currently assigned to you. Please contact your Ward Supervisor.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
          {displayed.map((sched) => {
            const badge = STATUS_BADGE[sched.status];
            const windowInfo = getShiftWindowInfo(sched, now);
            const dateLabel = formatShiftDateLabel(sched.work_date, todayIso);
            const isActiveSchedule = sched.status === 'PUBLISHED' || sched.status === 'IN_PROGRESS';

            return (
              <div
                key={sched.id}
                style={{
                  padding: '1rem 1.15rem',
                  borderRadius: '12px',
                  border: '1px solid #E2E8F0',
                  backgroundColor: '#F8FAFC',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '0.6rem',
                }}
              >
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                  <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem', fontWeight: 750, color: '#183B2A' }}>
                    <Clock size={16} color="#1B4D3E" />
                    <span>
                      {dateLabel} ({sched.work_date}) &bull; {formatTime24To12(sched.shift_start_time)} &ndash; {formatTime24To12(sched.shift_end_time)} IST
                    </span>
                    {sched.is_overnight && (
                      <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.15rem 0.5rem', borderRadius: '999px', backgroundColor: '#FEF3C7', color: '#92400E' }}>
                        Overnight
                      </span>
                    )}
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
                    {isActiveSchedule && (
                      <span
                        style={{
                          fontSize: '0.72rem',
                          fontWeight: 700,
                          padding: '0.2rem 0.55rem',
                          borderRadius: '999px',
                          backgroundColor:
                            windowInfo.state === 'OPEN'
                              ? '#DCFCE7'
                              : windowInfo.state === 'EXPIRED'
                              ? '#FEE2E2'
                              : '#F1F5F9',
                          color:
                            windowInfo.state === 'OPEN'
                              ? '#166534'
                              : windowInfo.state === 'EXPIRED'
                              ? '#991B1B'
                              : '#475569',
                        }}
                      >
                        {windowInfo.label}
                      </span>
                    )}
                    <span
                      style={{
                        fontSize: '0.72rem',
                        fontWeight: 700,
                        padding: '0.2rem 0.6rem',
                        borderRadius: '999px',
                        backgroundColor: badge.bg,
                        color: badge.color,
                        border: `1px solid ${badge.border}`,
                      }}
                    >
                      {sched.status.replace('_', ' ')}
                    </span>
                  </div>
                </div>

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
                    gap: '0.6rem',
                    fontSize: '0.84rem',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', color: '#334155' }}>
                    <Truck size={14} color="#1B4D3E" />
                    <span>
                      <strong>Vehicle:</strong>{' '}
                      {sched.vehicle_registration || 'Not assigned'}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', color: '#334155' }}>
                    <RouteIcon size={14} color="#1B4D3E" />
                    <span>
                      <strong>Route:</strong>{' '}
                      {sched.route_name || 'Not assigned'}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', color: '#334155' }}>
                    <MapPin size={14} color="#1B4D3E" />
                    <span>
                      <strong>Muster:</strong>{' '}
                      {sched.muster_point_name || 'Ward Default'}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', color: '#334155' }}>
                    <Users size={14} color="#1B4D3E" />
                    <span>
                      <strong>Crew:</strong> {sched.workers.length} worker(s)
                    </span>
                  </div>
                </div>

                {isActiveSchedule && (
                  <div
                    style={{
                      fontSize: '0.8rem',
                      padding: '0.45rem 0.7rem',
                      borderRadius: '8px',
                      backgroundColor:
                        windowInfo.state === 'OPEN'
                          ? '#DCFCE7'
                          : windowInfo.state === 'EXPIRED'
                          ? '#FEE2E2'
                          : '#F1F5F9',
                      color:
                        windowInfo.state === 'OPEN'
                          ? '#166534'
                          : windowInfo.state === 'EXPIRED'
                          ? '#991B1B'
                          : '#475569',
                      fontWeight: 600,
                    }}
                  >
                    <strong>Check-in opens:</strong> {windowInfo.opensLabel} &bull;{' '}
                    <strong>Check-in closes:</strong> {windowInfo.closesLabel} &bull;{' '}
                    <span>{windowInfo.label}</span>
                  </div>
                )}

                {sched.notes && (
                  <div style={{ fontSize: '0.8rem', color: '#475569' }}>
                    <strong>Instructions:</strong> {sched.notes}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};

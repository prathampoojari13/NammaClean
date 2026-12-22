import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  AlertTriangle,
  Bell,
  Clock,
  Crosshair,
  MapPin,
  Navigation,
  PhoneCall,
  Power,
  RefreshCw,
  Route,
  ShieldCheck,
  Truck,
  Wifi,
  WifiOff,
} from 'lucide-react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

import { CitizenSidebar } from '../../components/layout/CitizenSidebar';
import { CitizenHeader } from '../../components/layout/CitizenHeader';
import { CitizenBanner } from '../../components/dashboard/CitizenBanner';
import { MyDailyScheduleCard } from '../../components/dashboard/MyDailyScheduleCard';
import { EditProfileModal } from '../../components/dashboard/EditProfileModal';
import { Button } from '../../components/ui/Button';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { apiClient } from '../../api/client';
import {
  getDriverMe,
  startDriverDuty,
  endDriverDuty,
  sendDriverLocationPing,
} from '../../api/drivers';
import {
  requestAttendanceOtp,
  verifyAttendanceOtp,
  submitOtpAttendance,
  submitCheckOut,
  getWorkerTodayAttendance,
  getWorkerAssignment,
  isOtpDispatchConfirmed,
  extractOtpRequestErrorMessage,
  type AttendanceDailyItem,
  type AttendanceOtpIssueResponse,
  type WorkerAssignment,
} from '../../api/attendance';
import {
  fetchMyDailySchedules,
  type DailyScheduleItem,
} from '../../api/dailySchedules';
import {
  evaluateShiftReminders,
  formatCountdown,
  formatIstDateWithWeekday,
  formatTime24To12,
  getShiftStartUtcMs,
  getShiftWindowInfo,
  getTomorrowShift,
} from '../../utils/workerShiftUtils';
import type {
  DriverMeResponse,
  User as UserType,
} from '../../types';
import '../../styles/citizen-dashboard.css';

export type DriverTab = 'dashboard' | 'schedule' | 'tracking' | 'vehicle' | 'attendance' | 'profile';

interface RecentLog {
  id: string;
  time: string;
  message: string;
  type: 'info' | 'success' | 'warning' | 'error';
}

export const DriverDashboard: React.FC = () => {
  const [activeTab, setActiveTab] = useState<DriverTab>('dashboard');
  const [currentUser, setCurrentUser] = useState<UserType | null>(null);
  const [isEditProfileOpen, setIsEditProfileOpen] = useState(false);
  const [driverContext, setDriverContext] = useState<DriverMeResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [isSubmittingDuty, setIsSubmittingDuty] = useState(false);

  // Map layer toggle state: 'street' | 'satellite'
  const [mapMode, setMapMode] = useState<'street' | 'satellite'>('street');
  const [tileError, setTileError] = useState(false);

  // Pre-trip vehicle checklist state
  const [checklist, setChecklist] = useState({
    brakes: true,
    tires: true,
    hydraulics: true,
    beacon: true,
    fuel: true,
    safety: true,
  });

  // GPS Telemetry State
  const [isGpsActive, setIsGpsActive] = useState(false);
  const [gpsError, setGpsError] = useState<string | null>(null);
  const [lastCoords, setLastCoords] = useState<{
    latitude: number;
    longitude: number;
    accuracy?: number;
    speed?: number;
    heading?: number;
    timestamp: Date;
  } | null>(null);
  const [lastPingTime, setLastPingTime] = useState<Date | null>(null);
  const [coordSource, setCoordSource] = useState<'server' | 'device_unsynced'>('server');
  const [activityLogs, setActivityLogs] = useState<RecentLog[]>([]);

  // Driver Attendance & OTP State
  const [todayAttendance, setTodayAttendance] = useState<AttendanceDailyItem | null>(null);
  const [driverAssignment, setDriverAssignment] = useState<WorkerAssignment | null>(null);
  const [attendanceHistory, setAttendanceHistory] = useState<AttendanceDailyItem[]>([]);
  const [myDailySchedules, setMyDailySchedules] = useState<DailyScheduleItem[]>([]);
  const [now, setNow] = useState<Date>(() => new Date());
  const [browserRemindersEnabled, setBrowserRemindersEnabled] = useState<boolean>(() => {
    try {
      return localStorage.getItem('nammaclean_driver_browser_reminders') === 'true';
    } catch {
      return false;
    }
  });
  const [reminderPrefNotice, setReminderPrefNotice] = useState<string | null>(null);
  const [otpChallenge, setOtpChallenge] = useState<AttendanceOtpIssueResponse | null>(null);
  const [otpInput, setOtpInput] = useState('');
  const [otpVerified, setOtpVerified] = useState(false);
  const [otpCountdown, setOtpCountdown] = useState(0);
  const [attGpsCoords, setAttGpsCoords] = useState<{
    latitude: number;
    longitude: number;
    accuracy?: number;
  } | null>(null);
  const [isRequestingOtp, setIsRequestingOtp] = useState(false);
  const [isVerifyingOtp, setIsVerifyingOtp] = useState(false);
  const [isFetchingAttGps, setIsFetchingAttGps] = useState(false);
  const [isSubmittingCheckIn, setIsSubmittingCheckIn] = useState(false);
  const [isSubmittingCheckOut, setIsSubmittingCheckOut] = useState(false);
  const [attendanceError, setAttendanceError] = useState<string | null>(null);
  const [attendanceSuccess, setAttendanceSuccess] = useState<string | null>(null);

  // Leaflet Map Refs
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const trackingMapContainerRef = useRef<HTMLDivElement | null>(null);
  const leafletMapRef = useRef<L.Map | null>(null);
  const streetLayerRef = useRef<L.TileLayer | null>(null);
  const satelliteLayerRef = useRef<L.TileLayer | null>(null);
  const driverMarkerRef = useRef<L.Marker | null>(null);
  const accuracyCircleRef = useRef<L.Circle | null>(null);
  const telemetryIntervalRef = useRef<number | null>(null);
  const failedTilesCountRef = useRef(0);

  const addLog = useCallback((message: string, type: RecentLog['type'] = 'info') => {
    const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    setActivityLogs((prev) => [
      { id: `${Date.now()}-${Math.random()}`, time: timeStr, message, type },
      ...prev.slice(0, 19),
    ]);
  }, []);

  // 1. Load Driver Profile, Context & User Data
  const loadDriverData = useCallback(async () => {
    try {
      // Parallel fetch for driver context, auth profile, schedules, and attendance state
      const [contextData, userData, todayAtt, assignmentData, historyData, dailySchedRes] = await Promise.all([
        getDriverMe(),
        apiClient.get<UserType>('/users/me').catch(() => null),
        getWorkerTodayAttendance(),
        getWorkerAssignment(),
        apiClient.get<AttendanceDailyItem[]>('/worker/attendance/history?limit=10').catch(() => []),
        fetchMyDailySchedules().catch(() => ({ items: [], total: 0 })),
      ]);

      setDriverContext(contextData);
      if (userData) {
        setCurrentUser(userData);
      }
      setTodayAttendance(todayAtt);
      setDriverAssignment(assignmentData);
      setAttendanceHistory(Array.isArray(historyData) ? historyData : []);
      setMyDailySchedules(dailySchedRes.items || []);
      setNow(new Date());

      const rawLastSeenAt = contextData.assigned_vehicle?.last_seen_at;
      const parsedLastSeenAt = rawLastSeenAt ? new Date(rawLastSeenAt) : null;
      const validLastSeenAt =
        parsedLastSeenAt !== null && !Number.isNaN(parsedLastSeenAt.getTime())
          ? parsedLastSeenAt
          : null;
      setLastPingTime(validLastSeenAt);
      if (contextData.assigned_vehicle && contextData.assigned_vehicle.latitude && contextData.assigned_vehicle.longitude) {
        setLastCoords({
          latitude: contextData.assigned_vehicle.latitude,
          longitude: contextData.assigned_vehicle.longitude,
          timestamp: validLastSeenAt ?? new Date(),
        });
        setCoordSource('server');
      }
    } catch (err: unknown) {
      const msg = typeof err === 'object' && err !== null && 'detail' in err
        ? String((err as { detail: unknown }).detail)
        : 'Failed to load driver profile.';
      setActionError(msg);
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDriverData();
  }, [loadDriverData]);

  // Tick every minute so shift countdowns, IST windows, and reminders stay current
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (otpCountdown <= 0) return;
    const timer = window.setInterval(() => {
      setOtpCountdown((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [otpCountdown]);

  const handleRequestAttendanceOtp = async () => {
    setAttendanceError(null);
    setAttendanceSuccess(null);
    setIsRequestingOtp(true);
    try {
      const res = await requestAttendanceOtp();
      if (!isOtpDispatchConfirmed(res)) {
        setAttendanceError(res.message || 'OTP delivery could not be confirmed.');
        return;
      }
      setOtpChallenge(res);
      setOtpVerified(false);
      setOtpInput('');
      setOtpCountdown(res.expires_in_seconds || 300);
      setAttendanceSuccess(res.message || 'Verification code sent to your registered email.');
    } catch (err: unknown) {
      setAttendanceError(extractOtpRequestErrorMessage(err));
    } finally {
      setIsRequestingOtp(false);
    }
  };

  const handleVerifyAttendanceOtp = async () => {
    if (!otpChallenge) return;
    const cleanOtp = otpInput.trim();
    if (!/^\d{6}$/.test(cleanOtp)) {
      setAttendanceError('Please enter a valid 6-digit numeric OTP.');
      return;
    }
    setAttendanceError(null);
    setAttendanceSuccess(null);
    setIsVerifyingOtp(true);
    try {
      const res = await verifyAttendanceOtp(otpChallenge.challenge_id, cleanOtp);
      if (res.verified) {
        setOtpVerified(true);
        setAttendanceSuccess(res.message || 'OTP verified. Capture your GPS location to complete check-in.');
      }
    } catch (err: unknown) {
      const msg = typeof err === 'object' && err !== null && 'detail' in err
        ? String((err as { detail: unknown }).detail)
        : 'OTP verification failed.';
      setAttendanceError(msg);
    } finally {
      setIsVerifyingOtp(false);
    }
  };

  const handleCaptureAttendanceGps = () => {
    if (!navigator.geolocation) {
      setAttendanceError('Geolocation is not supported by your browser.');
      return;
    }
    setAttendanceError(null);
    setIsFetchingAttGps(true);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setAttGpsCoords({
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
        });
        setIsFetchingAttGps(false);
      },
      (err) => {
        setIsFetchingAttGps(false);
        if (err.code === err.PERMISSION_DENIED) {
          setAttendanceError('Location permission denied. Please enable GPS access in your browser settings.');
        } else if (err.code === err.POSITION_UNAVAILABLE) {
          setAttendanceError('GPS position unavailable. Please move to an open area and retry.');
        } else if (err.code === err.TIMEOUT) {
          setAttendanceError('GPS location request timed out. Please try again.');
        } else {
          setAttendanceError('Unable to retrieve GPS coordinates.');
        }
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
    );
  };

  const handleOtpCheckIn = async () => {
    if (isSubmittingCheckIn) return;
    if (!otpChallenge || !otpVerified) {
      setAttendanceError('Please request and verify your 6-digit OTP first.');
      return;
    }
    if (!attGpsCoords) {
      setAttendanceError('Please capture your current GPS coordinates before checking in.');
      return;
    }
    setAttendanceError(null);
    setAttendanceSuccess(null);
    setIsSubmittingCheckIn(true);
    try {
      const res = await submitOtpAttendance({
        challengeId: otpChallenge.challenge_id,
        latitude: attGpsCoords.latitude,
        longitude: attGpsCoords.longitude,
        accuracy_meters: attGpsCoords.accuracy,
        wardId: driverAssignment?.ward_id,
        musterPointId: driverAssignment?.muster_point_id,
      });
      setAttendanceSuccess(res.message);
      setOtpChallenge(null);
      setOtpInput('');
      setOtpVerified(false);
      setOtpCountdown(0);
      await loadDriverData();
    } catch (err: unknown) {
      const msg = typeof err === 'object' && err !== null && 'detail' in err
        ? String((err as { detail: unknown }).detail)
        : 'Failed to submit attendance check-in.';
      setAttendanceError(msg);
    } finally {
      setIsSubmittingCheckIn(false);
    }
  };

  const handleAttendanceCheckOut = async () => {
    if (isSubmittingCheckOut || isFetchingAttGps) return;
    setAttendanceError(null);
    setAttendanceSuccess(null);
    const performCheckOut = async (lat: number, lon: number, acc?: number) => {
      setIsSubmittingCheckOut(true);
      try {
        const res = await submitCheckOut({
          latitude: lat,
          longitude: lon,
          accuracy_meters: acc,
          wardId: todayAttendance?.ward_id || driverAssignment?.ward_id,
          musterPointId: todayAttendance?.muster_point_id || driverAssignment?.muster_point_id,
        });
        setAttendanceSuccess(res.message);
        await loadDriverData();
      } catch (err: unknown) {
        const msg = typeof err === 'object' && err !== null && 'detail' in err
          ? String((err as { detail: unknown }).detail)
          : 'Failed to submit check-out.';
        setAttendanceError(msg);
      } finally {
        setIsSubmittingCheckOut(false);
      }
    };

    if (!navigator.geolocation) {
      setAttendanceError('Geolocation is not supported by your browser.');
      return;
    }
    setIsFetchingAttGps(true);
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        setIsFetchingAttGps(false);
        const coords = {
          latitude: pos.coords.latitude,
          longitude: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
        };
        setAttGpsCoords(coords);
        await performCheckOut(coords.latitude, coords.longitude, coords.accuracy);
      },
      (err) => {
        setIsFetchingAttGps(false);
        if (err.code === err.PERMISSION_DENIED) {
          setAttendanceError('Location permission denied. GPS access is required for check-out.');
        } else if (err.code === err.POSITION_UNAVAILABLE) {
          setAttendanceError('GPS position unavailable. Please move to an open area and retry check-out.');
        } else if (err.code === err.TIMEOUT) {
          setAttendanceError('GPS location request timed out. Please retry check-out.');
        } else {
          setAttendanceError('GPS location is required for attendance check-out.');
        }
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
    );
  };

  // 2. Transmit GPS Position to Backend
  const transmitLocation = useCallback(
    async (lat: number, lon: number, accuracy?: number, speed?: number, heading?: number) => {
      try {
        await sendDriverLocationPing({
          latitude: lat,
          longitude: lon,
          accuracy_meters: accuracy,
          speed_kmh: speed ? Math.max(0, speed * 3.6) : undefined,
          heading: heading ?? undefined,
        });

        const now = new Date();
        setLastPingTime(now);
        setCoordSource('server');
        setGpsError(null);
        addLog(`GPS telemetry broadcast: ${lat.toFixed(5)}, ${lon.toFixed(5)} (±${Math.round(accuracy || 0)}m)`, 'success');

        // Update assigned vehicle local coordinates in state
        setDriverContext((prev) => {
          if (!prev || !prev.assigned_vehicle) return prev;
          return {
            ...prev,
            assigned_vehicle: {
              ...prev.assigned_vehicle,
              latitude: lat,
              longitude: lon,
              last_seen_at: now.toISOString(),
              is_fresh: true,
            },
          };
        });
      } catch (err: unknown) {
        const msg = typeof err === 'object' && err !== null && 'detail' in err
          ? String((err as { detail: unknown }).detail)
          : 'Failed to send telemetry update.';
        setGpsError(msg);
        addLog(`GPS sync error: ${msg}`, 'error');
      }
    },
    [addLog]
  );

  // 3. Continuous Geolocation Loop when Duty is ON
  const isOnDuty = driverContext?.duty_status === 'ON_DUTY';

  const obtainCurrentGps = useCallback(() => {
    if (!navigator.geolocation) {
      setGpsError('Geolocation is not supported by your browser.');
      addLog('Geolocation not supported by device browser.', 'error');
      return;
    }

    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const lat = pos.coords.latitude;
        const lon = pos.coords.longitude;
        const acc = pos.coords.accuracy;
        const spd = pos.coords.speed ?? undefined;
        const hdg = pos.coords.heading ?? undefined;

        setLastCoords({
          latitude: lat,
          longitude: lon,
          accuracy: acc,
          speed: spd,
          heading: hdg,
          timestamp: new Date(),
        });
        setCoordSource('device_unsynced');

        // Transmit if on duty
        if (driverContext?.duty_status === 'ON_DUTY') {
          transmitLocation(lat, lon, acc, spd, hdg);
        }
      },
      (err) => {
        let errorMsg = 'GPS location unavailable.';
        if (err.code === 1) {
          errorMsg = 'Location permission denied. Please allow location permissions in your browser settings to broadcast vehicle telemetry.';
        } else if (err.code === 2) {
          errorMsg = 'Location provider unavailable or GPS signal lost.';
        } else if (err.code === 3) {
          errorMsg = 'GPS acquisition timed out. Retrying on next telemetry cycle.';
        }
        setGpsError(errorMsg);
        addLog(`GPS acquire notice: ${errorMsg}`, 'warning');
      },
      {
        enableHighAccuracy: true,
        timeout: 10000,
        maximumAge: 5000,
      }
    );
  }, [driverContext?.duty_status, transmitLocation, addLog]);

  // Periodic Telemetry Timer while ON_DUTY (15-second interval contract)
  useEffect(() => {
    if (!isOnDuty) {
      setIsGpsActive(false);
      if (telemetryIntervalRef.current) {
        clearInterval(telemetryIntervalRef.current);
        telemetryIntervalRef.current = null;
      }
      return;
    }

    setIsGpsActive(true);
    addLog('Live GPS tracking engine activated for duty shift.', 'info');

    // Immediate first acquire
    obtainCurrentGps();

    // 15-second interval pings matching backend telemetry rate
    telemetryIntervalRef.current = window.setInterval(() => {
      obtainCurrentGps();
    }, 15000);

    return () => {
      if (telemetryIntervalRef.current) {
        clearInterval(telemetryIntervalRef.current);
        telemetryIntervalRef.current = null;
      }
    };
  }, [isOnDuty, obtainCurrentGps, addLog]);

  // 4. Start Duty Handler
  const handleStartDuty = async () => {
    if (isSubmittingDuty) return;
    if (!todayAttendance?.check_in_at) {
      setActionError('Please complete OTP and geofence check-in in the Attendance tab before starting duty.');
      return;
    }
    if (todayAttendance.check_out_at) {
      setActionError("Today's attendance is already checked out. Another duty shift cannot start today.");
      return;
    }
    setActionError(null);
    setActionSuccess(null);
    setIsSubmittingDuty(true);

    try {
      let initLat: number | undefined;
      let initLon: number | undefined;

      if (navigator.geolocation) {
        try {
          const pos = await new Promise<GeolocationPosition>((resolve, reject) => {
            navigator.geolocation.getCurrentPosition(resolve, reject, {
              enableHighAccuracy: true,
              timeout: 6000,
            });
          });
          initLat = pos.coords.latitude;
          initLon = pos.coords.longitude;
        } catch {
          // Proceed without initial coords if permission pending
        }
      }

      const res = await startDriverDuty({
        latitude: initLat,
        longitude: initLon,
        tyre_condition_checked: checklist.tires,
        fuel_battery_level_ok: checklist.fuel,
        mirrors_lights_checked: checklist.beacon,
        safety_kit_present: checklist.safety,
        brakes_checked: checklist.brakes,
      });

      setDriverContext(res);
      await loadDriverData();
      setActionSuccess('Duty started successfully! Real-time GPS location sharing is now active.');
      addLog('Duty shift started. Assigned vehicle transitioned to ON_DUTY.', 'success');
    } catch (err: unknown) {
      const msg = typeof err === 'object' && err !== null && 'detail' in err
        ? String((err as { detail: unknown }).detail)
        : 'Failed to start duty. Please verify vehicle assignment.';
      setActionError(msg);
      addLog(`Failed to start duty: ${msg}`, 'error');
    } finally {
      setIsSubmittingDuty(false);
    }
  };

  // 5. End Duty Handler
  const handleEndDuty = async () => {
    if (isSubmittingDuty) return;
    setActionError(null);
    setActionSuccess(null);
    setIsSubmittingDuty(true);

    try {
      const res = await endDriverDuty();
      setDriverContext(res);
      await loadDriverData();
      setActionSuccess('Duty session ended successfully. Assigned vehicle is now IDLE.');
      addLog('Duty shift completed. Assigned vehicle transitioned to IDLE.', 'info');
      setIsGpsActive(false);
    } catch (err: unknown) {
      const msg = typeof err === 'object' && err !== null && 'detail' in err
        ? String((err as { detail: unknown }).detail)
        : 'Failed to end duty session.';
      setActionError(msg);
      addLog(`Failed to end duty: ${msg}`, 'error');
    } finally {
      setIsSubmittingDuty(false);
    }
  };

  // 6. Leaflet Map Lifecycle Management
  useEffect(() => {
    if (isLoading) return;
    const container = activeTab === 'tracking' ? trackingMapContainerRef.current : mapContainerRef.current;
    if (!container) return;

    // Destroy existing instance if container re-mounted
    if (leafletMapRef.current) {
      leafletMapRef.current.remove();
      leafletMapRef.current = null;
      driverMarkerRef.current = null;
      accuracyCircleRef.current = null;
    }

    const hasValidCoords =
      lastCoords !== null &&
      Number.isFinite(lastCoords.latitude) &&
      Number.isFinite(lastCoords.longitude) &&
      lastCoords.latitude >= -90 &&
      lastCoords.latitude <= 90 &&
      lastCoords.longitude >= -180 &&
      lastCoords.longitude <= 180;

    const initialCenter: [number, number] = hasValidCoords
      ? [lastCoords.latitude, lastCoords.longitude]
      : [13.1331, 77.5685]; // Default Yelahanka pilot area

    const map = L.map(container, {
      center: initialCenter,
      zoom: 15,
      zoomControl: true,
    });

    const streetLayer = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 19,
      updateWhenIdle: true,
      crossOrigin: 'anonymous',
    });

    const satelliteLayer = L.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
      {
        attribution: '&copy; Esri World Imagery',
        maxZoom: 19,
        maxNativeZoom: 18,
        updateWhenIdle: true,
        crossOrigin: 'anonymous',
      }
    );

    const handleTileLoad = () => {
      failedTilesCountRef.current = 0;
      setTileError(false);
    };
    const handleTileError = () => {
      failedTilesCountRef.current += 1;
      if (failedTilesCountRef.current >= 4) {
        setTileError(true);
      }
    };
    streetLayer.on('load', handleTileLoad);
    streetLayer.on('tileerror', handleTileError);
    satelliteLayer.on('load', handleTileLoad);
    satelliteLayer.on('tileerror', handleTileError);

    streetLayerRef.current = streetLayer;
    satelliteLayerRef.current = satelliteLayer;

    if (mapMode === 'satellite') {
      satelliteLayer.addTo(map);
    } else {
      streetLayer.addTo(map);
    }

    leafletMapRef.current = map;

    // Force map to compute dimensions and render tiles immediately
    const onResize = () => map.invalidateSize({ pan: false });
    const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    if (resizeObserver) {
      resizeObserver.observe(container);
    }
    window.addEventListener('resize', onResize);
    const rafId = typeof requestAnimationFrame !== 'undefined' ? requestAnimationFrame(onResize) : 0;
    const initialTimer = setTimeout(() => {
      map.invalidateSize({ pan: false });
    }, 150);

    return () => {
      if (rafId && typeof cancelAnimationFrame !== 'undefined') {
        cancelAnimationFrame(rafId);
      }
      clearTimeout(initialTimer);
      window.removeEventListener('resize', onResize);
      if (resizeObserver) {
        resizeObserver.disconnect();
      }
      streetLayer.off('load', handleTileLoad);
      streetLayer.off('tileerror', handleTileError);
      satelliteLayer.off('load', handleTileLoad);
      satelliteLayer.off('tileerror', handleTileError);
      failedTilesCountRef.current = 0;
      map.remove();
      leafletMapRef.current = null;
      driverMarkerRef.current = null;
      accuracyCircleRef.current = null;
    };
  }, [activeTab, isLoading]);

  // Handle Layer Toggle
  useEffect(() => {
    const map = leafletMapRef.current;
    if (!map || !streetLayerRef.current || !satelliteLayerRef.current) return;

    if (mapMode === 'satellite') {
      if (map.hasLayer(streetLayerRef.current)) map.removeLayer(streetLayerRef.current);
      if (!map.hasLayer(satelliteLayerRef.current)) satelliteLayerRef.current.addTo(map);
    } else {
      if (map.hasLayer(satelliteLayerRef.current)) map.removeLayer(satelliteLayerRef.current);
      if (!map.hasLayer(streetLayerRef.current)) streetLayerRef.current.addTo(map);
    }
  }, [mapMode]);

  // Update Driver Marker & Accuracy Circle
  useEffect(() => {
    const map = leafletMapRef.current;
    if (!map) return;

    const hasValidCoords =
      lastCoords !== null &&
      Number.isFinite(lastCoords.latitude) &&
      Number.isFinite(lastCoords.longitude) &&
      lastCoords.latitude >= -90 &&
      lastCoords.latitude <= 90 &&
      lastCoords.longitude >= -180 &&
      lastCoords.longitude <= 180;

    if (hasValidCoords && lastCoords) {
      const latlng: L.LatLngExpression = [lastCoords.latitude, lastCoords.longitude];

      const vehicleIcon = L.divIcon({
        className: 'nc-driver-live-marker',
        html: `
          <div style="
            background: #1B4D3E;
            color: #FFFFFF;
            width: 38px;
            height: 38px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            border: 3px solid #FFFFFF;
            box-shadow: 0 4px 14px rgba(0,0,0,0.35);
            position: relative;
          ">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M14 18V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2"/>
              <path d="M15 18H9"/>
              <path d="M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14"/>
              <circle cx="17" cy="18" r="2"/>
              <circle cx="7" cy="18" r="2"/>
            </svg>
            ${isOnDuty ? '<span style="position: absolute; top: -2px; right: -2px; width: 10px; height: 10px; background: #22C55E; border: 2px solid #FFFFFF; border-radius: 50%;"></span>' : ''}
          </div>
        `,
        iconSize: [38, 38],
        iconAnchor: [19, 19],
      });

      const popupHtml = `
        <div style="font-family: inherit; font-size: 0.85rem; padding: 4px; line-height: 1.4;">
          <strong style="color: #183B2A; font-size: 0.95rem;">${driverContext?.assigned_vehicle?.registration_number || 'Assigned Vehicle'}</strong><br/>
          Status: <span style="font-weight: 700; color: ${isOnDuty ? '#16A34A' : '#64748B'};">${driverContext?.duty_status || 'IDLE'}</span><br/>
          ${coordSource === 'server' ? 'Position (Server)' : 'Device GPS (Unsynced)'}: ${lastCoords.latitude.toFixed(5)}, ${lastCoords.longitude.toFixed(5)}<br/>
          Accuracy: ±${Math.round(lastCoords.accuracy || 0)}m
        </div>
      `;

      if (!driverMarkerRef.current) {
        driverMarkerRef.current = L.marker(latlng, { icon: vehicleIcon }).addTo(map);
        driverMarkerRef.current.bindPopup(popupHtml);
        // Pan or center map if it's currently at default fallback
        map.panTo(latlng, { animate: true });
      } else {
        driverMarkerRef.current.setLatLng(latlng);
        driverMarkerRef.current.setIcon(vehicleIcon);
        driverMarkerRef.current.setPopupContent(popupHtml);
      }

      // Accuracy ring
      if (lastCoords.accuracy && lastCoords.accuracy > 0) {
        if (!accuracyCircleRef.current) {
          accuracyCircleRef.current = L.circle(latlng, {
            radius: Math.min(lastCoords.accuracy, 300),
            color: '#1B4D3E',
            fillColor: '#52B788',
            fillOpacity: 0.15,
            weight: 1.5,
          }).addTo(map);
        } else {
          accuracyCircleRef.current.setLatLng(latlng);
          accuracyCircleRef.current.setRadius(Math.min(lastCoords.accuracy, 300));
        }
      }
    }
  }, [lastCoords, coordSource, driverContext?.assigned_vehicle, driverContext?.duty_status, isOnDuty]);

  const handleRecenter = () => {
    if (
      leafletMapRef.current &&
      lastCoords &&
      Number.isFinite(lastCoords.latitude) &&
      Number.isFinite(lastCoords.longitude) &&
      lastCoords.latitude >= -90 &&
      lastCoords.latitude <= 90 &&
      lastCoords.longitude >= -180 &&
      lastCoords.longitude <= 180
    ) {
      leafletMapRef.current.setView([lastCoords.latitude, lastCoords.longitude], 16, { animate: true });
    }
  };

  const serverSyncTimestamp =
    lastPingTime ?? (coordSource === 'server' ? (lastCoords?.timestamp ?? null) : null);
  const telemetryAgeMs =
    serverSyncTimestamp !== null ? now.getTime() - serverSyncTimestamp.getTime() : null;
  const isTelemetryFutureSkew = telemetryAgeMs !== null && telemetryAgeMs < -5 * 60 * 1000;
  const isGpsStale =
    lastCoords !== null &&
    serverSyncTimestamp !== null &&
    telemetryAgeMs !== null &&
    !isTelemetryFutureSkew &&
    telemetryAgeMs > 15 * 60 * 1000;
  const isTelemetryFresh =
    lastCoords !== null &&
    serverSyncTimestamp !== null &&
    telemetryAgeMs !== null &&
    !isTelemetryFutureSkew &&
    telemetryAgeMs <= 15 * 60 * 1000;
  const isLiveGps = isOnDuty && isGpsActive && isTelemetryFresh;
  const gpsStateBadge = isLiveGps
    ? { label: '● LIVE GPS', bg: '#E8F5E9', color: '#15803D', border: '#86EFAC' }
    : isGpsStale
      ? { label: isOnDuty ? '⚠ STALE GPS' : '○ OFF DUTY · STALE GPS', bg: '#FEF3C7', color: '#92400E', border: '#FDE68A' }
      : !isOnDuty
        ? { label: '○ OFF DUTY / STANDBY', bg: '#F1F5F9', color: '#475569', border: '#CBD5E1' }
        : { label: '○ AWAITING TELEMETRY', bg: '#F1F5F9', color: '#64748B', border: '#CBD5E1' };

  const driver = driverContext?.driver;
  const vehicle = driverContext?.assigned_vehicle;
  const ward = driverContext?.assigned_ward;
  const route = driverContext?.assigned_route;
  const tomorrowShift = getTomorrowShift(myDailySchedules, now);
  const tomorrowWindowInfo = tomorrowShift ? getShiftWindowInfo(tomorrowShift, now) : null;
  const tomorrowCountdown = tomorrowShift
    ? formatCountdown(getShiftStartUtcMs(tomorrowShift), now.getTime())
    : null;
  const activeReminders = evaluateShiftReminders(
    myDailySchedules,
    now,
    Boolean(todayAttendance?.check_in_at)
  );

  const handleToggleBrowserReminders = async () => {
    setReminderPrefNotice(null);
    if (browserRemindersEnabled) {
      setBrowserRemindersEnabled(false);
      try {
        localStorage.setItem('nammaclean_driver_browser_reminders', 'false');
      } catch {
        // ignore storage errors
      }
      setReminderPrefNotice('Browser reminders paused. In-app reminders remain visible here.');
      return;
    }

    if (typeof window === 'undefined' || !('Notification' in window)) {
      setReminderPrefNotice(
        'This browser does not support desktop/tab notifications. In-app reminders remain active while this dashboard is open.'
      );
      return;
    }

    try {
      const permission =
        Notification.permission === 'granted'
          ? 'granted'
          : await Notification.requestPermission();
      if (permission === 'granted') {
        setBrowserRemindersEnabled(true);
        try {
          localStorage.setItem('nammaclean_driver_browser_reminders', 'true');
        } catch {
          // ignore storage errors
        }
        setReminderPrefNotice(
          'Browser tab reminders enabled (applies while this page is open; background mobile Web Push requires server VAPID configuration).'
        );
      } else {
        setReminderPrefNotice(
          'Notification permission was not granted. In-app reminders will still appear on your dashboard.'
        );
      }
    } catch {
      setReminderPrefNotice('Could not request notification permission in this browser.');
    }
  };

  // Deliver opt-in browser notifications once per (scheduleId, stage) when tab is open
  useEffect(() => {
    if (!browserRemindersEnabled || activeReminders.length === 0) return;
    if (typeof window === 'undefined' || !('Notification' in window)) return;
    if (Notification.permission !== 'granted') return;

    for (const rem of activeReminders) {
      const storageKey = `nammaclean_reminder_sent_${rem.key}`;
      try {
        if (localStorage.getItem(storageKey) === '1') continue;
        localStorage.setItem(storageKey, '1');
      } catch {
        continue;
      }
      try {
        const notif = new Notification(rem.title, { body: rem.message });
        notif.onclick = () => {
          window.focus();
          setActiveTab(rem.targetTab);
        };
      } catch {
        // ignore Notification constructor errors in restricted browsers
      }
    }
  }, [browserRemindersEnabled, activeReminders]);
  const isLinkedShiftCancelled = todayAttendance?.daily_schedule_status === 'CANCELLED';
  const isLinkedShiftEnded = Boolean(
    todayAttendance &&
      (todayAttendance.daily_schedule_status === 'COMPLETED' ||
        (todayAttendance.daily_schedule_ends_at &&
          !Number.isNaN(Date.parse(todayAttendance.daily_schedule_ends_at)) &&
          Date.now() >= Date.parse(todayAttendance.daily_schedule_ends_at)))
  );
  const isLinkedShiftBlocked = isLinkedShiftCancelled || isLinkedShiftEnded;

  if (isLoading) {
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          minHeight: '100vh',
          backgroundColor: '#F5F9F5',
          color: '#183B2A',
        }}
      >
        <div style={{ textAlign: 'center' }}>
          <Spinner size="lg" />
          <div style={{ fontSize: '1.25rem', fontWeight: 800, marginTop: '1rem', color: '#183B2A' }}>
            NammaClean Driver Portal
          </div>
          <div style={{ fontSize: '0.85rem', color: '#5A7565', marginTop: '0.25rem' }}>
            Loading driver telemetry & vehicle assignment...
          </div>
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', minHeight: '100vh', backgroundColor: '#F5F9F5' }}>
      {/* Shared Sidebar */}
      <CitizenSidebar
        role="driver"
        activeTab={activeTab}
        onTabChange={(tab) => {
          setActiveTab(tab as DriverTab);
          setActionError(null);
          setActionSuccess(null);
        }}
      />

      {/* Main Content Area */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0, overflowX: 'hidden' }}>
        {/* Top Header & Civic Montage Band */}
        <section className="nc-dashboard-band" id="home">
          <CitizenHeader
            selectedWardName={
              ward?.display_name
                ? ward.display_name
                : currentUser?.locality
                  ? `Ward: ${currentUser.locality}`
                  : 'Ward 4 - Yelahanka Satellite Town'
            }
          />

          <div className="nc-dashboard-band-inner">
            <CitizenBanner
              user={currentUser}
              userName={driver?.full_name || driver?.email}
              isLoading={isLoading}
              titlePrefix="Welcome"
              subtitle="Municipal Solid Waste Collection Fleet & Live GPS Telemetry Portal"
              roleBadge="Driver Operations"
              showBirds={true}
            />

            {/* 4 Summary Cards matching civic design system */}
            <div className="nc-summary-overview" aria-label="Driver operational metrics">
              <div className="nc-summary-grid">
                {/* 1. Duty Status */}
                <article
                  className="nc-summary-card is-clickable"
                  onClick={() => setActiveTab('dashboard')}
                  role="button"
                  tabIndex={0}
                  title="Click to view duty controls"
                >
                  <span className="nc-summary-icon">
                    <Clock size={20} strokeWidth={2.2} aria-hidden="true" />
                  </span>
                  <span className="nc-summary-copy">
                    <strong>{isOnDuty ? 'ON DUTY' : 'OFF DUTY'}</strong>
                    <span className="nc-summary-label">Shift Status</span>
                    <span
                      className="nc-summary-note"
                      style={{ color: isOnDuty ? '#16A34A' : '#64748B' }}
                    >
                      {isOnDuty ? '● Active Shift' : '○ Standby (Idle)'}
                    </span>
                  </span>
                </article>

                {/* 2. Assigned Vehicle */}
                <article
                  className="nc-summary-card is-clickable"
                  onClick={() => setActiveTab('vehicle')}
                  role="button"
                  tabIndex={0}
                  title="Click to view assigned vehicle specifications"
                >
                  <span className="nc-summary-icon">
                    <Truck size={20} strokeWidth={2.2} aria-hidden="true" />
                  </span>
                  <span className="nc-summary-copy">
                    <strong>{vehicle ? vehicle.registration_number : 'Unassigned'}</strong>
                    <span className="nc-summary-label">Assigned Vehicle</span>
                    <span
                      className="nc-summary-note"
                      style={{ color: vehicle ? '#1B4D3E' : '#B45309' }}
                    >
                      {vehicle ? `${vehicle.vehicle_type.replace('_', ' ')} →` : 'Contact Supervisor'}
                    </span>
                  </span>
                </article>

                {/* 3. GPS Telemetry */}
                <article
                  className="nc-summary-card is-clickable"
                  onClick={() => setActiveTab('tracking')}
                  role="button"
                  tabIndex={0}
                  title="Click to view live GPS telemetry diagnostics"
                >
                  <span className="nc-summary-icon">
                    <Navigation size={20} strokeWidth={2.2} aria-hidden="true" />
                  </span>
                  <span className="nc-summary-copy">
                    <strong>
                      {isGpsActive
                        ? lastCoords?.accuracy
                          ? `±${Math.round(lastCoords.accuracy)}m Fix`
                          : 'Broadcasting'
                        : 'Standby'}
                    </strong>
                    <span className="nc-summary-label">GPS Telemetry</span>
                    <span
                      className="nc-summary-note"
                      style={{ color: isGpsActive ? '#16A34A' : '#64748B' }}
                    >
                      {isGpsActive ? '● Signal Ingested' : 'Awaiting Shift Start'}
                    </span>
                  </span>
                </article>

                {/* 4. Assigned Ward / Sector */}
                <article
                  className="nc-summary-card is-clickable"
                  onClick={() => setActiveTab('vehicle')}
                  role="button"
                  tabIndex={0}
                  title="Click to view ward & corridor route"
                >
                  <span className="nc-summary-icon">
                    <MapPin size={20} strokeWidth={2.2} aria-hidden="true" />
                  </span>
                  <span className="nc-summary-copy">
                    <strong>{ward?.ward_code || (ward ? 'Ward 4' : 'Fleet Depot')}</strong>
                    <span className="nc-summary-label">Operational Ward</span>
                    <span className="nc-summary-note" style={{ color: '#2E7D32' }}>
                      {route ? route.name.split(' ')[0] : 'Yelahanka'} →
                    </span>
                  </span>
                </article>
              </div>
            </div>
          </div>
        </section>

        {/* Dashboard Main View Container */}
        <main className="nc-dashboard-main" style={{ padding: '1.25rem 0 2.5rem' }}>
          <div
            style={{
              width: 'min(calc(100% - 3rem), 1440px)',
              margin: '0 auto',
              display: 'flex',
              flexDirection: 'column',
              gap: '1.25rem',
            }}
          >
            {/* Action Notices */}
            {actionError && (
              <Alert type="danger" title="Operation Notice">
                {actionError}
              </Alert>
            )}
            {actionSuccess && (
              <Alert type="success" title="Success">
                {actionSuccess}
              </Alert>
            )}

            {/* TAB 1: OPERATIONAL OVERVIEW & SHIFT CONTROL */}
            {activeTab === 'dashboard' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
                {/* Tomorrow's Shift & Reminders */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.5rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '1rem',
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      flexWrap: 'wrap',
                      gap: '0.75rem',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                      <div
                        style={{
                          padding: '8px',
                          borderRadius: '10px',
                          backgroundColor: '#EFF6FF',
                          color: '#1D4ED8',
                        }}
                      >
                        <Clock size={20} />
                      </div>
                      <div>
                        <h2 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 750, color: '#183B2A' }}>
                          Tomorrow&apos;s Shift
                        </h2>
                        <div style={{ fontSize: '0.8rem', color: '#5A7565' }}>
                          Published daily assignment &amp; attendance reminders (IST)
                        </div>
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={handleToggleBrowserReminders}
                    >
                      <Bell size={15} />
                      <span>
                        {browserRemindersEnabled
                          ? 'Browser Reminders On'
                          : 'Enable Browser Reminders'}
                      </span>
                    </Button>
                  </div>

                  {reminderPrefNotice && (
                    <div
                      style={{
                        fontSize: '0.8rem',
                        color: '#334155',
                        backgroundColor: '#F8FAFC',
                        border: '1px solid #E2E8F0',
                        padding: '0.55rem 0.85rem',
                        borderRadius: '8px',
                      }}
                    >
                      {reminderPrefNotice}
                    </div>
                  )}

                  {activeReminders.length > 0 && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
                      {activeReminders.map((rem) => (
                        <div
                          key={rem.key}
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            flexWrap: 'wrap',
                            gap: '0.65rem',
                            padding: '0.75rem 1rem',
                            borderRadius: '10px',
                            backgroundColor:
                              rem.stage === 'WINDOW_OPEN'
                                ? '#DCFCE7'
                                : rem.stage === 'BEFORE_30M'
                                  ? '#FEF3C7'
                                  : '#EFF6FF',
                            border: `1px solid ${
                              rem.stage === 'WINDOW_OPEN'
                                ? '#86EFAC'
                                : rem.stage === 'BEFORE_30M'
                                  ? '#FCD34D'
                                  : '#BFDBFE'
                            }`,
                            color:
                              rem.stage === 'WINDOW_OPEN'
                                ? '#166534'
                                : rem.stage === 'BEFORE_30M'
                                  ? '#92400E'
                                  : '#1E40AF',
                            fontSize: '0.85rem',
                          }}
                        >
                          <div>
                            <strong>{rem.title}:</strong> {rem.message}
                          </div>
                          <Button
                            type="button"
                            variant="outline"
                            onClick={() => setActiveTab(rem.targetTab)}
                            style={{ fontSize: '0.78rem', padding: '5px 10px' }}
                          >
                            {rem.targetTab === 'attendance' ? 'Open Attendance' : 'View Schedule'}
                          </Button>
                        </div>
                      ))}
                    </div>
                  )}

                  {tomorrowShift ? (
                    <div
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '0.85rem',
                        padding: '1rem 1.25rem',
                        borderRadius: '12px',
                        backgroundColor: '#F8FAFC',
                        border: '1px solid #E2E8F0',
                      }}
                    >
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          flexWrap: 'wrap',
                          gap: '0.5rem',
                        }}
                      >
                        <div style={{ fontWeight: 750, color: '#183B2A', fontSize: '0.98rem' }}>
                          {formatIstDateWithWeekday(tomorrowShift.work_date)} &bull;{' '}
                          {formatTime24To12(tomorrowShift.shift_start_time)} –{' '}
                          {formatTime24To12(tomorrowShift.shift_end_time)} IST
                          {tomorrowShift.is_overnight ? ' (Overnight)' : ''}
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                          {tomorrowCountdown && (
                            <span
                              style={{
                                fontSize: '0.78rem',
                                fontWeight: 700,
                                padding: '0.2rem 0.65rem',
                                borderRadius: '999px',
                                backgroundColor: '#EFF6FF',
                                color: '#1E40AF',
                                border: '1px solid #BFDBFE',
                              }}
                            >
                              {tomorrowCountdown}
                            </span>
                          )}
                          <span
                            style={{
                              fontSize: '0.75rem',
                              fontWeight: 700,
                              padding: '0.2rem 0.65rem',
                              borderRadius: '999px',
                              backgroundColor: '#DBEAFE',
                              color: '#1D4ED8',
                              border: '1px solid #93C5FD',
                            }}
                          >
                            {tomorrowShift.status.replace('_', ' ')}
                          </span>
                        </div>
                      </div>

                      <div
                        style={{
                          display: 'grid',
                          gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                          gap: '0.75rem',
                          fontSize: '0.84rem',
                        }}
                      >
                        <div>
                          <div style={{ color: '#64748B', fontWeight: 600 }}>Vehicle</div>
                          <strong style={{ color: '#1E293B' }}>
                            {tomorrowShift.vehicle_registration
                              ? `${tomorrowShift.vehicle_registration}${tomorrowShift.vehicle_type ? ` (${tomorrowShift.vehicle_type.replace('_', ' ')})` : ''}`
                              : 'Not assigned'}
                          </strong>
                        </div>
                        <div>
                          <div style={{ color: '#64748B', fontWeight: 600 }}>Route</div>
                          <strong style={{ color: '#0369A1' }}>
                            {tomorrowShift.route_name || 'Not assigned'}
                          </strong>
                        </div>
                        <div>
                          <div style={{ color: '#64748B', fontWeight: 600 }}>Operational Ward</div>
                          <strong style={{ color: '#1E293B' }}>
                            {tomorrowShift.ward_name || ward?.display_name || tomorrowShift.ward_code || 'Assigned Ward'}
                          </strong>
                        </div>
                        <div>
                          <div style={{ color: '#64748B', fontWeight: 600 }}>Muster Station</div>
                          <strong style={{ color: '#1E293B' }}>
                            {tomorrowShift.muster_point_name || driverAssignment?.muster_point_name || 'Ward Default'}
                          </strong>
                          <div style={{ fontSize: '0.76rem', color: '#64748B' }}>
                            {driverAssignment?.geofence_radius_meters || 150}m GPS geofence
                          </div>
                        </div>
                      </div>

                      {tomorrowWindowInfo && (
                        <div style={{ fontSize: '0.82rem', color: '#334155', fontWeight: 600 }}>
                          <strong>Check-in opens:</strong> {tomorrowWindowInfo.opensLabel} &bull;{' '}
                          <strong>Check-in closes:</strong> {tomorrowWindowInfo.closesLabel}
                        </div>
                      )}
                    </div>
                  ) : (
                    <div
                      style={{
                        padding: '1rem 1.25rem',
                        borderRadius: '12px',
                        backgroundColor: '#F8FAFC',
                        border: '1px dashed #CBD5E1',
                        color: '#64748B',
                        fontSize: '0.88rem',
                      }}
                    >
                      No shift is currently scheduled for tomorrow. Please contact your ward supervisor.
                    </div>
                  )}

                  <div style={{ fontSize: '0.75rem', color: '#64748B' }}>
                    Note: Browser reminders work while this dashboard tab is open. Background mobile push notifications require server-side Web Push (VAPID) configuration.
                  </div>
                </div>

                {/* Top Row: Duty Shift Controller & Vehicle Allocation */}
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))',
                    gap: '1.25rem',
                  }}
                >
                  {/* CARD 1: Duty Status Control */}
                  <div
                    style={{
                      backgroundColor: '#FFFFFF',
                      borderRadius: '16px',
                      padding: '1.5rem',
                      border: '1px solid #D5E3D7',
                      boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                    }}
                  >
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '1rem' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                          <div
                            style={{
                              padding: '8px',
                              borderRadius: '10px',
                              backgroundColor: isOnDuty ? '#E8F5E9' : '#F1F5F9',
                              color: isOnDuty ? '#2E7D32' : '#64748B',
                            }}
                          >
                            <Clock size={20} />
                          </div>
                          <h2 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 750, color: '#183B2A' }}>
                            Shift Duty Control
                          </h2>
                        </div>
                        <span
                          style={{
                            fontSize: '0.78rem',
                            fontWeight: 700,
                            padding: '4px 12px',
                            borderRadius: '999px',
                            backgroundColor: isOnDuty ? '#E8F5E9' : '#F1F5F9',
                            color: isOnDuty ? '#166534' : '#64748B',
                            border: `1px solid ${isOnDuty ? '#86EFAC' : '#E2E8F0'}`,
                          }}
                        >
                          {isOnDuty ? '● Active Shift' : '○ Shift Idle'}
                        </span>
                      </div>

                      <p style={{ fontSize: '0.88rem', color: '#5A7565', lineHeight: 1.5, margin: '0 0 1.25rem' }}>
                        {isOnDuty
                          ? 'Your shift is currently active. High-frequency GPS telemetry is being transmitted periodically to city official command.'
                          : 'Step 1: Complete OTP & GPS check-in during your 30-minute shift window (marks your shift In Progress). Step 2: Click Start Duty Shift to set your vehicle On Duty and begin GPS broadcasting.'}
                      </p>

                      {isOnDuty && driverContext?.duty_start_time && (
                        <div
                          style={{
                            padding: '0.75rem 1rem',
                            borderRadius: '10px',
                            backgroundColor: '#F8FAFC',
                            border: '1px solid #E2E8F0',
                            fontSize: '0.82rem',
                            color: '#334155',
                            marginBottom: '1.25rem',
                            display: 'flex',
                            alignItems: 'center',
                            gap: '0.5rem',
                          }}
                        >
                          <Clock size={16} color="#16A34A" />
                          <span>
                            Shift Started:{' '}
                            <strong>
                              {new Date(driverContext.duty_start_time).toLocaleTimeString([], {
                                hour: '2-digit',
                                minute: '2-digit',
                              })}
                            </strong>{' '}
                            ({new Date(driverContext.duty_start_time).toLocaleDateString()})
                          </span>
                        </div>
                      )}

                      {!isOnDuty && todayAttendance?.check_in_at && !todayAttendance?.check_out_at && (
                        <div
                          style={{
                            padding: '0.75rem 1rem',
                            borderRadius: '10px',
                            backgroundColor: '#F8FAFC',
                            border: '1px solid #E2E8F0',
                            fontSize: '0.82rem',
                            color: '#334155',
                            marginBottom: '1.25rem',
                            display: 'flex',
                            alignItems: 'center',
                            gap: '0.5rem',
                          }}
                        >
                          <Clock size={16} color="#64748B" />
                          <span>
                            Attendance Checked In:{' '}
                            <strong>
                              {new Date(todayAttendance.check_in_at).toLocaleTimeString([], {
                                hour: '2-digit',
                                minute: '2-digit',
                              })}
                            </strong>{' '}
                            — {isLinkedShiftCancelled ? 'Shift cancelled' : isLinkedShiftEnded ? 'Shift ended' : 'Duty not started yet'}
                          </span>
                        </div>
                      )}

                      {!isOnDuty && todayAttendance?.check_in_at && todayAttendance?.check_out_at && (
                        <div
                          style={{
                            padding: '0.75rem 1rem',
                            borderRadius: '10px',
                            backgroundColor: '#F8FAFC',
                            border: '1px solid #E2E8F0',
                            fontSize: '0.82rem',
                            color: '#334155',
                            marginBottom: '1.25rem',
                            display: 'flex',
                            alignItems: 'center',
                            gap: '0.5rem',
                          }}
                        >
                          <Clock size={16} color="#64748B" />
                          <span>
                            Last Shift Completed:{' '}
                            <strong>
                              {new Date(todayAttendance.check_in_at).toLocaleTimeString([], {
                                hour: '2-digit',
                                minute: '2-digit',
                              })}
                            </strong>{' '}
                            –{' '}
                            <strong>
                              {new Date(todayAttendance.check_out_at).toLocaleTimeString([], {
                                hour: '2-digit',
                                minute: '2-digit',
                              })}
                            </strong>{' '}
                            ({new Date(todayAttendance.check_out_at).toLocaleDateString()})
                          </span>
                        </div>
                      )}
                    </div>

                    {/* Duty Shift Action Button */}
                    <div>
                      {isOnDuty ? (
                        <Button
                          type="button"
                          variant="primary"
                          onClick={handleEndDuty}
                          disabled={isSubmittingDuty}
                          style={{
                            width: '100%',
                            padding: '1rem',
                            backgroundColor: '#DC2626',
                            borderColor: '#DC2626',
                            color: '#FFFFFF',
                            fontSize: '1.05rem',
                            fontWeight: 800,
                            borderRadius: '12px',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            gap: '0.6rem',
                          }}
                        >
                          <Power size={20} />
                          <span>{isSubmittingDuty ? 'Ending Duty...' : 'END DUTY SHIFT'}</span>
                        </Button>
                      ) : (
                        <Button
                          type="button"
                          variant="primary"
                          onClick={handleStartDuty}
                          disabled={
                            isSubmittingDuty ||
                            !vehicle ||
                            !todayAttendance?.check_in_at ||
                            Boolean(todayAttendance?.check_out_at) ||
                            isLinkedShiftBlocked
                          }
                          style={{
                            width: '100%',
                            padding: '1rem',
                            backgroundColor:
                              !vehicle ||
                              !todayAttendance?.check_in_at ||
                              Boolean(todayAttendance?.check_out_at) ||
                              isLinkedShiftBlocked
                                ? '#94A3B8'
                                : '#1B4D3E',
                            borderColor:
                              !vehicle ||
                              !todayAttendance?.check_in_at ||
                              Boolean(todayAttendance?.check_out_at) ||
                              isLinkedShiftBlocked
                                ? '#94A3B8'
                                : '#1B4D3E',
                            color: '#FFFFFF',
                            fontSize: '1.05rem',
                            fontWeight: 800,
                            borderRadius: '12px',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            gap: '0.6rem',
                          }}
                        >
                          <Power size={20} />
                          <span>{isSubmittingDuty ? 'Starting Duty...' : 'START DUTY SHIFT'}</span>
                        </Button>
                      )}

                      {!vehicle && (
                        <div style={{ marginTop: '0.75rem', fontSize: '0.8rem', color: '#D97706', textAlign: 'center' }}>
                          * A collection vehicle must be assigned by a supervisor before duty can start.
                        </div>
                      )}
                      {vehicle && !isOnDuty && !todayAttendance?.check_in_at && (
                        <div style={{ marginTop: '0.75rem', fontSize: '0.8rem', color: '#D97706', textAlign: 'center' }}>
                          * Complete OTP &amp; GPS check-in in the{' '}
                          <button
                            type="button"
                            onClick={() => setActiveTab('attendance')}
                            style={{
                              background: 'none',
                              border: 'none',
                              padding: 0,
                              color: '#063321',
                              fontWeight: 700,
                              textDecoration: 'underline',
                              cursor: 'pointer',
                              fontSize: 'inherit',
                            }}
                          >
                            Attendance
                          </button>{' '}
                          tab before starting duty.
                        </div>
                      )}
                      {vehicle && !isOnDuty && Boolean(todayAttendance?.check_out_at) && (
                        <div style={{ marginTop: '0.75rem', fontSize: '0.8rem', color: '#64748B', textAlign: 'center' }}>
                          * Today&apos;s attendance is already checked out. Another duty shift cannot start today.
                        </div>
                      )}
                      {vehicle && !isOnDuty && Boolean(todayAttendance?.check_in_at) && !todayAttendance?.check_out_at && isLinkedShiftBlocked && (
                        <div style={{ marginTop: '0.75rem', fontSize: '0.8rem', color: '#64748B', textAlign: 'center' }}>
                          * {isLinkedShiftCancelled ? "Today's shift has been cancelled." : "Today's shift has ended."} Please contact your ward supervisor.
                        </div>
                      )}
                    </div>
                  </div>

                  {/* CARD 2: Assigned Fleet Vehicle */}
                  <div
                    style={{
                      backgroundColor: '#FFFFFF',
                      borderRadius: '16px',
                      padding: '1.5rem',
                      border: '1px solid #D5E3D7',
                      boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                    }}
                  >
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '1rem' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                          <div
                            style={{
                              padding: '8px',
                              borderRadius: '10px',
                              backgroundColor: vehicle ? '#E8F5E9' : '#FEF3C7',
                              color: vehicle ? '#1B4D3E' : '#B45309',
                            }}
                          >
                            <Truck size={20} />
                          </div>
                          <h2 style={{ margin: 0, fontSize: '1.15rem', fontWeight: 750, color: '#183B2A' }}>
                            Assigned Fleet Unit
                          </h2>
                        </div>
                        <span
                          style={{
                            fontSize: '0.78rem',
                            fontWeight: 700,
                            padding: '4px 12px',
                            borderRadius: '999px',
                            backgroundColor: vehicle ? '#E8F5E9' : '#FEF3C7',
                            color: vehicle ? '#166534' : '#B45309',
                            border: `1px solid ${vehicle ? '#86EFAC' : '#FDE68A'}`,
                          }}
                        >
                          {vehicle ? 'Authorized Assignment' : 'Unassigned'}
                        </span>
                      </div>

                      {vehicle ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
                          <div
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              padding: '0.85rem 1rem',
                              backgroundColor: '#F8FAFC',
                              borderRadius: '12px',
                              border: '1px solid #E2E8F0',
                            }}
                          >
                            <span style={{ fontSize: '0.85rem', color: '#64748B', fontWeight: 600 }}>Registration:</span>
                            <span style={{ fontSize: '1.25rem', fontWeight: 800, color: '#0F172A', letterSpacing: '0.04em' }}>
                              {vehicle.registration_number}
                            </span>
                          </div>

                          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
                            <div style={{ padding: '0.65rem 0.85rem', backgroundColor: '#F8FAFC', borderRadius: '10px' }}>
                              <div style={{ fontSize: '0.75rem', color: '#64748B' }}>Classification</div>
                              <div style={{ fontSize: '0.9rem', fontWeight: 700, color: '#1E293B', textTransform: 'capitalize' }}>
                                {vehicle.vehicle_type.toLowerCase().replace('_', ' ')}
                              </div>
                            </div>
                            <div style={{ padding: '0.65rem 0.85rem', backgroundColor: '#F8FAFC', borderRadius: '10px' }}>
                              <div style={{ fontSize: '0.75rem', color: '#64748B' }}>Operating Ward</div>
                              <div style={{ fontSize: '0.9rem', fontWeight: 700, color: '#1E293B' }}>
                                {ward?.ward_code || 'Ward 4'}
                              </div>
                            </div>
                          </div>

                          {route && (
                            <div
                              style={{
                                padding: '0.75rem 1rem',
                                borderRadius: '10px',
                                backgroundColor: '#E8F5E9',
                                border: '1px solid #C8E6C9',
                                display: 'flex',
                                alignItems: 'center',
                                gap: '0.6rem',
                                fontSize: '0.82rem',
                                color: '#1B4D3E',
                              }}
                            >
                              <Route size={16} />
                              <span>
                                Assigned Route: <strong>{route.name}</strong>
                              </span>
                            </div>
                          )}
                        </div>
                      ) : (
                        <div
                          style={{
                            padding: '1.75rem 1.25rem',
                            textAlign: 'center',
                            backgroundColor: '#FFFBEB',
                            borderRadius: '12px',
                            border: '1px solid #FDE68A',
                          }}
                        >
                          <AlertTriangle size={36} color="#D97706" style={{ margin: '0 auto 0.5rem' }} />
                          <h4 style={{ margin: '0 0 0.25rem', fontSize: '1rem', fontWeight: 750, color: '#92400E' }}>
                            No Vehicle Assigned
                          </h4>
                          <p style={{ margin: 0, fontSize: '0.84rem', color: '#B45309', lineHeight: 1.4 }}>
                            You have not been assigned a collection vehicle. Please contact your BBMP supervisor or municipal administrator to link a vehicle to your account.
                          </p>
                        </div>
                      )}
                    </div>

                    <div style={{ marginTop: '1rem', fontSize: '0.78rem', color: '#64748B' }}>
                      * Official vehicle assignments are managed and verified by Ward Supervisors.
                    </div>
                  </div>
                </div>

                {/* Middle Row: Interactive Driver Map & Navigation */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    border: '1px solid #D5E3D7',
                    overflow: 'hidden',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    display: 'flex',
                    flexDirection: 'column',
                  }}
                >
                  {/* Map Header with Civic Navigation Controls */}
                  <div
                    style={{
                      padding: '1rem 1.5rem',
                      borderBottom: '1px solid #E2E8F0',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: '0.75rem',
                      backgroundColor: '#FFFFFF',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                      <MapPin size={20} color="#183B2A" />
                      <div>
                        <h3 style={{ margin: 0, fontSize: '1.05rem', fontWeight: 750, color: '#183B2A' }}>
                          {isLiveGps ? 'Live Fleet GPS Tracking & Position' : 'Fleet GPS Position & Map'}
                        </h3>
                        <p style={{ margin: '0.15rem 0 0', fontSize: '0.8rem', color: '#5A7565' }}>
                          {isLiveGps
                            ? 'Recent live telemetry plotted on BBMP municipal collection corridor'
                            : isGpsStale
                              ? 'Last known server-recorded position (historical — not active live tracking)'
                              : !isOnDuty
                                ? 'Driver is OFF DUTY. Active GPS broadcasting is not running.'
                                : 'Awaiting fresh GPS telemetry from driver device'}
                        </p>
                      </div>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
                      {/* Telemetry Status Badge */}
                      <span
                        style={{
                          fontSize: '0.75rem',
                          fontWeight: 700,
                          padding: '4px 10px',
                          borderRadius: '999px',
                          backgroundColor: gpsStateBadge.bg,
                          color: gpsStateBadge.color,
                          border: `1px solid ${gpsStateBadge.border}`,
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '0.35rem',
                        }}
                      >
                        {gpsStateBadge.label}
                      </span>

                      {/* Map Layer Mode Switcher */}
                      <div
                        style={{
                          display: 'inline-flex',
                          borderRadius: '8px',
                          border: '1px solid #CBD5E1',
                          overflow: 'hidden',
                        }}
                      >
                        <button
                          type="button"
                          onClick={() => setMapMode('street')}
                          style={{
                            padding: '4px 10px',
                            fontSize: '0.78rem',
                            fontWeight: 700,
                            border: 'none',
                            backgroundColor: mapMode === 'street' ? '#1B4D3E' : '#FFFFFF',
                            color: mapMode === 'street' ? '#FFFFFF' : '#475569',
                            cursor: 'pointer',
                          }}
                        >
                          Street
                        </button>
                        <button
                          type="button"
                          onClick={() => setMapMode('satellite')}
                          style={{
                            padding: '4px 10px',
                            fontSize: '0.78rem',
                            fontWeight: 700,
                            border: 'none',
                            backgroundColor: mapMode === 'satellite' ? '#1B4D3E' : '#FFFFFF',
                            color: mapMode === 'satellite' ? '#FFFFFF' : '#475569',
                            cursor: 'pointer',
                          }}
                        >
                          Satellite
                        </button>
                      </div>

                      <Button
                        type="button"
                        variant="outline"
                        onClick={handleRecenter}
                        disabled={!lastCoords}
                        style={{ fontSize: '0.8rem', padding: '5px 12px' }}
                      >
                        <Crosshair size={14} />
                        <span>Recenter</span>
                      </Button>
                    </div>
                  </div>

                  {/* Leaflet Map Canvas */}
                  {tileError && (
                    <div style={{ padding: '0.6rem 1.5rem', backgroundColor: '#FEF2F2', color: '#991B1B', fontSize: '0.82rem', borderBottom: '1px solid #FECACA' }}>
                      Map tiles could not be loaded. Check your network connection or switch between Street and Satellite view.
                    </div>
                  )}
                  {!lastCoords && (
                    <div style={{ padding: '0.6rem 1.5rem', backgroundColor: '#FFFBEB', color: '#92400E', fontSize: '0.82rem', borderBottom: '1px solid #FDE68A' }}>
                      No GPS coordinates available yet. Start duty or allow browser location access to display your live vehicle position.
                    </div>
                  )}
                  {lastCoords && isGpsStale && (
                    <div style={{ padding: '0.6rem 1.5rem', backgroundColor: '#FFFBEB', color: '#92400E', fontSize: '0.82rem', borderBottom: '1px solid #FDE68A' }}>
                      Last recorded GPS position is stale (older than 15 minutes). Showing last known location.
                    </div>
                  )}
                  <div
                    ref={mapContainerRef}
                    style={{
                      width: '100%',
                      height: '420px',
                      minHeight: '360px',
                      backgroundColor: '#E2E8F0',
                      position: 'relative',
                      zIndex: 1,
                    }}
                  />

                  {/* Map Footer status */}
                  <div
                    style={{
                      padding: '0.75rem 1.5rem',
                      backgroundColor: '#F8FAFC',
                      borderTop: '1px solid #E2E8F0',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: '0.75rem',
                      fontSize: '0.82rem',
                      color: '#64748B',
                    }}
                  >
                    <span>
                      {coordSource === 'server' ? 'Coordinates (Server):' : 'Device GPS (Unsynced):'}{' '}
                      <strong style={{ color: '#0F172A', fontFamily: 'monospace' }}>
                        {lastCoords
                          ? `${lastCoords.latitude.toFixed(5)}, ${lastCoords.longitude.toFixed(5)}`
                          : 'Awaiting device fix'}
                      </strong>
                    </span>
                    <span>
                      Accuracy: <strong style={{ color: '#0F172A' }}>{lastCoords?.accuracy ? `±${Math.round(lastCoords.accuracy)} meters` : '—'}</strong>
                    </span>
                    <span>
                      Speed:{' '}
                      <strong style={{ color: '#0F172A' }}>
                        {typeof lastCoords?.speed === 'number' && Number.isFinite(lastCoords.speed)
                          ? `${Math.round(lastCoords.speed * 3.6)} km/h`
                          : '—'}
                      </strong>
                    </span>
                    <span>
                      Last Telemetry (IST):{' '}
                      <strong style={{ color: '#0F172A' }}>
                        {lastPingTime
                          ? `${lastPingTime.toLocaleTimeString('en-IN', {
                              timeZone: 'Asia/Kolkata',
                              hour: '2-digit',
                              minute: '2-digit',
                              second: '2-digit',
                              hour12: true,
                            })} IST`
                          : 'No telemetry recorded'}
                      </strong>
                    </span>
                  </div>
                </div>

                {/* Bottom Row: Telemetry Health & Live Events Log */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.5rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '1rem',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                      <div
                        style={{
                          padding: '6px',
                          borderRadius: '8px',
                          backgroundColor: isGpsActive ? '#E8F5E9' : '#F1F5F9',
                          color: isGpsActive ? '#1B4D3E' : '#64748B',
                        }}
                      >
                        {isGpsActive ? <Wifi size={18} /> : <WifiOff size={18} />}
                      </div>
                      <h3 style={{ margin: 0, fontSize: '1.05rem', fontWeight: 750, color: '#183B2A' }}>
                        Driver Shift Activity &amp; Ingestion Log
                      </h3>
                    </div>

                    <span style={{ fontSize: '0.78rem', color: '#64748B' }}>
                      Auto-purges older events (Max 20 retained in session)
                    </span>
                  </div>

                  {gpsError && (
                    <Alert type="warning" title="GPS Device Notice">
                      {gpsError}
                    </Alert>
                  )}

                  <div
                    style={{
                      backgroundColor: '#F8FAFC',
                      borderRadius: '12px',
                      border: '1px solid #E2E8F0',
                      padding: '0.5rem',
                      maxHeight: '180px',
                      overflowY: 'auto',
                      fontSize: '0.8rem',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '0.4rem',
                    }}
                  >
                    {activityLogs.length > 0 ? (
                      activityLogs.map((log) => (
                        <div
                          key={log.id}
                          style={{
                            display: 'flex',
                            alignItems: 'flex-start',
                            gap: '0.75rem',
                            padding: '4px 8px',
                            borderRadius: '6px',
                            backgroundColor: log.type === 'error' ? '#FEE2E2' : log.type === 'success' ? '#F0FDF4' : 'transparent',
                            color: log.type === 'error' ? '#DC2626' : log.type === 'success' ? '#15803D' : '#334155',
                          }}
                        >
                          <span style={{ color: '#94A3B8', fontFamily: 'monospace', minWidth: '65px' }}>
                            {log.time}
                          </span>
                          <span style={{ fontWeight: 500 }}>{log.message}</span>
                        </div>
                      ))
                    ) : (
                      <div style={{ color: '#94A3B8', textAlign: 'center', padding: '1.5rem' }}>
                        No activity events recorded yet. Start duty to begin telemetry broadcasting.
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* TAB: MY WORK SCHEDULE */}
            {activeTab === 'schedule' && (
              <MyDailyScheduleCard
                title="My Daily Work Schedules"
                schedules={myDailySchedules}
                onRefresh={loadDriverData}
                now={now}
              />
            )}

            {/* TAB 2: LIVE GPS TELEMETRY DEEP-DIVE */}
            {activeTab === 'tracking' && (
              <div
                style={{
                  backgroundColor: '#FFFFFF',
                  borderRadius: '16px',
                  padding: '1.75rem',
                  border: '1px solid #D5E3D7',
                  boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '1.25rem', flexWrap: 'wrap', gap: '0.75rem' }}>
                  <div>
                    <h2 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 750, color: '#183B2A' }}>
                      Expanded GPS Telemetry &amp; Device Diagnostics
                    </h2>
                    <p style={{ margin: '0.2rem 0 0', fontSize: '0.85rem', color: '#5A7565' }}>
                      Inspect WGS 84 spatial coordinates, device signal precision, and transmission heartbeat.
                    </p>
                  </div>

                  <Button
                    type="button"
                    variant="primary"
                    onClick={obtainCurrentGps}
                    style={{ fontSize: '0.82rem', padding: '6px 14px', backgroundColor: '#1B4D3E' }}
                  >
                    <RefreshCw size={14} />
                    <span>Broadcast GPS Fix Now</span>
                  </Button>
                </div>

                {/* Diagnostics Grid */}
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                    gap: '1rem',
                    marginBottom: '1.5rem',
                  }}
                >
                  <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                    <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Latitude (Y)</div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#0F172A', fontFamily: 'monospace' }}>
                      {lastCoords?.latitude.toFixed(6) ?? '—'}
                    </div>
                  </div>
                  <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                    <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Longitude (X)</div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#0F172A', fontFamily: 'monospace' }}>
                      {lastCoords?.longitude.toFixed(6) ?? '—'}
                    </div>
                  </div>
                  <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                    <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Signal Accuracy</div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#0F172A' }}>
                      {lastCoords?.accuracy ? `±${Math.round(lastCoords.accuracy)} meters` : '—'}
                    </div>
                  </div>
                  <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                    <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Ground Speed</div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#0F172A' }}>
                      {lastCoords?.speed ? `${Math.round(lastCoords.speed * 3.6)} km/h` : '0 km/h'}
                    </div>
                  </div>
                </div>

                {/* Expanded Map View */}
                <div
                  ref={trackingMapContainerRef}
                  style={{
                    width: '100%',
                    height: '460px',
                    borderRadius: '12px',
                    border: '1px solid #CBD5E1',
                    overflow: 'hidden',
                    position: 'relative',
                    zIndex: 1,
                  }}
                />
              </div>
            )}

            {/* TAB 3: VEHICLE & ROUTE INFO */}
            {activeTab === 'vehicle' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.75rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                  }}
                >
                  <h2 style={{ margin: '0 0 0.4rem', fontSize: '1.25rem', fontWeight: 750, color: '#183B2A' }}>
                    Municipal Fleet Vehicle Record
                  </h2>
                  <p style={{ margin: '0 0 1.25rem', fontSize: '0.85rem', color: '#5A7565' }}>
                    Technical profile and operational telemetry specifications for your assigned unit.
                  </p>

                  {vehicle ? (
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '1rem' }}>
                      <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                        <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Registration Number</div>
                        <div style={{ fontSize: '1.25rem', fontWeight: 800, color: '#0F172A' }}>
                          {vehicle.registration_number}
                        </div>
                      </div>
                      <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                        <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Vehicle Type</div>
                        <div style={{ fontSize: '1.1rem', fontWeight: 750, color: '#0F172A', textTransform: 'capitalize' }}>
                          {vehicle.vehicle_type.toLowerCase().replace('_', ' ')}
                        </div>
                      </div>
                      <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                        <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Assigned Ward</div>
                        <div style={{ fontSize: '1.1rem', fontWeight: 750, color: '#0F172A' }}>
                          {ward?.display_name || 'Ward 4 - Yelahanka Satellite Town'}
                        </div>
                      </div>
                      <div style={{ padding: '1rem', backgroundColor: '#F8FAFC', borderRadius: '12px', border: '1px solid #E2E8F0' }}>
                        <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Public Map Broadcast</div>
                        <div style={{ fontSize: '1.1rem', fontWeight: 750, color: vehicle.is_published ? '#15803D' : '#64748B' }}>
                          {vehicle.is_published ? 'Published to Citizens' : 'Internal Fleet Only'}
                        </div>
                      </div>
                    </div>
                  ) : (
                    <Alert type="warning" title="No Vehicle Assigned">
                      No vehicle is currently associated with your driver account. Contact your ward supervisor to assign a collection vehicle.
                    </Alert>
                  )}
                </div>

                {/* Pre-Trip Safety Inspection Checklist */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.5rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                  }}
                >
                  <h3 style={{ margin: '0 0 0.5rem', fontSize: '1.1rem', fontWeight: 750, color: '#183B2A' }}>
                    Pre-Trip Driver Safety &amp; Equipment Checklist
                  </h3>
                  <p style={{ margin: '0 0 1rem', fontSize: '0.85rem', color: '#5A7565' }}>
                    Mandatory daily inspection items before deploying on municipal collection routes.
                  </p>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '0.75rem' }}>
                    {[
                      { key: 'brakes' as const, label: 'Service Brakes & Steering Responsive' },
                      { key: 'tires' as const, label: 'Tire Pressure & Tread Condition Verified' },
                      { key: 'fuel' as const, label: 'Fuel / EV Battery Level Adequate' },
                      { key: 'beacon' as const, label: 'Mirrors, Warning Beacons & GPS Active' },
                      { key: 'safety' as const, label: 'Safety First Aid Kit & Reflective Vest Present' },
                      { key: 'hydraulics' as const, label: 'Compactor / Tipper Hydraulics Operational' },
                    ].map((item) => (
                      <label
                        key={item.key}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: '0.75rem',
                          padding: '0.85rem 1rem',
                          borderRadius: '10px',
                          backgroundColor: checklist[item.key] ? '#F0FDF4' : '#F8FAFC',
                          border: `1px solid ${checklist[item.key] ? '#86EFAC' : '#E2E8F0'}`,
                          cursor: 'pointer',
                          fontSize: '0.85rem',
                          fontWeight: 600,
                          color: checklist[item.key] ? '#166534' : '#475569',
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={checklist[item.key]}
                          onChange={(e) => setChecklist((prev) => ({ ...prev, [item.key]: e.target.checked }))}
                          style={{ accentColor: '#1B4D3E', width: '16px', height: '16px' }}
                        />
                        <span>{item.label}</span>
                      </label>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {/* TAB 4: DRIVER ATTENDANCE & OTP VERIFICATION */}
            {activeTab === 'attendance' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
                {attendanceError && (
                  <Alert type="danger" title="Attendance Notice">
                    {attendanceError}
                  </Alert>
                )}
                {attendanceSuccess && (
                  <Alert type="success" title="Success">
                    {attendanceSuccess}
                  </Alert>
                )}

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))',
                    gap: '1.25rem',
                  }}
                >
                  {/* Card 1: Today's Status & Assigned Muster Depot */}
                  <div
                    style={{
                      backgroundColor: '#FFFFFF',
                      borderRadius: '16px',
                      padding: '1.5rem',
                      border: '1px solid #D5E3D7',
                      boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    }}
                  >
                    <h3 style={{ margin: '0 0 0.75rem 0', fontSize: '1.05rem', fontWeight: 700, color: '#063321' }}>
                      Today&apos;s Attendance Status
                    </h3>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', fontSize: '0.9rem', color: '#334155' }}>
                      <div>
                        <strong>Ward:</strong> {driverAssignment?.ward_name || driverContext?.assigned_ward?.display_name || 'Not assigned'}
                      </div>
                      <div>
                        <strong>Muster Station:</strong>{' '}
                        {driverAssignment?.muster_point_name
                          ? `${driverAssignment.muster_point_name} (${driverAssignment.geofence_radius_meters ?? 150}m geofence)`
                          : 'No active muster station assigned'}
                      </div>
                      <div>
                        <strong>Status:</strong>{' '}
                        <span
                          style={{
                            padding: '2px 10px',
                            borderRadius: '999px',
                            fontWeight: 700,
                            fontSize: '0.8rem',
                            backgroundColor: todayAttendance?.status === 'PRESENT' ? '#DCFCE7' : todayAttendance ? '#FEF3C7' : '#F1F5F9',
                            color: todayAttendance?.status === 'PRESENT' ? '#166534' : todayAttendance ? '#92400E' : '#475569',
                          }}
                        >
                          {todayAttendance ? todayAttendance.status : 'NOT CHECKED IN'}
                        </span>
                      </div>
                      {todayAttendance?.check_in_at && (
                        <div>
                          <strong>Checked In:</strong> {new Date(todayAttendance.check_in_at).toLocaleTimeString()}
                        </div>
                      )}
                      {todayAttendance?.check_out_at && (
                        <div>
                          <strong>Checked Out:</strong> {new Date(todayAttendance.check_out_at).toLocaleTimeString()}
                        </div>
                      )}
                      {todayAttendance?.exception_reason && (
                        <div style={{ color: '#B45309', fontSize: '0.85rem' }}>
                          <strong>Note:</strong> {todayAttendance.exception_reason}
                        </div>
                      )}
                    </div>

                    {todayAttendance && !todayAttendance.check_out_at && (
                      <div style={{ marginTop: '1.25rem' }}>
                        <Button
                          variant="secondary"
                          onClick={handleAttendanceCheckOut}
                          disabled={isSubmittingCheckOut || isFetchingAttGps}
                        >
                          {isSubmittingCheckOut ? 'Checking Out...' : 'Submit Shift Check-Out'}
                        </Button>
                      </div>
                    )}
                  </div>

                  {/* Card 2: OTP + GPS Geofence Check-In */}
                  <div
                    style={{
                      backgroundColor: '#FFFFFF',
                      borderRadius: '16px',
                      padding: '1.5rem',
                      border: '1px solid #D5E3D7',
                      boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    }}
                  >
                    <h3 style={{ margin: '0 0 0.75rem 0', fontSize: '1.05rem', fontWeight: 700, color: '#063321' }}>
                      OTP &amp; Geofence Check-In
                    </h3>

                    {todayAttendance ? (
                      <p style={{ margin: 0, color: '#166534', fontSize: '0.9rem' }}>
                        Attendance is already recorded for today ({todayAttendance.status}).
                      </p>
                    ) : (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
                        <div>
                          <Button
                            onClick={handleRequestAttendanceOtp}
                            disabled={isRequestingOtp}
                          >
                            {isRequestingOtp ? 'Sending OTP...' : otpChallenge ? 'Resend Attendance OTP' : '1. Request Email OTP'}
                          </Button>
                          {otpChallenge && (
                            <div style={{ marginTop: '0.4rem', fontSize: '0.82rem', color: '#475569' }}>
                              Expires in {Math.floor(otpCountdown / 60)}:{String(otpCountdown % 60).padStart(2, '0')}
                              {otpChallenge.dev_otp ? ` (Dev OTP: ${otpChallenge.dev_otp})` : ''}
                            </div>
                          )}
                        </div>

                        {otpChallenge && (
                          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                            <input
                              type="text"
                              inputMode="numeric"
                              maxLength={6}
                              value={otpInput}
                              onChange={(e) => setOtpInput(e.target.value.replace(/\D/g, ''))}
                              placeholder="Enter 6-digit OTP"
                              disabled={otpVerified}
                              style={{
                                padding: '0.55rem 0.75rem',
                                borderRadius: '8px',
                                border: '1px solid #CBD5E1',
                                fontSize: '0.95rem',
                                width: '160px',
                              }}
                            />
                            <Button
                              variant="secondary"
                              onClick={handleVerifyAttendanceOtp}
                              disabled={isVerifyingOtp || otpVerified || otpInput.length !== 6}
                            >
                              {otpVerified ? 'Verified' : isVerifyingOtp ? 'Verifying...' : '2. Verify OTP'}
                            </Button>
                          </div>
                        )}

                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.6rem', alignItems: 'center' }}>
                          <Button
                            variant="secondary"
                            onClick={handleCaptureAttendanceGps}
                            disabled={isFetchingAttGps}
                          >
                            {isFetchingAttGps ? 'Locating...' : '3. Capture GPS'}
                          </Button>
                          {attGpsCoords && (
                            <span style={{ fontSize: '0.82rem', color: '#166534' }}>
                              {attGpsCoords.latitude.toFixed(5)}, {attGpsCoords.longitude.toFixed(5)} (±{Math.round(attGpsCoords.accuracy || 0)}m)
                            </span>
                          )}
                        </div>

                        <div>
                          <Button
                            onClick={handleOtpCheckIn}
                            disabled={!otpVerified || !attGpsCoords || isSubmittingCheckIn}
                          >
                            {isSubmittingCheckIn ? 'Submitting Check-In...' : '4. Complete Check-In'}
                          </Button>
                        </div>
                      </div>
                    )}
                  </div>
                </div>

                {/* Card 3: Attendance History */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.5rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                  }}
                >
                  <h3 style={{ margin: '0 0 0.75rem 0', fontSize: '1.05rem', fontWeight: 700, color: '#063321' }}>
                    Recent Attendance History
                  </h3>
                  {attendanceHistory.length === 0 ? (
                    <p style={{ margin: 0, color: '#64748B', fontSize: '0.9rem' }}>
                      No attendance records found yet.
                    </p>
                  ) : (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                      {attendanceHistory.map((rec) => (
                        <div
                          key={rec.id}
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            padding: '0.6rem 0.85rem',
                            borderRadius: '10px',
                            backgroundColor: '#F8FAFC',
                            border: '1px solid #E2E8F0',
                            fontSize: '0.85rem',
                          }}
                        >
                          <div>
                            <strong>{rec.attendance_date}</strong> — {rec.muster_point_name || 'Muster Station'}
                          </div>
                          <span style={{ fontWeight: 700, color: rec.status === 'PRESENT' ? '#166534' : '#92400E' }}>
                            {rec.status}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* TAB 5: DRIVER PROFILE & MUNICIPAL DIRECTORY */}
            {activeTab === 'profile' && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))',
                  gap: '1.25rem',
                }}
              >
                {/* Driver Credentials Card */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.75rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '0.75rem', marginBottom: '1.25rem' }}>
                    <div>
                      <h2 style={{ margin: '0 0 0.4rem', fontSize: '1.25rem', fontWeight: 750, color: '#183B2A' }}>
                        Driver Account Credentials
                      </h2>
                      <p style={{ margin: 0, fontSize: '0.85rem', color: '#5A7565' }}>
                        Official workforce identification for BBMP Solid Waste Management.
                      </p>
                    </div>
                    <Button
                      type="button"
                      variant="primary"
                      onClick={() => setIsEditProfileOpen(true)}
                      style={{ backgroundColor: '#063321', borderColor: '#063321', color: '#FFFFFF', fontSize: '0.84rem', padding: '0.5rem 0.95rem' }}
                    >
                      Edit Profile
                    </Button>
                  </div>
                  <EditProfileModal
                    isOpen={isEditProfileOpen}
                    user={currentUser}
                    onClose={() => setIsEditProfileOpen(false)}
                    onSaved={(updated) => {
                      setCurrentUser(updated);
                      setDriverContext((prev) =>
                        prev
                          ? {
                              ...prev,
                              driver: {
                                ...prev.driver,
                                full_name: updated.full_name ?? prev.driver.full_name,
                                phone_number: updated.phone_number ?? prev.driver.phone_number,
                              },
                            }
                          : prev
                      );
                      setActionSuccess('Profile updated successfully.');
                    }}
                  />

                  <div style={{ display: 'flex', flexDirection: 'column', gap: '0.85rem' }}>
                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Driver Full Name</div>
                      <div style={{ fontSize: '1.05rem', fontWeight: 800, color: '#0F172A' }}>
                        {driver?.full_name || 'Driver (Unspecified Name)'}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Official Driver ID</div>
                      <div style={{ fontSize: '1.05rem', fontWeight: 800, color: driver?.official_id ? '#0369A1' : '#92400E' }}>
                        {driver?.official_id || 'Pending Official ID'}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Authorized Login ID</div>
                      <div style={{ fontSize: '1.05rem', fontWeight: 800, color: '#0F172A' }}>
                        {driver?.email}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>System Role Classification</div>
                      <div style={{ fontSize: '1.05rem', fontWeight: 800, color: '#1B4D3E' }}>
                        DRIVER (Municipal Solid Waste Driver)
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Account Operational Status</div>
                      <div style={{ fontSize: '1.05rem', fontWeight: 800, color: driver?.status === 'ACTIVE' ? '#15803D' : '#DC2626' }}>
                        {driver?.status}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Phone Number</div>
                      <div style={{ fontSize: '1rem', fontWeight: 700, color: '#0F172A' }}>
                        {currentUser?.phone_number || driver?.phone_number || 'Not provided'}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Operational Ward</div>
                      <div style={{ fontSize: '1rem', fontWeight: 700, color: '#0F172A' }}>
                        {ward?.display_name || driverAssignment?.ward_name || 'No ward assigned'}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Locality</div>
                      <div style={{ fontSize: '1rem', fontWeight: 700, color: '#0F172A' }}>
                        {currentUser?.locality || 'Not provided'}
                      </div>
                    </div>

                    <div style={{ padding: '0.85rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', border: '1px solid #E2E8F0' }}>
                      <div style={{ fontSize: '0.75rem', color: '#64748B', fontWeight: 600 }}>Address</div>
                      <div style={{ fontSize: '0.96rem', fontWeight: 600, color: '#0F172A' }}>
                        {currentUser?.address || 'Not provided'}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Municipal Emergency Contacts Card */}
                <div
                  style={{
                    backgroundColor: '#FFFFFF',
                    borderRadius: '16px',
                    padding: '1.75rem',
                    border: '1px solid #D5E3D7',
                    boxShadow: '0 2px 8px rgba(0,0,0,0.04)',
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                  }}
                >
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', marginBottom: '0.4rem' }}>
                      <PhoneCall size={20} color="#1B4D3E" />
                      <h2 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 750, color: '#183B2A' }}>
                        BBMP Operational Helplines
                      </h2>
                    </div>
                    <p style={{ margin: '0 0 1.25rem', fontSize: '0.85rem', color: '#5A7565' }}>
                      Immediate assistance for on-route vehicle breakdown, route issues, or supervisor dispatch.
                    </p>

                    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
                      <div style={{ padding: '0.75rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <div>
                          <div style={{ fontWeight: 750, color: '#183B2A' }}>BBMP City Control Room</div>
                          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>Toll-Free 24x7 Civic Desk</div>
                        </div>
                        <a href="tel:1533" style={{ fontWeight: 800, color: '#1B4D3E', textDecoration: 'none', fontSize: '1.1rem' }}>
                          1533
                        </a>
                      </div>

                      <div style={{ padding: '0.75rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <div>
                          <div style={{ fontWeight: 750, color: '#183B2A' }}>Yelahanka Ward Supervisor Desk</div>
                          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>Sub-Division Office, Sector 4</div>
                        </div>
                        <a href="tel:08022660000" style={{ fontWeight: 800, color: '#1B4D3E', textDecoration: 'none', fontSize: '0.95rem' }}>
                          080-22660000
                        </a>
                      </div>

                      <div style={{ padding: '0.75rem 1rem', backgroundColor: '#F8FAFC', borderRadius: '10px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <div>
                          <div style={{ fontWeight: 750, color: '#183B2A' }}>Fleet Mechanical Breakdown</div>
                          <div style={{ fontSize: '0.75rem', color: '#64748B' }}>Emergency Municipal Towing</div>
                        </div>
                        <a href="tel:+918023630401" style={{ fontWeight: 800, color: '#1B4D3E', textDecoration: 'none', fontSize: '0.95rem' }}>
                          +91 80 2363 0401
                        </a>
                      </div>
                    </div>
                  </div>

                  <div style={{ marginTop: '1.5rem', padding: '0.75rem', backgroundColor: '#E8F5E9', borderRadius: '10px', fontSize: '0.8rem', color: '#1B4D3E' }}>
                    <ShieldCheck size={16} style={{ display: 'inline', marginRight: '6px', verticalAlign: 'text-bottom' }} />
                    Driver accounts are covered under the BBMP Municipal Workers Safety &amp; Insurance Protocol.
                  </div>
                </div>
              </div>
            )}
          </div>
        </main>
      </div>
    </div>
  );
};

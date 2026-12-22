"""
Pydantic schemas for Daily Workforce Scheduling (DailyWorkSchedule and DailyScheduleWorker).
"""

import uuid
from datetime import date, datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class DailyScheduleCreateRequest(BaseModel):
    ward_id: uuid.UUID
    work_date: date
    shift_start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    shift_end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    driver_id: Optional[uuid.UUID] = None
    vehicle_id: Optional[uuid.UUID] = None
    route_id: Optional[uuid.UUID] = None
    muster_point_id: Optional[uuid.UUID] = None
    worker_ids: List[uuid.UUID] = Field(default_factory=list)
    notes: Optional[str] = Field(default=None, max_length=500)
    is_recurring: bool = False
    recurrence_end_date: Optional[date] = None
    recurrence_days_of_week: Optional[List[int]] = None


class DailyScheduleUpdateRequest(BaseModel):
    work_date: Optional[date] = None
    shift_start_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    shift_end_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    driver_id: Optional[uuid.UUID] = None
    vehicle_id: Optional[uuid.UUID] = None
    route_id: Optional[uuid.UUID] = None
    muster_point_id: Optional[uuid.UUID] = None
    worker_ids: Optional[List[uuid.UUID]] = None
    notes: Optional[str] = Field(default=None, max_length=500)
    is_recurring: Optional[bool] = None
    recurrence_end_date: Optional[date] = None
    recurrence_days_of_week: Optional[List[int]] = None


class DailyScheduleWorkerAssignRequest(BaseModel):
    worker_ids: List[uuid.UUID] = Field(..., min_length=1)


class DailyScheduleCancelRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=300)


class DailyScheduleStopRecurrenceRequest(BaseModel):
    effective_date: Optional[date] = None


class DailyScheduleDeleteResponse(BaseModel):
    deleted: bool = True
    id: uuid.UUID


class DailyScheduleWorkerSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    worker_id: uuid.UUID
    worker_name: Optional[str] = None
    worker_email: Optional[str] = None
    official_id: Optional[str] = None
    assigned_at: datetime


class DailyScheduleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    ward_id: uuid.UUID
    ward_name: Optional[str] = None
    ward_code: Optional[str] = None
    work_date: date
    shift_start_time: str
    shift_end_time: str
    is_overnight: bool
    is_recurring: bool = False
    recurrence_end_date: Optional[date] = None
    recurrence_days_of_week: Optional[List[int]] = None
    parent_schedule_id: Optional[uuid.UUID] = None
    check_in_opens_at: Optional[datetime] = None
    check_in_closes_at: Optional[datetime] = None
    check_in_window_state: str = "CLOSED"
    is_expired: bool = False
    driver_id: Optional[uuid.UUID] = None
    driver_name: Optional[str] = None
    driver_email: Optional[str] = None
    vehicle_id: Optional[uuid.UUID] = None
    vehicle_registration: Optional[str] = None
    vehicle_type: Optional[str] = None
    route_id: Optional[uuid.UUID] = None
    route_name: Optional[str] = None
    route_code: Optional[str] = None
    muster_point_id: Optional[uuid.UUID] = None
    muster_point_name: Optional[str] = None
    status: str
    notes: Optional[str] = None
    created_by: Optional[uuid.UUID] = None
    published_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    workers: List[DailyScheduleWorkerSummary] = Field(default_factory=list)
    attendance_linked_count: int = 0


class DailyScheduleListResponse(BaseModel):
    items: List[DailyScheduleResponse]
    total: int


class ResourceAvailabilityItem(BaseModel):
    id: uuid.UUID
    full_name: Optional[str] = None
    email: str
    official_id: Optional[str] = None
    role: str
    assigned_schedule_count: int = 0


class VehicleAvailabilityItem(BaseModel):
    id: uuid.UUID
    registration_number: str
    vehicle_type: str
    status: str
    assigned_schedule_count: int = 0


class RouteOptionItem(BaseModel):
    id: uuid.UUID
    name: str
    route_code: Optional[str] = None
    is_active: bool


class MusterPointOptionItem(BaseModel):
    id: uuid.UUID
    name: str
    geofence_radius_meters: int
    is_active: bool


class DailyScheduleAvailabilityResponse(BaseModel):
    ward_id: uuid.UUID
    work_date: date
    drivers: List[ResourceAvailabilityItem]
    workers: List[ResourceAvailabilityItem]
    vehicles: List[VehicleAvailabilityItem]
    routes: List[RouteOptionItem]
    muster_points: List[MusterPointOptionItem]


class DailyScheduleRecurringUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift_start_time: Optional[str] = Field(default=None, max_length=10)
    shift_end_time: Optional[str] = Field(default=None, max_length=10)
    driver_id: Optional[uuid.UUID] = None
    vehicle_id: Optional[uuid.UUID] = None
    route_id: Optional[uuid.UUID] = None
    muster_point_id: Optional[uuid.UUID] = None
    worker_ids: Optional[List[uuid.UUID]] = None
    notes: Optional[str] = Field(default=None, max_length=500)
    is_recurring: Optional[bool] = None
    recurrence_end_date: Optional[date] = None
    recurrence_days_of_week: Optional[List[int]] = None
    apply_to_future: bool = True


class DailyScheduleRecurringUpdateResponse(BaseModel):
    schedule: DailyScheduleResponse
    updated_future_count: int = 0
    skipped_future_count: int = 0
    skipped_conflicts: List[date] = Field(default_factory=list)

import datetime
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class RegisterIn(BaseModel):
    name: str
    phone: str
    password: str


class LoginIn(BaseModel):
    phone: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    name: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    phone: str
    device_id: Optional[str] = None


class NameUpdateIn(BaseModel):
    name: str


class ContactIn(BaseModel):
    name: str
    phone: str
    relationship: Optional[str] = None

    @field_validator("name", "phone")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be blank")
        return v.strip()


class ContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    phone: str
    relationship: Optional[str] = None
    invite_code: Optional[str] = None
    invite_link: Optional[str] = None
    status: str = "invited"


class LocationIn(BaseModel):
    latitude: float
    longitude: float
    accuracy_m: Optional[float] = None
    battery_pct: Optional[int] = None
    source: str = "app"


class LocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    latitude: float
    longitude: float
    accuracy_m: Optional[float] = None
    battery_pct: Optional[int] = None
    source: str
    created_at: datetime.datetime


class AlertIn(BaseModel):
    type: str = "SOS"
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: str
    status: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    contacts_notified: int
    created_at: datetime.datetime
    resolved_at: Optional[datetime.datetime] = None


class DevicePairIn(BaseModel):
    device_id: str


# ==================== DRIVERS & RAPIDO RIDES ====================

class DriverOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    phone: str
    vehicle_type: str  # bike | auto | cab
    vehicle_number: str
    rating: float
    lat: float
    lng: float
    status: str  # available | busy | offline
    distance_km: Optional[float] = None


class LocationPoint(BaseModel):
    lat: float
    lng: float
    label: Optional[str] = None


class VehicleEstimate(BaseModel):
    fare: int
    eta_minutes: int
    vehicle_type: str
    name: str
    description: str


class RideEstimateIn(BaseModel):
    pickup_lat: Optional[float] = None
    pickup_lng: Optional[float] = None
    drop_lat: Optional[float] = None
    drop_lng: Optional[float] = None
    pickup: Optional[Union[LocationPoint, Dict[str, Any]]] = None
    drop: Optional[Union[LocationPoint, Dict[str, Any]]] = None
    vehicle_type: Optional[str] = "bike"

    @model_validator(mode="before")
    @classmethod
    def normalize_points(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        pickup = values.get("pickup")
        if isinstance(pickup, dict):
            values.setdefault("pickup_lat", pickup.get("lat"))
            values.setdefault("pickup_lng", pickup.get("lng"))
        drop = values.get("drop")
        if isinstance(drop, dict):
            values.setdefault("drop_lat", drop.get("lat"))
            values.setdefault("drop_lng", drop.get("lng"))
        return values


class RideEstimateOut(BaseModel):
    distance_km: float
    est_fare: int
    fare: Optional[int] = None
    estimates: Optional[Dict[str, VehicleEstimate]] = None


class RideRequestIn(RideEstimateIn):
    pickup_label: Optional[str] = "Pickup location"
    drop_label: Optional[str] = "Drop location"
    vehicle_type: str = "bike"
    is_sos: bool = False

    @model_validator(mode="before")
    @classmethod
    def normalize_labels(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        pickup = values.get("pickup")
        if isinstance(pickup, dict) and "label" in pickup:
            values.setdefault("pickup_label", pickup.get("label"))
        drop = values.get("drop")
        if isinstance(drop, dict) and "label" in drop:
            values.setdefault("drop_label", drop.get("label"))
        return values


class RideCreateIn(RideRequestIn):
    pickup_label: str = "Pickup location"
    drop_label: str = "Drop location"


class RideStartIn(BaseModel):
    otp: Optional[str] = None


class RideOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    status_text: Optional[str] = None
    user_id: Optional[str] = None
    driver_id: Optional[str] = None
    pickup_lat: float
    pickup_lng: float
    pickup_label: Optional[str] = None
    drop_lat: float
    drop_lng: float
    drop_label: Optional[str] = None
    vehicle_type: Optional[str] = None
    distance_km: float
    fare: Optional[float] = None
    est_fare: int
    otp: Optional[str] = None
    eta_minutes: Optional[int] = None
    eta_sec: Optional[int] = None
    driver: Optional[DriverOut] = None
    driver_name: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_color: Optional[str] = None
    plate: Optional[str] = None
    driver_lat: Optional[float] = None
    driver_lng: Optional[float] = None
    is_sos: Optional[bool] = False
    requested_at: Optional[datetime.datetime] = None
    completed_at: Optional[datetime.datetime] = None
    cancelled_at: Optional[datetime.datetime] = None


# ==================== LIVE SOS SESSION TRACKING ====================


class SosLocationPoint(BaseModel):
    lat: float
    lng: float
    accuracy: Optional[float] = None
    ts: str


class SosSessionLocationIn(BaseModel):
    lat: float
    lng: float
    accuracy: Optional[float] = None
    ts: Optional[str] = None


class SosSessionCreateOut(BaseModel):
    id: str
    user_name: str
    active: bool
    started_at: datetime.datetime


class SosSessionOut(BaseModel):
    id: str
    active: bool
    user_name: str
    latest: Optional[SosLocationPoint] = None
    trail: List[SosLocationPoint] = []
    started_at: datetime.datetime
    ended_at: Optional[datetime.datetime] = None


class SosSessionEndOut(BaseModel):
    id: str
    active: bool
    ended_at: datetime.datetime


# ==================== GUARDIAN CONSENT & RESPONDER TRACKING ====================


class GuardianPairIn(BaseModel):
    code: str
    device_name: Optional[str] = "Guardian Phone"


class GuardianPairOut(BaseModel):
    device_key: str
    user_name: str
    relationship: Optional[str] = None


class GuardianLocationIn(BaseModel):
    lat: float
    lng: float
    accuracy: Optional[float] = None
    ts: Optional[str] = None
    battery: Optional[int] = None


class GuardianStatusOut(BaseModel):
    paired: bool
    paused: bool
    sos_active: bool
    session_id: Optional[str] = None
    user_name: str
    poll_seconds: int
    user_last_update_age_s: Optional[int] = None
    user_last_lat: Optional[float] = None
    user_last_lng: Optional[float] = None


class GuardianLiveIn(BaseModel):
    session_id: str
    lat: float
    lng: float
    accuracy: Optional[float] = None
    ts: Optional[str] = None


class GuardianPauseIn(BaseModel):
    paused: bool


class ResponderOut(BaseModel):
    contact_id: str
    name: str
    relationship: Optional[str] = None
    phone: str
    status: str  # responding | last_known | no_app | paused | declined
    lat: Optional[float] = None
    lng: Optional[float] = None
    ts: Optional[str] = None
    updated_at: Optional[str] = None
    age_seconds: Optional[int] = None
    distance_km: Optional[float] = None
    eta_min: Optional[int] = None
    estimated: bool = False


# ==================== PUBLIC RIDE SHARE ====================


class RideSharePoint(BaseModel):
    lat: float
    lng: float
    ts: str


class RideSharePlace(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    label: Optional[str] = None


class RideShareCreateIn(BaseModel):
    ride_id: Optional[str] = None
    status: Optional[str] = "requested"
    status_text: Optional[str] = None
    driver_name: Optional[str] = None
    vehicle_type: Optional[str] = None
    vehicle_number: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_color: Optional[str] = None
    pickup: Optional[RideSharePlace] = None
    drop: Optional[RideSharePlace] = None
    eta_minutes: Optional[int] = None
    planned_route: Optional[List[List[float]]] = None
    is_simulated: bool = False
    is_sos: bool = False


class RideShareLocationIn(BaseModel):
    lat: float
    lng: float
    ts: Optional[str] = None
    status: Optional[str] = None
    status_text: Optional[str] = None
    eta_minutes: Optional[int] = None


class RideShareEndIn(BaseModel):
    status: Optional[str] = None


class RideShareCreateOut(BaseModel):
    token: str
    share_url: str
    active: bool
    is_sos: bool
    expires_at: datetime.datetime


class RideSharePublicOut(BaseModel):
    rider_name: str
    active: bool
    status: str
    status_text: Optional[str] = None
    driver_name: Optional[str] = None
    vehicle_type: Optional[str] = None
    vehicle_number: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_color: Optional[str] = None
    pickup: Optional[RideSharePlace] = None
    drop: Optional[RideSharePlace] = None
    eta_minutes: Optional[int] = None
    planned_route: List[List[float]] = []
    trail: List[RideSharePoint] = []
    latest: Optional[RideSharePoint] = None
    is_simulated: bool = False
    is_sos: bool = False
    sos_triggered_at: Optional[datetime.datetime] = None
    ended_at: Optional[datetime.datetime] = None
    expires_at: datetime.datetime

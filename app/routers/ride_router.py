import datetime
import math
import random
import secrets
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..database import get_db
from ..seed import seed_drivers, DEMO_CENTER_LAT, DEMO_CENTER_LNG

router = APIRouter(tags=["rides"])

# Timings for simulation progression (in seconds)
T_SEARCH = 5        # 0s to 5s: "requested"
T_ARRIVE_SEC = 25   # 5s to 25s: "accepted" -> moving toward pickup
T_WAIT_AT_PICKUP = 12  # 25s to 37s: "arriving" (at pickup waiting for start)
T_TRIP_MIN = 30     # duration of trip in seconds
T_TRIP_MAX = 60

ROAD_FACTOR = 1.25

# Fare formula by vehicle type: Base fare + per-km rate
FARE_CONFIG = {
    "bike": {
        "name": "Bike",
        "base": 25.0,
        "per_km": 9.0,
        "min_fare": 30,
        "models": ["Honda Activa", "TVS Jupiter", "Yamaha Fascino", "Hero Splendor", "Suzuki Access"],
        "colors": ["Pearl White", "Matte Blue", "Metallic Grey", "Vibrant Red", "Dark Black"],
        "desc": "Fastest & economical for solo trips",
    },
    "auto": {
        "name": "Auto",
        "base": 35.0,
        "per_km": 13.0,
        "min_fare": 45,
        "models": ["Bajaj RE", "Piaggio Ape", "TVS King", "Mahindra Alfa"],
        "colors": ["Yellow & Green", "Yellow & Black"],
        "desc": "Affordable 3-wheeler for up to 3 people",
    },
    "cab": {
        "name": "Cab",
        "base": 60.0,
        "per_km": 18.0,
        "min_fare": 80,
        "models": ["Maruti Swift Dzire", "Hyundai Aura", "Maruti WagonR", "Tata Tigor", "Toyota Etios"],
        "colors": ["Glacier White", "Silky Silver", "Slate Grey", "Midnight Blue"],
        "desc": "Air-conditioned comfortable car",
    },
}


def now() -> datetime.datetime:
    return datetime.datetime.utcnow()


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius_km = 6371.0
    lat1_rad, lng1_rad, lat2_rad, lng2_rad = map(math.radians, (lat1, lng1, lat2, lng2))
    d_lat = lat2_rad - lat1_rad
    d_lng = lng2_rad - lng1_rad
    a = math.sin(d_lat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(d_lng / 2) ** 2
    return radius_km * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _calculate_fare(distance_km: float, vehicle_type: str = "bike") -> int:
    cfg = FARE_CONFIG.get(vehicle_type.lower(), FARE_CONFIG["bike"])
    raw = cfg["base"] + (cfg["per_km"] * distance_km)
    return round(max(cfg["min_fare"], raw))


def _interpolate(start_lat: float, start_lng: float, end_lat: float, end_lng: float, fraction: float) -> tuple[float, float]:
    fraction = max(0.0, min(1.0, fraction))
    return (
        start_lat + (end_lat - start_lat) * fraction,
        start_lng + (end_lng - start_lng) * fraction,
    )


def _driver_meta(driver: models.Driver) -> tuple[str, str]:
    cfg = FARE_CONFIG.get(driver.vehicle_type.lower(), FARE_CONFIG["bike"])
    h = abs(hash(driver.id))
    model = cfg["models"][h % len(cfg["models"])]
    color = cfg["colors"][(h >> 2) % len(cfg["colors"])]
    return model, color


def _status(ride: models.Ride, current_time: datetime.datetime) -> str:
    if ride.cancelled_at is not None:
        return "cancelled"
    if ride.completed_at is not None:
        return "completed"

    elapsed = max(0.0, (current_time - ride.requested_at).total_seconds())

    # Step 1: requested -> accepted after 5s
    if elapsed < T_SEARCH:
        return "requested"

    # Step 2: accepted -> moving to pickup
    if elapsed < T_ARRIVE_SEC:
        return "accepted"

    # Step 3: arriving -> driver is at pickup waiting for ride start
    if ride.started_at is None:
        # If user hasn't explicitly clicked start, allow up to T_WAIT_AT_PICKUP seconds before auto-starting
        if elapsed < T_ARRIVE_SEC + T_WAIT_AT_PICKUP:
            return "arriving"

    # Step 4: in_progress
    trip_start_time = ride.started_at or (ride.requested_at + datetime.timedelta(seconds=T_ARRIVE_SEC + T_WAIT_AT_PICKUP))
    trip_duration = max(T_TRIP_MIN, min(T_TRIP_MAX, ride.distance_km * 6.0))
    trip_elapsed = max(0.0, (current_time - trip_start_time).total_seconds())

    if trip_elapsed < trip_duration:
        return "in_progress"

    return "completed"


def _driver_position(ride: models.Ride, status: str, current_time: datetime.datetime) -> tuple[float, float]:
    start_lat = ride.driver_start_lat if ride.driver_start_lat is not None else ride.pickup_lat + 0.008
    start_lng = ride.driver_start_lng if ride.driver_start_lng is not None else ride.pickup_lng + 0.008

    if status == "requested":
        return start_lat, start_lng

    elapsed = max(0.0, (current_time - ride.requested_at).total_seconds())

    if status == "accepted":
        fraction = (elapsed - T_SEARCH) / max(1.0, (T_ARRIVE_SEC - T_SEARCH))
        return _interpolate(start_lat, start_lng, ride.pickup_lat, ride.pickup_lng, fraction)

    if status == "arriving":
        return ride.pickup_lat, ride.pickup_lng

    if status == "in_progress":
        trip_start_time = ride.started_at or (ride.requested_at + datetime.timedelta(seconds=T_ARRIVE_SEC + T_WAIT_AT_PICKUP))
        trip_duration = max(T_TRIP_MIN, min(T_TRIP_MAX, ride.distance_km * 6.0))
        trip_elapsed = max(0.0, (current_time - trip_start_time).total_seconds())
        fraction = trip_elapsed / max(1.0, trip_duration)
        return _interpolate(ride.pickup_lat, ride.pickup_lng, ride.drop_lat, ride.drop_lng, fraction)

    # status == "completed"
    return ride.drop_lat, ride.drop_lng


def _status_text(status: str) -> str:
    messages = {
        "requested": "Finding your nearest driver…",
        "accepted": "Driver is arriving",
        "arriving": "Driver has arrived at pickup point",
        "in_progress": "On the way to destination",
        "completed": "Trip completed safely",
        "cancelled": "Ride cancelled",
    }
    return messages.get(status, status.capitalize())


def _ride_view(ride: models.Ride, db: Session, current_time: datetime.datetime) -> dict:
    status_val = _status(ride, current_time)

    # If transitioned to completed, update database record & free up driver
    if status_val == "completed" and ride.completed_at is None:
        ride.completed_at = current_time
        ride.status = "completed"
        if ride.driver_id:
            driver = db.query(models.Driver).filter(models.Driver.id == ride.driver_id).first()
            if driver:
                driver.status = "available"
                driver.lat = ride.drop_lat
                driver.lng = ride.drop_lng
        from .ride_share_router import end_ride_shares_for_ride
        end_ride_shares_for_ride(db, ride.id, "completed", current_time)
        db.commit()
        db.refresh(ride)

    driver = db.query(models.Driver).filter(models.Driver.id == ride.driver_id).first() if ride.driver_id else None
    driver_lat, driver_lng = _driver_position(ride, status_val, current_time)

    elapsed = max(0.0, (current_time - ride.requested_at).total_seconds())
    eta_sec = max(0, math.ceil(T_ARRIVE_SEC - elapsed)) if status_val in {"requested", "accepted"} else 0
    eta_min = ride.eta_minutes or max(2, min(7, random.randint(2, 6)))

    driver_out = None
    vehicle_model, vehicle_color = None, None
    if driver:
        vehicle_model, vehicle_color = _driver_meta(driver)
        driver_out = schemas.DriverOut(
            id=driver.id,
            name=driver.name,
            phone=driver.phone,
            vehicle_type=driver.vehicle_type,
            vehicle_number=driver.vehicle_number,
            rating=driver.rating,
            lat=driver_lat,
            lng=driver_lng,
            status=driver.status,
            distance_km=round(_haversine_km(ride.pickup_lat, ride.pickup_lng, driver_lat, driver_lng), 2),
        )

    return {
        "id": ride.id,
        "user_id": ride.user_id,
        "rider_id": ride.user_id,
        "driver_id": ride.driver_id,
        "status": status_val,
        "status_text": _status_text(status_val),
        "pickup_lat": ride.pickup_lat,
        "pickup_lng": ride.pickup_lng,
        "pickup_label": ride.pickup_label or "Pickup location",
        "drop_lat": ride.drop_lat,
        "drop_lng": ride.drop_lng,
        "drop_label": ride.drop_label or "Drop destination",
        "vehicle_type": ride.vehicle_type,
        "distance_km": round(ride.distance_km, 2),
        "fare": ride.fare,
        "est_fare": int(round(ride.fare)),
        "otp": ride.otp,
        "eta_minutes": eta_min,
        "eta_sec": eta_sec,
        "driver": driver_out,
        "driver_name": driver.name if driver else None,
        "plate": driver.vehicle_number if driver else None,
        "vehicle_model": vehicle_model,
        "vehicle_color": vehicle_color,
        "driver_lat": driver_lat,
        "driver_lng": driver_lng,
        "is_sos": ride.is_sos,
        "requested_at": ride.requested_at,
        "completed_at": ride.completed_at,
        "cancelled_at": ride.cancelled_at,
    }


def _get_owned_ride(ride_id: str, rider: models.User, db: Session) -> models.Ride:
    ride = db.query(models.Ride).filter(models.Ride.id == ride_id, models.Ride.user_id == rider.id).first()
    if ride is None:
        raise HTTPException(status_code=404, detail="Ride not found")
    return ride


# ==================== ENDPOINTS ====================

@router.get("/drivers/nearby", response_model=List[schemas.DriverOut])
@router.get("/rides/drivers/nearby", response_model=List[schemas.DriverOut], include_in_schema=False)
def get_nearby_drivers(
    lat: float = Query(DEMO_CENTER_LAT, description="Center latitude"),
    lng: float = Query(DEMO_CENTER_LNG, description="Center longitude"),
    radius_km: float = Query(5.0, description="Search radius in km"),
    vehicle_type: Optional[str] = Query(None, description="Optional vehicle filter (bike, auto, cab)"),
    db: Session = Depends(get_db),
):
    """Returns fake drivers near a given lat/lng for the map view before booking."""
    # Ensure database is seeded with fake drivers
    seed_drivers(db)

    query = db.query(models.Driver)
    if vehicle_type:
        query = query.filter(models.Driver.vehicle_type == vehicle_type.lower())

    drivers = query.all()
    results = []
    for d in drivers:
        dist = _haversine_km(lat, lng, d.lat, d.lng)
        if dist <= radius_km:
            d_out = schemas.DriverOut(
                id=d.id,
                name=d.name,
                phone=d.phone,
                vehicle_type=d.vehicle_type,
                vehicle_number=d.vehicle_number,
                rating=d.rating,
                lat=d.lat,
                lng=d.lng,
                status=d.status,
                distance_km=round(dist, 2),
            )
            results.append((dist, d_out))

    results.sort(key=lambda x: x[0])
    return [item[1] for item in results]


@router.post("/rides/estimate", response_model=schemas.RideEstimateOut)
def estimate_ride(
    payload: schemas.RideEstimateIn,
    current_user: models.User = Depends(auth.get_current_user),
):
    """Calculates road distance and fare estimates for all vehicle types."""
    p_lat = payload.pickup_lat if payload.pickup_lat is not None else (payload.pickup.lat if payload.pickup else DEMO_CENTER_LAT)
    p_lng = payload.pickup_lng if payload.pickup_lng is not None else (payload.pickup.lng if payload.pickup else DEMO_CENTER_LNG)
    d_lat = payload.drop_lat if payload.drop_lat is not None else (payload.drop.lat if payload.drop else DEMO_CENTER_LAT + 0.02)
    d_lng = payload.drop_lng if payload.drop_lng is not None else (payload.drop.lng if payload.drop else DEMO_CENTER_LNG + 0.02)

    straight_dist = _haversine_km(p_lat, p_lng, d_lat, d_lng)
    distance_km = round(straight_dist * ROAD_FACTOR, 2)

    selected_type = (payload.vehicle_type or "bike").lower()
    selected_fare = _calculate_fare(distance_km, selected_type)

    estimates = {}
    for v_type, cfg in FARE_CONFIG.items():
        estimates[v_type] = schemas.VehicleEstimate(
            fare=_calculate_fare(distance_km, v_type),
            eta_minutes=random.randint(2, 6),
            vehicle_type=v_type,
            name=cfg["name"],
            description=cfg["desc"],
        )

    return {
        "distance_km": distance_km,
        "est_fare": selected_fare,
        "fare": selected_fare,
        "estimates": estimates,
    }


def _handle_request_ride(payload: schemas.RideRequestIn, current_user: models.User, db: Session):
    # Ensure drivers are seeded
    seed_drivers(db)

    # Check for existing active ride
    active_rides = (
        db.query(models.Ride)
        .filter(
            models.Ride.user_id == current_user.id,
            models.Ride.cancelled_at.is_(None),
            models.Ride.completed_at.is_(None),
        )
        .order_by(models.Ride.requested_at.desc())
        .all()
    )
    for active_ride in active_rides:
        if _status(active_ride, now()) != "completed":
            raise HTTPException(status_code=409, detail="You already have an active ride")
        active_ride.completed_at = now()
        active_ride.status = "completed"
    if active_rides:
        db.commit()

    p_lat = payload.pickup_lat if payload.pickup_lat is not None else (payload.pickup.lat if payload.pickup else DEMO_CENTER_LAT)
    p_lng = payload.pickup_lng if payload.pickup_lng is not None else (payload.pickup.lng if payload.pickup else DEMO_CENTER_LNG)
    d_lat = payload.drop_lat if payload.drop_lat is not None else (payload.drop.lat if payload.drop else DEMO_CENTER_LAT + 0.02)
    d_lng = payload.drop_lng if payload.drop_lng is not None else (payload.drop.lng if payload.drop else DEMO_CENTER_LNG + 0.02)

    v_type = (payload.vehicle_type or "bike").lower()
    if v_type not in FARE_CONFIG:
        v_type = "bike"

    # Find nearest available fake driver
    available_drivers = (
        db.query(models.Driver)
        .filter(models.Driver.status == "available", models.Driver.vehicle_type == v_type)
        .all()
    )
    if not available_drivers:
        # Fallback to any available vehicle type
        available_drivers = db.query(models.Driver).filter(models.Driver.status == "available").all()

    if not available_drivers:
        # If all are busy, free up one for demo reliability
        first_driver = db.query(models.Driver).first()
        if first_driver:
            first_driver.status = "available"
            db.commit()
            available_drivers = [first_driver]
        else:
            raise HTTPException(status_code=503, detail="No simulated drivers available right now")

    # Pick driver with minimum haversine distance
    chosen_driver = min(available_drivers, key=lambda d: _haversine_km(p_lat, p_lng, d.lat, d.lng))
    chosen_driver.status = "busy"

    straight_dist = _haversine_km(p_lat, p_lng, d_lat, d_lng)
    distance_km = round(straight_dist * ROAD_FACTOR, 2)
    fare = _calculate_fare(distance_km, v_type)

    otp_code = f"{secrets.randbelow(10000):04d}"
    driver_dist_to_pickup = _haversine_km(p_lat, p_lng, chosen_driver.lat, chosen_driver.lng)
    eta_min = max(2, min(7, random.randint(2, 6)))

    ride = models.Ride(
        user_id=current_user.id,
        driver_id=chosen_driver.id,
        pickup_lat=p_lat,
        pickup_lng=p_lng,
        pickup_label=payload.pickup_label or "Current location",
        drop_lat=d_lat,
        drop_lng=d_lng,
        drop_label=payload.drop_label or "Destination",
        vehicle_type=v_type,
        distance_km=distance_km,
        fare=fare,
        otp=otp_code,
        status="requested",
        eta_minutes=eta_min,
        driver_start_lat=chosen_driver.lat,
        driver_start_lng=chosen_driver.lng,
        is_sos=payload.is_sos,
        requested_at=now(),
    )
    db.add(ride)
    db.commit()
    db.refresh(ride)
    print(f"[GetMeHome] POST /rides/request ride_id={ride.id} is_sos={payload.is_sos}")

    return _ride_view(ride, db, now())


@router.post("/rides/request", response_model=schemas.RideOut, status_code=201)
def request_ride(
    payload: schemas.RideRequestIn,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Picks nearest available fake driver (haversine), marks busy, creates ride with status requested."""
    return _handle_request_ride(payload, current_user, db)


@router.post("/rides", response_model=schemas.RideOut, status_code=201)
def create_ride(
    payload: schemas.RideRequestIn,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Alias for POST /rides/request for backwards compatibility."""
    return _handle_request_ride(payload, current_user, db)


@router.get("/rides/active", response_model=schemas.RideOut)
def active_ride(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Returns the currently active ride for the logged-in user."""
    ride = (
        db.query(models.Ride)
        .filter(
            models.Ride.user_id == current_user.id,
            models.Ride.cancelled_at.is_(None),
            models.Ride.completed_at.is_(None),
        )
        .order_by(models.Ride.requested_at.desc())
        .first()
    )
    if ride is None:
        raise HTTPException(status_code=404, detail="No active ride")

    view = _ride_view(ride, db, now())
    if view["status"] == "completed":
        raise HTTPException(status_code=404, detail="No active ride")
    return view


@router.get("/rides/{ride_id}/status", response_model=schemas.RideOut)
def get_ride_status(
    ride_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Advances simulated progression on each poll and returns interpolated driver position."""
    ride = _get_owned_ride(ride_id, current_user, db)
    return _ride_view(ride, db, now())


@router.get("/rides/{ride_id}", response_model=schemas.RideOut)
def get_ride(
    ride_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Alias for GET /rides/{ride_id}/status."""
    ride = _get_owned_ride(ride_id, current_user, db)
    return _ride_view(ride, db, now())


@router.post("/rides/{ride_id}/start", response_model=schemas.RideOut)
def start_ride(
    ride_id: str,
    payload: Optional[schemas.RideStartIn] = None,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Transitions ride status from arriving to in_progress (simulating OTP verification / trip start)."""
    ride = _get_owned_ride(ride_id, current_user, db)
    status_val = _status(ride, now())
    if status_val in {"completed", "cancelled"}:
        raise HTTPException(status_code=409, detail=f"Cannot start a {status_val} ride")

    if payload and payload.otp and payload.otp != ride.otp:
        raise HTTPException(status_code=400, detail="Invalid ride OTP")

    ride.started_at = now()
    ride.status = "in_progress"
    db.commit()
    db.refresh(ride)
    return _ride_view(ride, db, now())


@router.post("/rides/{ride_id}/cancel", response_model=schemas.RideOut)
def cancel_ride(
    ride_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Cancels ride and frees up driver back to available."""
    ride = _get_owned_ride(ride_id, current_user, db)
    status_val = _status(ride, now())

    if status_val == "in_ride" or status_val == "in_progress":
        raise HTTPException(status_code=409, detail="An in-progress ride cannot be cancelled")
    if status_val == "completed":
        if ride.completed_at is None:
            ride.completed_at = now()
            db.commit()
        raise HTTPException(status_code=409, detail="A completed ride cannot be cancelled")

    if status_val != "cancelled":
        ride.cancelled_at = now()
        ride.status = "cancelled"
        # Free up the driver
        if ride.driver_id:
            driver = db.query(models.Driver).filter(models.Driver.id == ride.driver_id).first()
            if driver:
                driver.status = "available"
        from .ride_share_router import end_ride_shares_for_ride
        end_ride_shares_for_ride(db, ride.id, "cancelled", ride.cancelled_at)
        db.commit()
        db.refresh(ride)

    return _ride_view(ride, db, now())


@router.post("/rides/{ride_id}/sos", response_model=schemas.RideOut)
def trigger_ride_sos(
    ride_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Marks an active ride as SOS and switches any linked ride share to emergency view."""
    ride = _get_owned_ride(ride_id, current_user, db)
    ride.is_sos = True
    from .ride_share_router import mark_ride_shares_sos_for_ride
    mark_ride_shares_sos_for_ride(db, ride.id, now())
    db.commit()
    db.refresh(ride)
    return _ride_view(ride, db, now())

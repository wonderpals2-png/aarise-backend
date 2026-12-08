"""Public Ride-Share link endpoints and mobile-friendly /ride/share/{token} live ride page."""

import datetime
import html
import json
import secrets
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import auth, models
from ..database import get_db

router = APIRouter(tags=["ride-share"])

ENDED_GRACE_MINUTES = 30


def now() -> datetime.datetime:
    return datetime.datetime.utcnow()


class PointInput(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    label: Optional[str] = None
    address: Optional[str] = None


class RideShareCreateRequest(BaseModel):
    ride_id: Optional[str] = None
    status: str = "assigned"
    status_text: Optional[str] = None
    driver_name: Optional[str] = None
    vehicle_type: Optional[str] = None
    vehicle_number: Optional[str] = None
    vehicle_model: Optional[str] = None
    vehicle_color: Optional[str] = None
    pickup: Optional[PointInput] = None
    drop: Optional[PointInput] = None
    eta_minutes: Optional[int] = None
    planned_route: Optional[List[List[float]]] = None
    is_simulated: bool = True
    is_sos: bool = False


class RideShareLocationRequest(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    status: Optional[str] = None
    status_text: Optional[str] = None
    eta_minutes: Optional[int] = None


class RideShareEndRequest(BaseModel):
    status: str = "completed"


def end_ride_shares_for_ride(
    db: Session,
    ride_id: str,
    end_status: str = "completed",
    ended_at: Optional[datetime.datetime] = None,
) -> None:
    ts = ended_at or now()
    shares = (
        db.query(models.RideShare)
        .filter(models.RideShare.ride_id == ride_id, models.RideShare.active.is_(True))
        .all()
    )
    for share in shares:
        share.active = False
        share.status = end_status
        share.status_text = "Ride completed" if end_status == "completed" else "Ride cancelled"
        share.ended_at = ts
        share.expires_at = ts + datetime.timedelta(minutes=ENDED_GRACE_MINUTES)


def mark_ride_shares_sos_for_ride(
    db: Session,
    ride_id: str,
    triggered_at: Optional[datetime.datetime] = None,
) -> None:
    ts = triggered_at or now()
    shares = (
        db.query(models.RideShare)
        .filter(models.RideShare.ride_id == ride_id)
        .all()
    )
    for share in shares:
        share.is_sos = True
        if share.sos_triggered_at is None:
            share.sos_triggered_at = ts


def _is_expired(share: models.RideShare, current_time: datetime.datetime) -> bool:
    if share.expires_at and share.expires_at < current_time:
        return True
    if not share.active and share.ended_at:
        if share.ended_at + datetime.timedelta(minutes=ENDED_GRACE_MINUTES) < current_time:
            return True
    return False


@router.post("/ride-share", status_code=status.HTTP_201_CREATED)
def create_ride_share(
    payload: RideShareCreateRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    current_time = now()
    token = secrets.token_urlsafe(32)
    expires_at = current_time + datetime.timedelta(hours=6)

    ride = None
    driver = None
    if payload.ride_id:
        ride = (
            db.query(models.Ride)
            .filter(models.Ride.id == payload.ride_id, models.Ride.user_id == current_user.id)
            .first()
        )
        if ride and ride.driver_id:
            driver = db.query(models.Driver).filter(models.Driver.id == ride.driver_id).first()

    p_lat = payload.pickup.lat if payload.pickup and payload.pickup.lat is not None else (ride.pickup_lat if ride else None)
    p_lng = payload.pickup.lng if payload.pickup and payload.pickup.lng is not None else (ride.pickup_lng if ride else None)
    p_label = (
        (payload.pickup.label or payload.pickup.address)
        if payload.pickup and (payload.pickup.label or payload.pickup.address)
        else (ride.pickup_label if ride else None)
    )
    d_lat = payload.drop.lat if payload.drop and payload.drop.lat is not None else (ride.drop_lat if ride else None)
    d_lng = payload.drop.lng if payload.drop and payload.drop.lng is not None else (ride.drop_lng if ride else None)
    d_label = (
        (payload.drop.label or payload.drop.address)
        if payload.drop and (payload.drop.label or payload.drop.address)
        else (ride.drop_label if ride else None)
    )

    driver_name = payload.driver_name or (getattr(driver, "name", None) if driver else None)
    vehicle_type = payload.vehicle_type or (getattr(ride, "vehicle_type", None) if ride else None)
    vehicle_number = payload.vehicle_number or (getattr(driver, "vehicle_number", None) if driver else None)
    vehicle_model = payload.vehicle_model or (getattr(driver, "vehicle_model", None) if driver else None)
    vehicle_color = payload.vehicle_color or (getattr(driver, "vehicle_color", None) if driver else None)
    is_sos = bool(payload.is_sos or (ride.is_sos if ride else False))

    trail: List[dict] = []
    latest_json = None
    if p_lat is not None and p_lng is not None:
        pt = {"lat": p_lat, "lng": p_lng, "ts": current_time.isoformat() + "Z"}
        trail.append(pt)
        latest_json = json.dumps(pt)

    share = models.RideShare(
        token=token,
        ride_id=payload.ride_id,
        user_id=current_user.id,
        rider_name=current_user.name or "Aarise user",
        status=payload.status or (ride.status if ride else "assigned"),
        status_text=payload.status_text or "Driver on the way",
        driver_name=driver_name,
        vehicle_type=vehicle_type,
        vehicle_number=vehicle_number,
        vehicle_model=vehicle_model,
        vehicle_color=vehicle_color,
        pickup_lat=p_lat,
        pickup_lng=p_lng,
        pickup_label=p_label,
        drop_lat=d_lat,
        drop_lng=d_lng,
        drop_label=d_label,
        eta_minutes=payload.eta_minutes if payload.eta_minutes is not None else (ride.eta_minutes if ride else None),
        planned_route_json=json.dumps(payload.planned_route or []),
        trail_json=json.dumps(trail),
        latest_json=latest_json,
        is_simulated=bool(payload.is_simulated),
        is_sos=is_sos,
        sos_triggered_at=current_time if is_sos else None,
        active=True,
        created_at=current_time,
        expires_at=expires_at,
    )
    db.add(share)
    db.commit()
    db.refresh(share)

    return {
        "token": share.token,
        "share_url": f"/ride/share/{share.token}",
        "is_sos": share.is_sos,
        "active": share.active,
        "expires_at": share.expires_at.isoformat() + "Z",
    }


@router.post("/ride-share/{token}/location")
def push_ride_share_location(
    token: str,
    payload: RideShareLocationRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    share = db.query(models.RideShare).filter(models.RideShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Ride share not found")
    if share.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized")

    current_time = now()
    if not share.active or _is_expired(share, current_time):
        raise HTTPException(status_code=410, detail="Ride share has ended or expired")

    if payload.status is not None:
        share.status = payload.status
    if payload.status_text is not None:
        share.status_text = payload.status_text
    if payload.eta_minutes is not None:
        share.eta_minutes = payload.eta_minutes

    if payload.lat is not None and payload.lng is not None:
        try:
            trail = json.loads(share.trail_json or "[]")
            if not isinstance(trail, list):
                trail = []
        except Exception:
            trail = []
        pt = {"lat": payload.lat, "lng": payload.lng, "ts": current_time.isoformat() + "Z"}
        trail.append(pt)
        if len(trail) > 300:
            trail = trail[-300:]
        share.trail_json = json.dumps(trail)
        share.latest_json = json.dumps(pt)

    db.commit()
    return {"status": "ok", "active": share.active}


@router.post("/ride-share/{token}/sos")
def trigger_ride_share_sos(
    token: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    share = db.query(models.RideShare).filter(models.RideShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Ride share not found")
    if share.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized")

    share.is_sos = True
    if share.sos_triggered_at is None:
        share.sos_triggered_at = now()
    db.commit()
    return {"status": "ok", "is_sos": True}


@router.post("/ride-share/{token}/end")
def end_ride_share(
    token: str,
    payload: RideShareEndRequest,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    share = db.query(models.RideShare).filter(models.RideShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Ride share not found")
    if share.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized")

    current_time = now()
    share.status = payload.status or "completed"
    share.status_text = "Ride completed" if share.status == "completed" else "Ride cancelled"
    share.active = False
    if share.ended_at is None:
        share.ended_at = current_time
    share.expires_at = share.ended_at + datetime.timedelta(minutes=ENDED_GRACE_MINUTES)
    db.commit()
    return {"status": "ok", "active": False}


@router.get("/ride-share/{token}")
@router.get("/ride-share/{token}/state")
def get_ride_share_state(token: str, db: Session = Depends(get_db)):
    share = db.query(models.RideShare).filter(models.RideShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Ride share not found")

    current_time = now()
    if _is_expired(share, current_time):
        raise HTTPException(status_code=410, detail="Ride share link has expired")

    try:
        planned_route: Any = json.loads(share.planned_route_json or "[]")
    except Exception:
        planned_route = []
    try:
        trail: Any = json.loads(share.trail_json or "[]")
    except Exception:
        trail = []
    try:
        latest: Any = json.loads(share.latest_json) if share.latest_json else None
    except Exception:
        latest = None

    return {
        "token": share.token,
        "rider_name": share.rider_name,
        "status": share.status,
        "status_text": share.status_text,
        "driver_name": share.driver_name,
        "vehicle_type": share.vehicle_type,
        "vehicle_number": share.vehicle_number,
        "vehicle_model": share.vehicle_model,
        "vehicle_color": share.vehicle_color,
        "pickup": {
            "lat": share.pickup_lat,
            "lng": share.pickup_lng,
            "label": share.pickup_label,
        },
        "drop": {
            "lat": share.drop_lat,
            "lng": share.drop_lng,
            "label": share.drop_label,
        },
        "eta_minutes": share.eta_minutes,
        "planned_route": planned_route,
        "trail": trail,
        "latest": latest,
        "is_simulated": share.is_simulated,
        "is_sos": share.is_sos,
        "sos_triggered_at": share.sos_triggered_at.isoformat() + "Z" if share.sos_triggered_at else None,
        "active": bool(share.active),
        "expired": False,
    }


RIDE_SHARE_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
  <title>Aarise — Live Ride Share</title>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
  <style>
    :root { --paper:#faf6f7; --surface:#fff; --ink:#1f161a; --muted:#6f5c65; --rose:#c84b7a; --rose-deep:#982f57; --line:#eadfe4; --sos:#b91c1c; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--paper); color: var(--ink); padding: 16px; }
    .shell { max-width: 500px; margin: 0 auto; }
    .brand { font-weight: 800; color: var(--rose-deep); font-size: 18px; margin-bottom: 12px; display:flex; align-items:center; gap:8px; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--rose); display:inline-block; }
    .card { background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 16px; margin-bottom: 12px; box-shadow: 0 4px 16px rgba(31,22,26,.04); }
    .badge { display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; background: #fce7f3; color: var(--rose-deep); margin-bottom: 8px; }
    .badge.sos { background: #fee2e2; color: var(--sos); }
    .badge.ended { background: #f3f4f6; color: #4b5563; }
    h1 { font-size: 19px; margin-bottom: 6px; }
    p { font-size: 13.5px; color: var(--muted); line-height: 1.45; }
    .meta { margin-top: 10px; font-size: 13.5px; line-height: 1.6; }
    .meta strong { color: var(--ink); }
    #rideMap { width: 100%; height: 300px; border-radius: 14px; border: 1px solid var(--line); }
  </style>
</head>
<body>
<div class="shell">
  <div class="brand"><span class="dot"></span>Live Ride Share</div>
  <div class="card">
    <span id="statusBadge" class="badge">__STATUS_TEXT__</span>
    <h1>__RIDER_NAME__ is on a ride</h1>
    <p id="subInfo">__ROUTE_INFO__</p>
    <div class="meta" id="driverMeta">__DRIVER_INFO__</div>
  </div>
  <div class="card" style="padding:8px;">
    <div id="rideMap"></div>
  </div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
  (function () {
    const token = __TOKEN_JSON__;
    const badge = document.getElementById("statusBadge");
    const subInfo = document.getElementById("subInfo");
    const driverMeta = document.getElementById("driverMeta");
    let map = null, marker = null, routeLine = null, trailLine = null;

    function render(data) {
      if (data.is_sos) {
        badge.className = "badge sos";
        badge.textContent = "🚨 SOS TRIGGERED — " + (data.status_text || data.status);
      } else if (!data.active) {
        badge.className = "badge ended";
        badge.textContent = data.expired ? "Link expired" : (data.status_text || data.status || "Ride ended");
      } else {
        badge.className = "badge";
        badge.textContent = data.status_text || data.status || "In progress";
      }
      const eta = data.eta_minutes != null ? (" · ETA " + data.eta_minutes + " min") : "";
      subInfo.textContent = (data.pickup?.label || "Pickup") + " → " + (data.drop?.label || "Drop") + eta;
      driverMeta.innerHTML = data.driver_name
        ? ("<strong>Driver:</strong> " + data.driver_name + "<br><strong>Vehicle:</strong> " + (data.vehicle_color || "") + " " + (data.vehicle_model || "") + " (" + (data.vehicle_number || "—") + ")")
        : "Waiting for driver details…";

      if (typeof L === "undefined") return;
      const lat = data.latest?.lat ?? data.pickup?.lat ?? 17.3850;
      const lng = data.latest?.lng ?? data.pickup?.lng ?? 78.4867;
      if (!map) {
        map = L.map("rideMap").setView([lat, lng], 14);
        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(map);
        if (data.pickup?.lat != null) L.marker([data.pickup.lat, data.pickup.lng]).addTo(map).bindPopup("Pickup");
        if (data.drop?.lat != null) L.marker([data.drop.lat, data.drop.lng]).addTo(map).bindPopup("Drop");
      }
      if (Array.isArray(data.planned_route) && data.planned_route.length >= 2 && !routeLine) {
        routeLine = L.polyline(data.planned_route, { color: "#c84b7a", weight: 4, opacity: 0.55, dashArray: "6 6" }).addTo(map);
      }
      if (Array.isArray(data.trail) && data.trail.length >= 2) {
        const pts = data.trail.map(p => [p.lat, p.lng]);
        if (trailLine) trailLine.setLatLngs(pts);
        else trailLine = L.polyline(pts, { color: "#982f57", weight: 4 }).addTo(map);
      }
      if (marker) marker.setLatLng([lat, lng]);
      else marker = L.circleMarker([lat, lng], { radius: 8, color: "#982f57", fillColor: "#c84b7a", fillOpacity: 1 }).addTo(map);
    }

    async function poll() {
      try {
        const res = await fetch("/ride-share/" + encodeURIComponent(token) + "/state", { cache: "no-store" });
        if (!res.ok) return;
        const data = await res.json();
        render(data);
        if (data.active && !data.expired) {
          setTimeout(poll, 4000);
        }
      } catch (e) {
        setTimeout(poll, 6000);
      }
    }
    poll();
  })();
</script>
</body>
</html>
"""


@router.get("/ride/share/{token}", response_class=HTMLResponse)
@router.get("/r/{token}", response_class=HTMLResponse)
def get_public_ride_share_page(token: str, db: Session = Depends(get_db)):
    share = db.query(models.RideShare).filter(models.RideShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Shared ride link not found")

    if _is_expired(share, now()):
        raise HTTPException(status_code=410, detail="Ride share link has expired")

    rider_name = html.escape(share.rider_name or "Aarise user")
    status_text = html.escape(share.status_text or share.status or "Active")
    route_info = html.escape(f"{share.pickup_label or 'Pickup'} → {share.drop_label or 'Drop'}")
    driver_info = html.escape(
        f"Driver: {share.driver_name or 'Assigned'} · {share.vehicle_number or ''}"
    )

    page = (
        RIDE_SHARE_HTML_TEMPLATE.replace("__RIDER_NAME__", rider_name)
        .replace("__STATUS_TEXT__", status_text)
        .replace("__ROUTE_INFO__", route_info)
        .replace("__DRIVER_INFO__", driver_info)
        .replace("__TOKEN_JSON__", json.dumps(token))
    )
    return HTMLResponse(content=page)

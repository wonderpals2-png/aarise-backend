"""
Live SOS Session Tracking endpoints and public mobile tracking page.

Sessions are persisted in SQLite (aarise.db via SosSession model) so they
survive server restarts while keeping setup zero-config.
"""
import datetime
import json
import secrets
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..database import get_db

router = APIRouter(tags=["sos-tracking"])

MAX_TRAIL_POINTS = 500


def _generate_session_token(db: Session) -> str:
    """Generate a URL-safe random token (12 chars) unique in sos_sessions."""
    for _ in range(10):
        token = secrets.token_urlsafe(9)  # 12 URL-safe chars (>= 10 chars)
        exists = db.query(models.SosSession.id).filter(models.SosSession.id == token).first()
        if not exists:
            return token
    return secrets.token_urlsafe(12)


def _parse_latest(raw: Optional[str]) -> Optional[schemas.SosLocationPoint]:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return schemas.SosLocationPoint(**data)
    except Exception:
        return None


def _parse_trail(raw: Optional[str]) -> List[schemas.SosLocationPoint]:
    if not raw:
        return []
    try:
        items = json.loads(raw)
        return [schemas.SosLocationPoint(**pt) for pt in items]
    except Exception:
        return []


@router.post("/sos/session", response_model=schemas.SosSessionCreateOut, status_code=201)
def create_sos_session(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Create a new live SOS tracking session for the authenticated user."""
    session_id = _generate_session_token(db)
    session = models.SosSession(
        id=session_id,
        user_id=current_user.id,
        user_name=current_user.name or "Aarise User",
        active=True,
        latest_json=None,
        trail_json="[]",
        started_at=datetime.datetime.utcnow(),
    )
    db.add(session)
    db.commit()
    db.refresh(session)

    return schemas.SosSessionCreateOut(
        id=session.id,
        user_name=session.user_name,
        active=session.active,
        started_at=session.started_at,
    )


@router.post("/sos/session/{session_id}/location", response_model=schemas.SosSessionOut)
def push_sos_location(
    session_id: str,
    payload: schemas.SosSessionLocationIn,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Append a GPS point to the session trail (last 500 points) and update latest."""
    session = db.query(models.SosSession).filter(models.SosSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="SOS session not found")
    if session.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to update this SOS session")
    if not session.active:
        raise HTTPException(status_code=400, detail="SOS session has already ended")

    ts = payload.ts or (datetime.datetime.utcnow().isoformat() + "Z")
    point = {
        "lat": payload.lat,
        "lng": payload.lng,
        "accuracy": payload.accuracy,
        "ts": ts,
    }

    try:
        trail = json.loads(session.trail_json or "[]")
        if not isinstance(trail, list):
            trail = []
    except Exception:
        trail = []

    trail.append(point)
    if len(trail) > MAX_TRAIL_POINTS:
        trail = trail[-MAX_TRAIL_POINTS:]

    session.latest_json = json.dumps(point)
    session.trail_json = json.dumps(trail)
    db.commit()
    db.refresh(session)

    return schemas.SosSessionOut(
        id=session.id,
        active=session.active,
        user_name=session.user_name,
        latest=_parse_latest(session.latest_json),
        trail=_parse_trail(session.trail_json),
        started_at=session.started_at,
        ended_at=session.ended_at,
    )


@router.post("/sos/session/{session_id}/end", response_model=schemas.SosSessionEndOut)
def end_sos_session(
    session_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an active SOS tracking session as ended."""
    session = db.query(models.SosSession).filter(models.SosSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="SOS session not found")
    if session.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to end this SOS session")

    if session.active:
        session.active = False
        session.ended_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(session)

    return schemas.SosSessionEndOut(
        id=session.id,
        active=session.active,
        ended_at=session.ended_at or datetime.datetime.utcnow(),
    )


@router.get("/sos/session/{session_id}", response_model=schemas.SosSessionOut)
def get_sos_session(session_id: str, db: Session = Depends(get_db)):
    """Public endpoint (no login) returning current live SOS session status and trail."""
    session = db.query(models.SosSession).filter(models.SosSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="SOS session not found")

    return schemas.SosSessionOut(
        id=session.id,
        active=session.active,
        user_name=session.user_name,
        latest=_parse_latest(session.latest_json),
        trail=_parse_trail(session.trail_json),
        started_at=session.started_at,
        ended_at=session.ended_at,
    )


TRACK_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
  <title>Aarise — Live SOS Tracking</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600;9..144,700&family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" crossorigin="">
  <style>
    :root {
      --ink: #171219;
      --ink-soft: #3a3140;
      --paper: #faf6f7;
      --surface: #ffffff;
      --surface-sunken: #f3ecee;
      --line: #e8dde1;
      --rose: #a6416b;
      --rose-deep: #6e2c48;
      --rose-tint: #f4e4ea;
      --muted: #837786;
      --danger: #b91c1c;
      --danger-bg: #fef2f2;
      --danger-border: #fecaca;
      --safe: #15803d;
      --safe-bg: #f0fdf4;
      --safe-border: #bbf7d0;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
      background: var(--ink);
      color: var(--ink);
      min-height: 100vh;
      display: flex;
      justify-content: center;
    }
    .shell {
      width: 100%;
      max-width: 480px;
      min-height: 100vh;
      background: var(--paper);
      display: flex;
      flex-direction: column;
      padding-bottom: 28px;
    }
    .topbar {
      padding: 14px 20px;
      background: rgba(250, 246, 247, 0.94);
      border-bottom: 1px solid var(--line);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      position: sticky;
      top: 0;
      z-index: 20;
    }
    .brand {
      font-family: 'Fraunces', Georgia, serif;
      font-size: 20px;
      font-weight: 600;
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .brand-dot {
      width: 12px;
      height: 12px;
      border-radius: 50%;
      background: var(--rose);
    }
    .status-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      font-weight: 800;
      letter-spacing: 0.5px;
      padding: 6px 12px;
      border-radius: 999px;
      text-transform: uppercase;
    }
    .status-badge.active {
      background: var(--danger);
      color: #fff;
      box-shadow: 0 4px 14px rgba(185, 28, 28, 0.3);
    }
    .status-badge.safe {
      background: var(--safe-bg);
      color: var(--safe);
      border: 1px solid var(--safe-border);
    }
    .pulse-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #fecaca;
      animation: pulse 1.2s infinite;
    }
    @keyframes pulse {
      0%, 100% { opacity: 1; transform: scale(1); }
      50% { opacity: 0.4; transform: scale(1.3); }
    }
    .hero-card {
      margin: 14px 18px 0;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 20px;
      padding: 16px 18px;
    }
    .kicker {
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.9px;
      color: var(--rose);
      margin-bottom: 4px;
    }
    h1 {
      font-family: 'Fraunces', Georgia, serif;
      font-size: 23px;
      font-weight: 600;
      line-height: 1.2;
      margin-bottom: 6px;
    }
    .meta-row {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      font-size: 12.5px;
      color: var(--muted);
      margin-top: 6px;
    }
    .map-wrap {
      margin: 14px 18px 0;
      height: 320px;
      border-radius: 22px;
      overflow: hidden;
      border: 1px solid var(--line);
      background: var(--surface-sunken);
      position: relative;
    }
    #trackMap {
      width: 100%;
      height: 100%;
      min-height: 320px;
    }
    .stats-grid {
      margin: 14px 18px 0;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
    }
    .stat-card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 12px 14px;
    }
    .stat-card span {
      display: block;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.6px;
      color: var(--muted);
      margin-bottom: 3px;
    }
    .stat-card strong {
      font-size: 16px;
      color: var(--ink);
    }
    .actions {
      margin: 16px 18px 0;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      width: 100%;
      padding: 14px 18px;
      border-radius: 14px;
      font-size: 15px;
      font-weight: 700;
      text-decoration: none;
      border: none;
      cursor: pointer;
    }
    .btn-primary {
      background: var(--rose);
      color: #fff;
      box-shadow: 0 8px 20px rgba(166, 65, 107, 0.24);
    }
    .btn-primary.disabled {
      opacity: 0.5;
      pointer-events: none;
    }
    .error-box {
      margin: 24px 18px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 20px;
      padding: 24px 18px;
      text-align: center;
    }
    .error-box p { color: var(--muted); font-size: 14px; margin-top: 8px; }
  </style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <span class="brand-dot"></span>
      Aarise
    </div>
    <span id="statusBadge" class="status-badge active">
      <span class="pulse-dot"></span> SOS ACTIVE
    </span>
  </header>

  <main id="mainContent">
    <section class="hero-card">
      <p class="kicker">Live Emergency Share</p>
      <h1 id="userHeading">Loading location…</h1>
      <div class="meta-row">
        <span id="startedLabel">Session ID: __SESSION_ID__</span>
        <span id="trailCountLabel">0 trail points</span>
      </div>
    </section>

    <div class="map-wrap">
      <div id="trackMap"></div>
    </div>

    <div class="stats-grid">
      <div class="stat-card">
        <span>Last Updated</span>
        <strong id="lastUpdatedLabel">Waiting for GPS…</strong>
      </div>
      <div class="stat-card">
        <span>GPS Accuracy</span>
        <strong id="accuracyLabel">--</strong>
      </div>
    </div>

    <div class="actions">
      <a id="gmapsBtn" class="btn btn-primary disabled" href="#" target="_blank" rel="noopener">
        Open in Google Maps
      </a>
    </div>
  </main>

  <div id="errorBox" class="error-box" style="display:none;">
    <h1>Tracking Link Not Found</h1>
    <p>This SOS tracking session does not exist or has expired.</p>
  </div>
</div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script>
  (function () {
    const SESSION_ID = __SESSION_ID_JSON__;
    const API_URL = `/sos/session/${encodeURIComponent(SESSION_ID)}`;

    let map = null;
    let marker = null;
    let accuracyCircle = null;
    let trailLine = null;
    let pollTimer = null;
    let ageTimer = null;
    let latestTsMs = null;
    let firstFix = true;

    function initMap() {
      if (typeof L === "undefined" || map) return;
      map = L.map("trackMap", { zoomControl: true }).setView([17.3850, 78.4867], 14);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap"
      }).addTo(map);
    }

    function updateAgeText() {
      const el = document.getElementById("lastUpdatedLabel");
      if (!el) return;
      if (!latestTsMs) {
        el.textContent = "Waiting for GPS…";
        return;
      }
      const sec = Math.max(0, Math.floor((Date.now() - latestTsMs) / 1000));
      if (sec < 60) {
        el.textContent = `${sec} sec ago`;
      } else {
        const mins = Math.floor(sec / 60);
        el.textContent = `${mins} min ${sec % 60}s ago`;
      }
    }

    function renderSession(data) {
      const badge = document.getElementById("statusBadge");
      const heading = document.getElementById("userHeading");
      const trailCount = document.getElementById("trailCountLabel");
      const accEl = document.getElementById("accuracyLabel");
      const gmapsBtn = document.getElementById("gmapsBtn");

      if (data.active) {
        badge.className = "status-badge active";
        badge.innerHTML = '<span class="pulse-dot"></span> SOS ACTIVE';
        heading.textContent = `${data.user_name} needs help`;
      } else {
        badge.className = "status-badge safe";
        badge.textContent = "✓ User is safe";
        heading.textContent = `${data.user_name} is marked safe`;
      }

      const trail = Array.isArray(data.trail) ? data.trail : [];
      trailCount.textContent = `${trail.length} point${trail.length === 1 ? "" : "s"}`;

      if (data.latest && Number.isFinite(data.latest.lat) && Number.isFinite(data.latest.lng)) {
        const { lat, lng, accuracy, ts } = data.latest;
        const parsedTs = Date.parse(ts && (ts.endsWith("Z") || ts.includes("+")) ? ts : (ts + "Z"));
        latestTsMs = Number.isNaN(parsedTs) ? Date.now() : parsedTs;
        updateAgeText();

        accEl.textContent = accuracy != null ? `±${Math.round(accuracy)} m` : "GPS fix";
        gmapsBtn.href = `https://maps.google.com/?q=${lat},${lng}`;
        gmapsBtn.classList.remove("disabled");

        if (map) {
          const pos = [lat, lng];
          const pinColor = data.active ? "#b91c1c" : "#15803d";
          const icon = L.divIcon({
            className: "aarise-track-pin",
            html: `<div style="width:22px;height:22px;border-radius:50%;background:${pinColor};border:3px solid #fff;box-shadow:0 0 0 6px ${data.active ? "rgba(185,28,28,0.25)" : "rgba(21,128,61,0.22)"};"></div>`,
            iconSize: [22, 22],
            iconAnchor: [11, 11]
          });

          if (!marker) {
            marker = L.marker(pos, { icon }).addTo(map);
          } else {
            marker.setLatLng(pos);
            marker.setIcon(icon);
          }

          if (Number.isFinite(accuracy) && accuracy > 0) {
            if (!accuracyCircle) {
              accuracyCircle = L.circle(pos, {
                radius: accuracy,
                color: "#a6416b",
                fillColor: "#f4e4ea",
                fillOpacity: 0.3,
                weight: 1.5
              }).addTo(map);
            } else {
              accuracyCircle.setLatLng(pos);
              accuracyCircle.setRadius(accuracy);
            }
          }

          const polyPts = trail.map(p => [p.lat, p.lng]);
          if (polyPts.length > 0) {
            if (!trailLine) {
              trailLine = L.polyline(polyPts, { color: "#a6416b", weight: 4, opacity: 0.88 }).addTo(map);
            } else {
              trailLine.setLatLngs(polyPts);
            }
          }

          if (firstFix) {
            map.setView(pos, 16);
            firstFix = false;
          } else {
            map.panTo(pos, { animate: true });
          }
        }
      }

      if (!data.active && pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }

    async function fetchUpdate() {
      try {
        const res = await fetch(API_URL, { cache: "no-store" });
        if (res.status === 404) {
          if (pollTimer) clearInterval(pollTimer);
          document.getElementById("mainContent").style.display = "none";
          document.getElementById("errorBox").style.display = "block";
          return;
        }
        if (!res.ok) return;
        const data = await res.json();
        renderSession(data);
      } catch (e) {
        // Keep polling on transient network error
      }
    }

    initMap();
    fetchUpdate();
    pollTimer = setInterval(fetchUpdate, 3000);
    ageTimer = setInterval(updateAgeText, 1000);
  })();
</script>
</body>
</html>
"""


@router.get("/track/{session_id}", response_class=HTMLResponse)
def track_page(session_id: str, db: Session = Depends(get_db)):
    """Public self-contained mobile tracking page (no login required)."""
    session = db.query(models.SosSession).filter(models.SosSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="SOS session not found")

    html = TRACK_HTML_TEMPLATE.replace("__SESSION_ID__", session_id).replace(
        "__SESSION_ID_JSON__", json.dumps(session_id)
    )
    return HTMLResponse(content=html)

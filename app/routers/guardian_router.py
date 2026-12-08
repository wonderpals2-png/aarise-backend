"""
Guardian Device API, Public Contact Consent Page (/c/{token}), and Static APK Serving.

Privacy rules:
- Never log coordinates in server logs.
- Only store one last-known row per device (overwritten).
- Live responder points are only accepted for active SOS sessions and deleted on session end.
"""
import datetime
import html
import json
import logging
import os
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session

from .. import models, schemas
from ..database import get_db

router = APIRouter(tags=["guardian"])
_loc_logger = logging.getLogger("AARISE_LOC")

BASE_DIR = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = BASE_DIR / "static"


def _get_public_base(request: Request) -> str:
    env_base = os.getenv("AARISE_PUBLIC_BASE", "").strip().rstrip("/")
    if env_base:
        return env_base
    return str(request.base_url).rstrip("/")


def get_guardian_device(
    x_device_key: str = Header(None, alias="X-Device-Key"),
    db: Session = Depends(get_db),
) -> models.GuardianDevice:
    if not x_device_key or not x_device_key.strip():
        raise HTTPException(status_code=401, detail="Missing X-Device-Key header")

    device = (
        db.query(models.GuardianDevice)
        .filter(models.GuardianDevice.device_key == x_device_key.strip())
        .first()
    )
    if not device or not device.contact:
        raise HTTPException(status_code=401, detail="Invalid or removed Guardian device")
    return device


# ==================== GUARDIAN DEVICE ENDPOINTS ====================


@router.post("/g/pair", response_model=schemas.GuardianPairOut)
def pair_guardian_device(payload: schemas.GuardianPairIn, db: Session = Depends(get_db)):
    """Validate a single-use 6-digit invite code (7-day expiry) and pair a Guardian device."""
    code = (payload.code or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Pairing code is required")

    invite = (
        db.query(models.ContactInvite)
        .filter(models.ContactInvite.code == code)
        .first()
    )
    if not invite or not invite.contact:
        raise HTTPException(status_code=404, detail="Invalid pairing code")

    now = datetime.datetime.utcnow()
    if invite.declined:
        raise HTTPException(status_code=400, detail="Invite was declined")
    if invite.used:
        raise HTTPException(status_code=400, detail="Pairing code has already been used")
    if invite.expires_at < now:
        raise HTTPException(status_code=400, detail="Pairing code has expired")

    invite.used = True
    invite.consent = True
    invite.consented_at = now

    device_key = secrets.token_urlsafe(24)
    device = models.GuardianDevice(
        contact_id=invite.contact_id,
        device_key=device_key,
        device_name=(payload.device_name or "Guardian Phone").strip()[:80],
        paused=False,
        paired_at=now,
    )
    db.add(device)
    db.commit()

    contact = invite.contact
    owner = contact.owner
    return schemas.GuardianPairOut(
        device_key=device_key,
        user_name=owner.name if owner else "Aarise User",
        relationship=contact.relationship_label,
    )


@router.post("/g/location")
def update_guardian_last_location(
    payload: schemas.GuardianLocationIn,
    device: models.GuardianDevice = Depends(get_guardian_device),
    db: Session = Depends(get_db),
):
    """Overwrite the single last-known location row for this Guardian device."""
    now = datetime.datetime.utcnow()
    ts = payload.ts or (now.isoformat() + "Z")

    existing = (
        db.query(models.GuardianLastLocation)
        .filter(models.GuardianLastLocation.device_id == device.id)
        .first()
    )
    if existing:
        existing.lat = payload.lat
        existing.lng = payload.lng
        existing.accuracy = payload.accuracy
        existing.battery = payload.battery
        existing.ts = ts
        existing.updated_at = now
    else:
        db.add(
            models.GuardianLastLocation(
                device_id=device.id,
                lat=payload.lat,
                lng=payload.lng,
                accuracy=payload.accuracy,
                battery=payload.battery,
                ts=ts,
                updated_at=now,
            )
        )
    db.commit()
    _loc_logger.info(
        "AARISE_LOC POST /g/live session=%s device_id=%s ts=%s status=200",
        session.id, device.id, ts,
    )
    return {"ok": True}


@router.get("/g/status", response_model=schemas.GuardianStatusOut)
def guardian_status(
    device: models.GuardianDevice = Depends(get_guardian_device),
    db: Session = Depends(get_db),
):
    """Return pairing status, pause flag, and whether the paired user has an active SOS session."""
    contact = device.contact
    owner = contact.owner

    active_session = (
        db.query(models.SosSession)
        .filter(models.SosSession.user_id == contact.user_id, models.SosSession.active.is_(True))
        .order_by(models.SosSession.started_at.desc())
        .first()
    )

    sos_active = active_session is not None
    user_last_update_age_s = None
    user_last_lat = None
    user_last_lng = None

    if active_session and active_session.latest_json:
        try:
            import json as _json

            latest = _json.loads(active_session.latest_json)
            if isinstance(latest, dict):
                lat_val = latest.get("lat")
                lng_val = latest.get("lng")
                if lat_val is not None and lng_val is not None:
                    user_last_lat = float(lat_val)
                    user_last_lng = float(lng_val)
                ts_raw = latest.get("ts")
                if ts_raw:
                    parsed = datetime.datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                    if parsed.tzinfo is not None:
                        parsed = parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
                    user_last_update_age_s = max(
                        0, int((datetime.datetime.utcnow() - parsed).total_seconds())
                    )
        except Exception:
            pass

    return schemas.GuardianStatusOut(
        paired=True,
        paused=bool(device.paused),
        sos_active=sos_active,
        session_id=active_session.id if active_session else None,
        user_name=owner.name if owner else "Aarise User",
        poll_seconds=5 if sos_active else 15,
        user_last_update_age_s=user_last_update_age_s,
        user_last_lat=user_last_lat,
        user_last_lng=user_last_lng,
    )


@router.post("/g/live")
def push_guardian_live_location(
    payload: schemas.GuardianLiveIn,
    device: models.GuardianDevice = Depends(get_guardian_device),
    db: Session = Depends(get_db),
):
    """Store responder's live point ONLY while the target SOS session is active."""
    session = (
        db.query(models.SosSession)
        .filter(models.SosSession.id == payload.session_id)
        .first()
    )
    if not session:
        raise HTTPException(status_code=404, detail="SOS session not found")
    if session.user_id != device.contact.user_id:
        raise HTTPException(status_code=403, detail="Device is not paired to this user")
    if not session.active:
        raise HTTPException(status_code=400, detail="SOS session is not active")

    now = datetime.datetime.utcnow()
    ts = payload.ts or (now.isoformat() + "Z")

    db.add(
        models.GuardianLiveLocation(
            session_id=session.id,
            device_id=device.id,
            lat=payload.lat,
            lng=payload.lng,
            accuracy=payload.accuracy,
            ts=ts,
            created_at=now,
        )
    )

    # Also refresh last-known location for this device
    last = (
        db.query(models.GuardianLastLocation)
        .filter(models.GuardianLastLocation.device_id == device.id)
        .first()
    )
    if last:
        last.lat = payload.lat
        last.lng = payload.lng
        last.accuracy = payload.accuracy
        last.ts = ts
        last.updated_at = now
    else:
        db.add(
            models.GuardianLastLocation(
                device_id=device.id,
                lat=payload.lat,
                lng=payload.lng,
                accuracy=payload.accuracy,
                ts=ts,
                updated_at=now,
            )
        )

    db.commit()
    _loc_logger.info(
        "AARISE_LOC POST /g/live session=%s device_id=%s ts=%s status=200",
        session.id, device.id, ts,
    )
    return {"ok": True}


@router.post("/g/pause")
def pause_guardian_sharing(
    payload: schemas.GuardianPauseIn,
    device: models.GuardianDevice = Depends(get_guardian_device),
    db: Session = Depends(get_db),
):
    device.paused = bool(payload.paused)
    db.commit()
    return {"paused": device.paused}


@router.post("/g/unpair")
def unpair_guardian_device(
    device: models.GuardianDevice = Depends(get_guardian_device),
    db: Session = Depends(get_db),
):
    """Delete this Guardian device and all of its stored locations."""
    contact = device.contact
    if contact and contact.invite:
        contact.invite.consent = False
        contact.invite.used = True

    db.delete(device)
    db.commit()
    return {"unpaired": True}


# ==================== PUBLIC CONSENT PAGE (/c/{token}) ====================

CONSENT_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
  <title>Aarise Guardian — Emergency Contact Invite</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>
    :root {
      --ink: #171219;
      --ink-soft: #3a3140;
      --paper: #faf6f7;
      --surface: #ffffff;
      --line: #e8dde1;
      --rose: #a6416b;
      --rose-deep: #6e2c48;
      --rose-tint: #f4e4ea;
      --muted: #837786;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', system-ui, -apple-system, sans-serif;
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
      padding: 20px 20px 36px;
    }
    .brand {
      font-family: 'Fraunces', Georgia, serif;
      font-size: 21px;
      font-weight: 600;
      display: flex;
      align-items: center;
      gap: 8px;
      margin-bottom: 18px;
    }
    .brand-dot { width: 12px; height: 12px; border-radius: 50%; background: var(--rose); }
    .card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 20px;
      padding: 20px;
      margin-bottom: 14px;
    }
    .kicker {
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.9px;
      color: var(--rose);
      margin-bottom: 6px;
    }
    h1 {
      font-family: 'Fraunces', Georgia, serif;
      font-size: 24px;
      line-height: 1.2;
      margin-bottom: 10px;
    }
    p { font-size: 14px; color: var(--ink-soft); line-height: 1.5; }
    .code-box {
      background: var(--rose-tint);
      border: 1.5px solid var(--rose);
      border-radius: 14px;
      padding: 14px;
      text-align: center;
      margin: 14px 0;
    }
    .code-box span {
      display: block;
      font-size: 11px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.8px;
      color: var(--rose-deep);
    }
    .code-box strong {
      display: block;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 32px;
      letter-spacing: 6px;
      color: var(--rose-deep);
      margin-top: 4px;
    }
    ul { list-style: none; display: flex; flex-direction: column; gap: 10px; margin-top: 12px; }
    li {
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 10px 12px;
      font-size: 13px;
      color: var(--ink-soft);
      line-height: 1.45;
    }
    li strong { display: block; color: var(--ink); margin-bottom: 2px; }
    .btn {
      display: flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      padding: 14px 16px;
      border-radius: 14px;
      font-size: 14.5px;
      font-weight: 700;
      text-decoration: none;
      cursor: pointer;
      border: none;
      margin-top: 10px;
    }
    .btn-primary {
      background: linear-gradient(135deg, var(--rose), var(--rose-deep));
      color: #fff;
    }
    .btn-secondary {
      background: var(--surface);
      color: var(--rose-deep);
      border: 1.5px solid var(--rose);
    }
    .status-note {
      margin-top: 12px;
      font-size: 13px;
      font-weight: 600;
      text-align: center;
      color: var(--rose-deep);
    }
  </style>
</head>
<body>
<div class="shell">
  <div class="brand"><span class="brand-dot"></span>Aarise Guardian</div>

  <div class="card">
    <p class="kicker">Trusted Contact Invite</p>
    <h1>__USER_NAME__ added you as an emergency contact.</h1>
    <p>Aarise Guardian lets __USER_NAME__ see which trusted contact is closest and responding during an SOS emergency.</p>

    <div class="code-box">
      <span>6-Digit Pairing Code (Valid 7 days, single use)</span>
      <strong>__CODE__</strong>
    </div>

    <a class="btn btn-primary" href="__APK_URL__">Download Guardian APK</a>
    <button type="button" id="declineBtn" class="btn btn-secondary">Decline invite</button>
    <p id="statusNote" class="status-note">__STATUS_NOTE__</p>
  </div>

  <div class="card">
    <p class="kicker">Your Privacy &amp; Control</p>
    <ul>
      <li><strong>What is shared</strong>Only your location, and only as described below — never messages, contacts, or media.</li>
      <li><strong>When it is shared</strong>Every 10 minutes as a single last-known point, and live only while __USER_NAME__ has an active SOS.</li>
      <li><strong>How to pause or remove</strong>Open Aarise Guardian anytime to pause sharing with one tap or unpair completely (which deletes all stored locations).</li>
    </ul>
  </div>
</div>

<script>
  (function () {
    const token = __TOKEN_JSON__;
    const btn = document.getElementById("declineBtn");
    const note = document.getElementById("statusNote");
    if (!btn) return;
    btn.addEventListener("click", async function () {
      if (!confirm("Decline this emergency contact invite?")) return;
      btn.disabled = true;
      try {
        const res = await fetch("/c/" + encodeURIComponent(token) + "/decline", { method: "POST" });
        if (res.ok) {
          note.textContent = "Invite declined. Your location will not be shared.";
          btn.style.display = "none";
        } else {
          note.textContent = "Unable to decline right now.";
          btn.disabled = false;
        }
      } catch (e) {
        note.textContent = "Network error while declining.";
        btn.disabled = false;
      }
    });
  })();
</script>
</body>
</html>
"""


@router.get("/c/{token}", response_class=HTMLResponse)
def get_consent_page(token: str, request: Request, db: Session = Depends(get_db)):
    invite = db.query(models.ContactInvite).filter(models.ContactInvite.token == token).first()
    if not invite or not invite.contact:
        raise HTTPException(status_code=404, detail="Invite not found")

    owner = invite.contact.owner
    user_name = html.escape(owner.name if owner and owner.name else "An Aarise user")
    public_base = _get_public_base(request)
    apk_url = f"{public_base}/static/aarise-guardian.apk"

    status_note = ""
    if invite.declined:
        status_note = "This invite has been declined."
    elif invite.used and invite.consent:
        status_note = "This invite has already been paired."
    elif invite.expires_at < datetime.datetime.utcnow():
        status_note = "This pairing code has expired."

    page = (
        CONSENT_HTML_TEMPLATE.replace("__USER_NAME__", user_name)
        .replace("__CODE__", html.escape(invite.code))
        .replace("__APK_URL__", html.escape(apk_url))
        .replace("__STATUS_NOTE__", html.escape(status_note))
        .replace("__TOKEN_JSON__", json.dumps(token))
    )
    return HTMLResponse(content=page)


@router.post("/c/{token}/decline")
def decline_consent_invite(token: str, db: Session = Depends(get_db)):
    invite = db.query(models.ContactInvite).filter(models.ContactInvite.token == token).first()
    if not invite:
        raise HTTPException(status_code=404, detail="Invite not found")

    invite.declined = True
    invite.consent = False
    invite.used = True
    db.commit()
    return {"status": "declined"}


# ==================== STATIC APK SERVING ====================


@router.get("/static/{file_path:path}")
def serve_static_file(file_path: str):
    """Serve files from /static; return a polite 404 if aarise-guardian.apk is not uploaded yet."""
    safe_target = (STATIC_DIR / file_path).resolve()
    if STATIC_DIR.resolve() not in safe_target.parents:
        raise HTTPException(status_code=404, detail="File not found")
    if not safe_target.exists() or not safe_target.is_file():
        if file_path == "aarise-guardian.apk":
            raise HTTPException(
                status_code=404,
                detail="Guardian APK is not available on this server yet.",
            )
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(safe_target)

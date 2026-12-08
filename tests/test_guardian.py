import datetime
import io
import json
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from app import models
from app.database import Base, SessionLocal, engine
from app.main import app
from app.routers import sos_session_router


@pytest.fixture(autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    sos_session_router._OSRM_CACHE.clear()
    yield
    sos_session_router._OSRM_CACHE.clear()


def auth_headers(client: TestClient, phone: str = "+919876543210", name: str = "Asha") -> dict:
    res = client.post(
        "/auth/register",
        json={"name": name, "phone": phone, "password": "secret123"},
    )
    if res.status_code == 200 or res.status_code == 201:
        token = res.json()["access_token"]
    else:
        res = client.post(
            "/auth/login",
            json={"phone": phone, "password": "secret123"},
        )
        token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def create_contact(
    client: TestClient,
    headers: dict,
    name: str = "Mom",
    phone: str = "+919111111111",
    relationship: str = "Mother",
) -> dict:
    res = client.post(
        "/contacts",
        headers=headers,
        json={"name": name, "phone": phone, "relationship": relationship},
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_contact_invite_and_public_consent_decline():
    client = TestClient(app)
    headers = auth_headers(client)
    contact = create_contact(client, headers)

    assert contact["status"] == "invited"
    assert len(contact["invite_code"]) == 6
    assert contact["invite_code"].isdigit()
    assert "/c/" in contact["invite_link"]
    token = contact["invite_link"].split("/c/")[-1]
    assert len(token) >= 16

    # Public consent page renders Aarise theme and code
    page = client.get(f"/c/{token}")
    assert page.status_code == 200
    assert contact["invite_code"] in page.text
    assert "Download Guardian APK" in page.text

    # Static APK now exists and serves 200
    apk = client.get("/static/aarise-guardian.apk")
    assert apk.status_code == 200
    assert len(apk.content) > 1000

    # Decline flow
    dec = client.post(f"/c/{token}/decline")
    assert dec.status_code == 200
    assert dec.json()["status"] == "declined"

    # Contact status updated
    contacts_list = client.get("/contacts", headers=headers).json()
    assert contacts_list[0]["status"] == "declined"

    # Cannot pair with declined code
    pair_res = client.post(
        "/g/pair",
        json={"code": contact["invite_code"], "device_name": "Pixel 7"},
    )
    assert pair_res.status_code == 400


def test_pair_success_reuse_and_expiry():
    client = TestClient(app)
    headers = auth_headers(client)
    c1 = create_contact(client, headers, name="Dad", phone="+919222222222", relationship="Father")

    # Successful pair
    res = client.post(
        "/g/pair",
        json={"code": c1["invite_code"], "device_name": "Dad Phone"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["device_key"]) >= 16
    assert body["user_name"] == "Asha"
    assert body["relationship"] == "Father"

    # Single-use: cannot reuse code
    reuse = client.post(
        "/g/pair",
        json={"code": c1["invite_code"], "device_name": "Other Phone"},
    )
    assert reuse.status_code == 400

    # Expired code (8 days old)
    c2 = create_contact(client, headers, name="Sis", phone="+919333333333", relationship="Sister")
    db = SessionLocal()
    try:
        invite = db.query(models.ContactInvite).filter(models.ContactInvite.code == c2["invite_code"]).first()
        invite.created_at = datetime.datetime.utcnow() - datetime.timedelta(days=8)
        invite.expires_at = datetime.datetime.utcnow() - datetime.timedelta(days=1)
        db.commit()
    finally:
        db.close()

    expired = client.post(
        "/g/pair",
        json={"code": c2["invite_code"], "device_name": "Sis Phone"},
    )
    assert expired.status_code == 400


def test_device_auth_failures_and_status_polling():
    client = TestClient(app)
    headers = auth_headers(client)
    c1 = create_contact(client, headers)

    # Missing or invalid X-Device-Key -> 401
    assert client.get("/g/status").status_code == 401
    assert client.get("/g/status", headers={"X-Device-Key": "invalid-key"}).status_code == 401

    pair = client.post("/g/pair", json={"code": c1["invite_code"], "device_name": "Phone"}).json()
    d_headers = {"X-Device-Key": pair["device_key"]}

    # Normal status: poll_seconds == 15, sos_active == False
    st = client.get("/g/status", headers=d_headers)
    assert st.status_code == 200
    assert st.json()["paired"] is True
    assert st.json()["paused"] is False
    assert st.json()["sos_active"] is False
    assert st.json()["session_id"] is None
    assert st.json()["poll_seconds"] == 15
    assert st.json()["user_last_update_age_s"] is None
    assert st.json()["user_last_lat"] is None
    assert st.json()["user_last_lng"] is None

    # Start SOS session + push user location -> poll_seconds == 5 and last location fields returned
    sos = client.post("/sos/session", headers=headers).json()
    client.post(
        f"/sos/session/{sos['id']}/location",
        headers=headers,
        json={"lat": 12.9716, "lng": 77.5946},
    )
    st_sos = client.get("/g/status", headers=d_headers).json()
    assert st_sos["sos_active"] is True
    assert st_sos["session_id"] == sos["id"]
    assert st_sos["poll_seconds"] == 5
    assert st_sos["user_last_lat"] == pytest.approx(12.9716)
    assert st_sos["user_last_lng"] == pytest.approx(77.5946)
    assert st_sos["user_last_update_age_s"] is not None
    assert st_sos["user_last_update_age_s"] >= 0

    # Pause & unpause
    p = client.post("/g/pause", headers=d_headers, json={"paused": True})
    assert p.status_code == 200
    assert p.json()["paused"] is True
    assert client.get("/g/status", headers=d_headers).json()["paused"] is True

    # Unpair removes device -> subsequent status returns 401
    unp = client.post("/g/unpair", headers=d_headers)
    assert unp.status_code == 200
    assert client.get("/g/status", headers=d_headers).status_code == 401


def test_live_location_only_during_active_sos_and_privacy_cleanup():
    client = TestClient(app)
    headers_a = auth_headers(client, phone="+919876543210", name="Asha")
    headers_b = auth_headers(client, phone="+919876543211", name="Bella")

    c_a = create_contact(client, headers_a)
    pair_a = client.post("/g/pair", json={"code": c_a["invite_code"], "device_name": "MomPhone"}).json()
    d_headers = {"X-Device-Key": pair_a["device_key"]}

    # Last-known location overwrites single row per device
    for lat in (12.90, 12.91):
        r = client.post(
            "/g/location",
            headers=d_headers,
            json={"lat": lat, "lng": 77.59, "accuracy": 10.0, "battery": 85},
        )
        assert r.status_code == 200

    db = SessionLocal()
    try:
        assert db.query(models.GuardianLastLocation).count() == 1
        row = db.query(models.GuardianLastLocation).first()
        assert row.lat == pytest.approx(12.91)
    finally:
        db.close()

    # SOS session belonging to User B -> User A's guardian cannot post live to it
    sos_b = client.post("/sos/session", headers=headers_b).json()
    r_forbidden = client.post(
        "/g/live",
        headers=d_headers,
        json={"session_id": sos_b["id"], "lat": 12.92, "lng": 77.60},
    )
    assert r_forbidden.status_code == 403

    # Start SOS session for User A
    sos_a = client.post("/sos/session", headers=headers_a).json()
    r_live = client.post(
        "/g/live",
        headers=d_headers,
        json={"session_id": sos_a["id"], "lat": 12.92, "lng": 77.60, "accuracy": 8.0},
    )
    assert r_live.status_code == 200

    # End SOS session -> deletes live responder points, keeps last-known location
    end_res = client.post(f"/sos/session/{sos_a['id']}/end", headers=headers_a)
    assert end_res.status_code == 200

    db = SessionLocal()
    try:
        assert db.query(models.GuardianLiveLocation).count() == 0
        assert db.query(models.GuardianLastLocation).count() == 1
    finally:
        db.close()

    # Cannot post live to ended session
    r_ended = client.post(
        "/g/live",
        headers=d_headers,
        json={"session_id": sos_a["id"], "lat": 12.93, "lng": 77.61},
    )
    assert r_ended.status_code == 400

    # Deleting contact deletes device and last-known location
    del_res = client.delete(f"/contacts/{c_a['id']}", headers=headers_a)
    assert del_res.status_code == 204
    db = SessionLocal()
    try:
        assert db.query(models.GuardianDevice).count() == 0
        assert db.query(models.GuardianLastLocation).count() == 0
    finally:
        db.close()


def test_responders_ownership_sorting_and_osrm_mock_and_fallback(monkeypatch):
    client = TestClient(app)
    headers_a = auth_headers(client, phone="+919876543210", name="Asha")
    headers_b = auth_headers(client, phone="+919876543211", name="Bella")

    # Create 5 contacts covering all statuses:
    # 1. Responding (closer/faster ETA)
    # 2. Responding (farther/slower ETA)
    # 3. Last known
    # 4. Paused
    # 5. Declined
    # 6. No app (invited, not paired)
    c_resp_far = create_contact(client, headers_a, name="FarResp", phone="+919000000001")
    c_resp_near = create_contact(client, headers_a, name="NearResp", phone="+919000000002")
    c_last = create_contact(client, headers_a, name="LastKnown", phone="+919000000003")
    c_paused = create_contact(client, headers_a, name="Paused", phone="+919000000004")
    c_declined = create_contact(client, headers_a, name="Declined", phone="+919000000005")
    c_noapp = create_contact(client, headers_a, name="NoApp", phone="+919000000006")

    k_far = client.post("/g/pair", json={"code": c_resp_far["invite_code"], "device_name": "P1"}).json()["device_key"]
    k_near = client.post("/g/pair", json={"code": c_resp_near["invite_code"], "device_name": "P2"}).json()["device_key"]
    k_last = client.post("/g/pair", json={"code": c_last["invite_code"], "device_name": "P3"}).json()["device_key"]
    k_paused = client.post("/g/pair", json={"code": c_paused["invite_code"], "device_name": "P4"}).json()["device_key"]

    client.post(f"/c/{c_declined['invite_link'].split('/c/')[-1]}/decline")
    client.post("/g/pause", headers={"X-Device-Key": k_paused}, json={"paused": True})
    client.post("/g/location", headers={"X-Device-Key": k_paused}, json={"lat": 12.95, "lng": 77.60})
    client.post("/g/location", headers={"X-Device-Key": k_last}, json={"lat": 12.94, "lng": 77.60})

    # Start SOS session and push user location
    sos = client.post("/sos/session", headers=headers_a).json()
    client.post(
        f"/sos/session/{sos['id']}/location",
        headers=headers_a,
        json={"lat": 12.9716, "lng": 77.5946},
    )

    # Push live locations for two responders
    client.post("/g/live", headers={"X-Device-Key": k_far}, json={"session_id": sos["id"], "lat": 12.90, "lng": 77.59})
    client.post("/g/live", headers={"X-Device-Key": k_near}, json={"session_id": sos["id"], "lat": 12.97, "lng": 77.595})

    # Ownership check: User B cannot view User A's responders
    assert client.get(f"/sos/session/{sos['id']}/responders", headers=headers_b).status_code == 403
    assert client.get("/sos/session/nonexistent/responders", headers=headers_a).status_code == 404

    # Mock OSRM success
    class FakeResp:
        def __init__(self, payload: dict):
            self._data = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=8.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        # NearResp starts at 77.595,12.97 -> return 0.5 km, 2 min
        if "77.595,12.97;" in url:
            return FakeResp({"routes": [{"distance": 500.0, "duration": 120.0}]})
        # FarResp starts at 77.59,12.90 -> return 8.0 km, 20.0 min
        if "77.59,12.9;" in url:
            return FakeResp({"routes": [{"distance": 8000.0, "duration": 1200.0}]})
        return FakeResp({"routes": [{"distance": 3500.0, "duration": 600.0}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    res = client.get(f"/sos/session/{sos['id']}/responders", headers=headers_a)
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 6

    # First two must be responding, sorted by eta_min ascending (NearResp before FarResp)
    assert items[0]["name"] == "NearResp"
    assert items[0]["status"] == "responding"
    assert items[0]["estimated"] is False
    assert items[0]["distance_km"] == pytest.approx(0.5)
    assert items[0]["eta_min"] == 2

    assert items[1]["name"] == "FarResp"
    assert items[1]["status"] == "responding"
    assert items[1]["estimated"] is False

    by_name = {i["name"]: i for i in items}
    assert by_name["LastKnown"]["status"] == "last_known"
    assert by_name["LastKnown"]["age_seconds"] is not None
    assert by_name["Paused"]["status"] == "paused"
    assert by_name["Paused"]["lat"] is None  # never leak coordinates when paused
    assert by_name["Declined"]["status"] == "declined"
    assert by_name["Declined"]["lat"] is None
    assert by_name["NoApp"]["status"] == "no_app"
    assert by_name["NoApp"]["lat"] is None

    # Test Haversine fallback when OSRM fails
    sos_session_router._OSRM_CACHE.clear()

    def fail_urlopen(req, timeout=8.0):
        raise urllib.error.URLError("OSRM unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    res_fb = client.get(f"/sos/session/{sos['id']}/responders", headers=headers_a)
    assert res_fb.status_code == 200
    fb_items = res_fb.json()
    assert fb_items[0]["name"] == "NearResp"
    assert fb_items[0]["estimated"] is True
    assert fb_items[0]["distance_km"] > 0
    assert fb_items[0]["eta_min"] > 0


def test_responders_use_live_location_from_any_active_device_for_contact():
    client = TestClient(app)
    headers = auth_headers(client, phone="+919876543298", name="Asha")
    contact = create_contact(client, headers, name="Mom", phone="+919000000010")

    first_key = client.post(
        "/g/pair", json={"code": contact["invite_code"], "device_name": "Old phone"}
    ).json()["device_key"]

    # Model a second active device left behind by a reinstall. The responder
    # endpoint must use the device that has the current live SOS point, not an
    # arbitrary item from Contact.devices.
    db = SessionLocal()
    try:
        first_device = (
            db.query(models.GuardianDevice)
            .filter(models.GuardianDevice.device_key == first_key)
            .first()
        )
        second_device = models.GuardianDevice(
            contact_id=first_device.contact_id,
            device_key="second-active-device-key",
            device_name="Current phone",
            paused=False,
            paired_at=datetime.datetime.utcnow() + datetime.timedelta(seconds=1),
        )
        db.add(second_device)
        db.commit()
    finally:
        db.close()

    sos = client.post("/sos/session", headers=headers).json()
    assert client.post(
        f"/sos/session/{sos['id']}/location",
        headers=headers,
        json={"lat": 12.9716, "lng": 77.5946},
    ).status_code == 200
    assert client.post(
        "/g/live",
        headers={"X-Device-Key": "second-active-device-key"},
        json={"session_id": sos["id"], "lat": 12.97, "lng": 77.595},
    ).status_code == 200

    responder = client.get(f"/sos/session/{sos['id']}/responders", headers=headers).json()[0]
    assert responder["status"] == "responding"
    assert responder["lat"] == pytest.approx(12.97)
    assert responder["lng"] == pytest.approx(77.595)
    assert responder["eta_min"] is not None


def test_stale_last_known_never_ranks_ahead_of_fresh_last_known():
    client = TestClient(app)
    headers = auth_headers(client, phone="+919876543299", name="Asha")
    c_old = create_contact(client, headers, name="OldCloser", phone="+919000000011")
    c_fresh = create_contact(client, headers, name="FreshFarther", phone="+919000000012")

    k_old = client.post("/g/pair", json={"code": c_old["invite_code"]}).json()["device_key"]
    k_fresh = client.post("/g/pair", json={"code": c_fresh["invite_code"]}).json()["device_key"]

    # OldCloser is right next to user, FreshFarther is ~3km away
    assert client.post("/g/location", headers={"X-Device-Key": k_old}, json={"lat": 12.971, "lng": 77.591}).status_code == 200
    assert client.post("/g/location", headers={"X-Device-Key": k_fresh}, json={"lat": 12.945, "lng": 77.590}).status_code == 200

    # Backdate OldCloser's updated_at by 2 hours
    db = SessionLocal()
    try:
        old_dev = db.query(models.GuardianDevice).filter(models.GuardianDevice.device_key == k_old).first()
        old_dev.last_location.updated_at = datetime.datetime.utcnow() - datetime.timedelta(hours=2)
        db.commit()
    finally:
        db.close()

    sos = client.post("/sos/session", headers=headers).json()
    client.post(f"/sos/session/{sos['id']}/location", headers=headers, json={"lat": 12.97, "lng": 77.59})

    res = client.get(f"/sos/session/{sos['id']}/responders", headers=headers)
    assert res.status_code == 200
    names = [r["name"] for r in res.json()]
    assert names.index("FreshFarther") < names.index("OldCloser")


def test_lazy_invite_creation_for_legacy_contacts():
    client = TestClient(app)
    headers = auth_headers(client, phone="+919876543219", name="LegacyUser")

    # Insert a legacy contact directly in DB without any ContactInvite row
    db = SessionLocal()
    try:
        user = db.query(models.User).filter(models.User.phone == "+919876543219").first()
        legacy = models.Contact(
            user_id=user.id,
            name="OldContact",
            phone="+919444444444",
            relationship_label="Friend",
        )
        db.add(legacy)
        db.commit()
    finally:
        db.close()

    res = client.get("/contacts", headers=headers)
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 1
    assert items[0]["status"] == "invited"
    assert len(items[0]["invite_code"]) == 6
    assert items[0]["invite_code"].isdigit()
    assert "/c/" in items[0]["invite_link"]

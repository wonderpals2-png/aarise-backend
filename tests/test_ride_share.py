import datetime
import pytest
from fastapi.testclient import TestClient

from app import models
from app.database import Base, SessionLocal, engine
from app.main import app
from app.routers import ride_router, ride_share_router
from app.seed import seed_drivers


PICKUP = {"pickup_lat": 17.3850, "pickup_lng": 78.4867, "pickup_label": "Campus Main Gate"}
DROP = {"drop_lat": 17.4050, "drop_lng": 78.5067, "drop_label": "Hostel Complex"}


@pytest.fixture(autouse=True)
def database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_drivers(db, force=True)
    finally:
        db.close()
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def auth_headers(client, name="Ananya", phone="9000000001"):
    response = client.post("/auth/register", json={"name": name, "phone": phone, "password": "password"})
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_normal_ride_share_security_and_live_updates(client):
    headers = auth_headers(client, name="Meera", phone="9123456780")
    other_headers = auth_headers(client, name="Other", phone="9999999999")

    ride_res = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "cab"})
    assert ride_res.status_code == 201
    ride = ride_res.json()
    assert ride["is_sos"] is False

    share_res = client.post(
        "/ride-share",
        headers=headers,
        json={
            "ride_id": ride["id"],
            "planned_route": [[17.3850, 78.4867], [17.3950, 78.4967], [17.4050, 78.5067]],
            "is_simulated": True,
        },
    )
    assert share_res.status_code == 201
    share_info = share_res.json()
    token = share_info["token"]
    assert len(token) >= 40
    assert share_info["share_url"] == f"/ride/share/{token}"
    assert share_info["is_sos"] is False
    assert share_info["active"] is True

    # Push a location update
    loc_res = client.post(
        f"/ride-share/{token}/location",
        headers=headers,
        json={"lat": 17.3900, "lng": 78.4910, "status": "in_progress", "eta_minutes": 4},
    )
    assert loc_res.status_code == 200

    # Other user cannot mutate this share
    forbidden = client.post(
        f"/ride-share/{token}/location",
        headers=other_headers,
        json={"lat": 17.3910, "lng": 78.4920},
    )
    assert forbidden.status_code == 403

    # Public JSON endpoint exposes only this ride's safe fields (no phone numbers, no OTP, no user_id)
    pub_res = client.get(f"/ride-share/{token}")
    assert pub_res.status_code == 200
    pub = pub_res.json()
    assert pub["rider_name"] == "Meera"
    assert pub["is_sos"] is False
    assert pub["is_simulated"] is True
    assert pub["driver_name"] == ride["driver"]["name"]
    assert pub["vehicle_type"] == "cab"
    assert pub["vehicle_number"] == ride["driver"]["vehicle_number"]
    assert pub["pickup"]["label"] == "Campus Main Gate"
    assert pub["drop"]["label"] == "Hostel Complex"
    assert pub["eta_minutes"] == 4
    assert len(pub["planned_route"]) == 3
    assert len(pub["trail"]) >= 1
    assert pub["latest"]["lat"] is not None

    raw_text = pub_res.text
    assert "9123456780" not in raw_text
    assert ride["driver"]["phone"] not in raw_text
    assert ride["otp"] not in raw_text
    assert "user_id" not in pub

    # Public HTML page renders normal ride share (no SOS title)
    html_res = client.get(f"/ride/share/{token}")
    assert html_res.status_code == 200
    assert "Live Ride Share" in html_res.text
    assert "Live SOS Tracking" not in html_res.text
    assert "is on a ride" in html_res.text


def test_ride_share_switches_to_sos_when_triggered(client):
    headers = auth_headers(client, name="Kavya", phone="9111111111")
    ride = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "bike"}).json()

    token = client.post("/ride-share", headers=headers, json={"ride_id": ride["id"]}).json()["token"]
    assert client.get(f"/ride-share/{token}").json()["is_sos"] is False

    # Trigger SOS on the ride
    sos_res = client.post(f"/rides/{ride['id']}/sos", headers=headers)
    assert sos_res.status_code == 200
    assert sos_res.json()["is_sos"] is True

    pub = client.get(f"/ride-share/{token}").json()
    assert pub["is_sos"] is True
    assert pub["sos_triggered_at"] is not None
    assert pub["driver_name"] == ride["driver"]["name"]
    assert pub["vehicle_number"] == ride["driver"]["vehicle_number"]


def test_ended_and_expired_ride_share_links(monkeypatch, client):
    headers = auth_headers(client, name="Diya", phone="9222222222")
    base_time = datetime.datetime(2026, 5, 1, 10, 0, 0)
    monkeypatch.setattr(ride_router, "now", lambda: base_time)
    monkeypatch.setattr(ride_share_router, "now", lambda: base_time)

    ride = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "auto"}).json()
    token = client.post("/ride-share", headers=headers, json={"ride_id": ride["id"]}).json()["token"]

    # Cancel ride -> ends share & stops location sharing
    cancel_res = client.post(f"/rides/{ride['id']}/cancel", headers=headers)
    assert cancel_res.status_code == 200

    pub_ended = client.get(f"/ride-share/{token}")
    assert pub_ended.status_code == 200
    assert pub_ended.json()["active"] is False
    assert pub_ended.json()["status"] == "cancelled"

    # Pushing location after ride ended/cancelled must be rejected (410)
    push_after_end = client.post(
        f"/ride-share/{token}/location",
        headers=headers,
        json={"lat": 17.39, "lng": 78.49},
    )
    assert push_after_end.status_code == 410

    # Advance past grace expiry -> link expires (410 on both JSON & HTML)
    expired_time = base_time + datetime.timedelta(minutes=ride_share_router.ENDED_GRACE_MINUTES + 1)
    monkeypatch.setattr(ride_share_router, "now", lambda: expired_time)

    assert client.get(f"/ride-share/{token}").status_code == 410
    assert client.get(f"/ride/share/{token}").status_code == 410

import datetime
import math

import pytest
from fastapi.testclient import TestClient

from app import models
from app.database import Base, SessionLocal, engine
from app.main import app
from app.routers import ride_router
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


def auth_headers(client, phone="9000000001"):
    response = client.post("/auth/register", json={"name": "Aarise Rider", "phone": phone, "password": "password"})
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def haversine_km(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(math.radians, (lat1, lng1, lat2, lng2))
    d_lat = lat2 - lat1
    d_lng = lng2 - lng1
    value = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2
    return 6371 * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def test_get_nearby_drivers(client):
    response = client.get("/drivers/nearby?lat=17.3850&lng=78.4867&radius_km=4.0")
    assert response.status_code == 200
    drivers = response.json()
    assert len(drivers) >= 15
    types = {d["vehicle_type"] for d in drivers}
    assert "bike" in types
    assert "auto" in types
    assert "cab" in types
    for d in drivers:
        assert 4.2 <= d["rating"] <= 5.0
        assert d["status"] in {"available", "busy"}
        assert len(d["vehicle_number"]) > 5
        assert d["phone"].startswith("+91")


def test_request_ride_assigns_nearest_driver_and_marks_busy(client):
    headers = auth_headers(client)
    db = SessionLocal()
    available_bikes = db.query(models.Driver).filter(models.Driver.status == "available", models.Driver.vehicle_type == "bike").all()
    nearest_bike = min(available_bikes, key=lambda d: haversine_km(PICKUP["pickup_lat"], PICKUP["pickup_lng"], d.lat, d.lng))
    db.close()

    payload = {
        "pickup": {"lat": PICKUP["pickup_lat"], "lng": PICKUP["pickup_lng"], "label": PICKUP["pickup_label"]},
        "drop": {"lat": DROP["drop_lat"], "lng": DROP["drop_lng"], "label": DROP["drop_label"]},
        "vehicle_type": "bike",
    }
    response = client.post("/rides/request", headers=headers, json=payload)
    assert response.status_code == 201
    ride = response.json()
    assert ride["status"] == "requested"
    assert ride["driver_id"] == nearest_bike.id
    assert ride["driver"]["name"] == nearest_bike.name
    assert len(ride["otp"]) == 4
    assert 2 <= ride["eta_minutes"] <= 7
    assert ride["fare"] > 0

    # Verify driver is now marked busy in db
    db = SessionLocal()
    driver_in_db = db.query(models.Driver).filter(models.Driver.id == nearest_bike.id).first()
    assert driver_in_db.status == "busy"
    db.close()


def test_status_progression_and_interpolation(monkeypatch, client):
    headers = auth_headers(client)
    base_time = datetime.datetime(2026, 1, 1, 12, 0, 0)
    monkeypatch.setattr(ride_router, "now", lambda: base_time)

    res = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "bike"})
    assert res.status_code == 201
    ride = res.json()
    ride_id = ride["id"]

    # 1. At 0s -> requested
    monkeypatch.setattr(ride_router, "now", lambda: base_time + datetime.timedelta(seconds=2))
    status_res = client.get(f"/rides/{ride_id}/status", headers=headers).json()
    assert status_res["status"] == "requested"

    # 2. At 6s -> accepted (moving toward pickup)
    monkeypatch.setattr(ride_router, "now", lambda: base_time + datetime.timedelta(seconds=6))
    status_res = client.get(f"/rides/{ride_id}/status", headers=headers).json()
    assert status_res["status"] == "accepted"
    assert status_res["driver_lat"] is not None
    assert status_res["driver_lng"] is not None

    # 3. At arrival (T_ARRIVE_SEC) -> arriving (at pickup)
    monkeypatch.setattr(ride_router, "now", lambda: base_time + datetime.timedelta(seconds=ride_router.T_ARRIVE_SEC + 1))
    status_res = client.get(f"/rides/{ride_id}/status", headers=headers).json()
    assert status_res["status"] == "arriving"
    assert status_res["driver_lat"] == pytest.approx(PICKUP["pickup_lat"], abs=0.0001)
    assert status_res["driver_lng"] == pytest.approx(PICKUP["pickup_lng"], abs=0.0001)

    # 4. User starts ride -> in_progress
    start_time = base_time + datetime.timedelta(seconds=ride_router.T_ARRIVE_SEC + 3)
    monkeypatch.setattr(ride_router, "now", lambda: start_time)
    start_res = client.post(f"/rides/{ride_id}/start", headers=headers, json={"otp": ride["otp"]})
    assert start_res.status_code == 200
    assert start_res.json()["status"] == "in_progress"

    # In progress interpolation toward drop
    monkeypatch.setattr(ride_router, "now", lambda: start_time + datetime.timedelta(seconds=15))
    in_prog_res = client.get(f"/rides/{ride_id}/status", headers=headers).json()
    assert in_prog_res["status"] == "in_progress"
    assert in_prog_res["driver_lat"] != PICKUP["pickup_lat"]
    assert in_prog_res["driver_lat"] != DROP["drop_lat"]

    # 5. After trip duration -> completed
    monkeypatch.setattr(ride_router, "now", lambda: start_time + datetime.timedelta(seconds=ride_router.T_TRIP_MAX + 10))
    comp_res = client.get(f"/rides/{ride_id}/status", headers=headers).json()
    assert comp_res["status"] == "completed"
    assert comp_res["driver_lat"] == pytest.approx(DROP["drop_lat"], abs=0.0001)
    assert comp_res["driver_lng"] == pytest.approx(DROP["drop_lng"], abs=0.0001)

    # Verify driver is freed up to available
    db = SessionLocal()
    driver_in_db = db.query(models.Driver).filter(models.Driver.id == ride["driver_id"]).first()
    assert driver_in_db.status == "available"
    db.close()


def test_cancel_ride_frees_driver(client):
    headers = auth_headers(client)
    res = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "cab"})
    ride = res.json()
    driver_id = ride["driver_id"]

    db = SessionLocal()
    assert db.query(models.Driver).filter(models.Driver.id == driver_id).first().status == "busy"
    db.close()

    cancel_res = client.post(f"/rides/{ride['id']}/cancel", headers=headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    db = SessionLocal()
    assert db.query(models.Driver).filter(models.Driver.id == driver_id).first().status == "available"
    db.close()


def test_vehicle_type_fare_ordering(client):
    headers = auth_headers(client)
    res = client.post("/rides/estimate", headers=headers, json={**PICKUP, **DROP})
    assert res.status_code == 200
    estimates = res.json()["estimates"]
    bike_fare = estimates["bike"]["fare"]
    auto_fare = estimates["auto"]["fare"]
    cab_fare = estimates["cab"]["fare"]
    assert bike_fare < auto_fare < cab_fare


def test_second_active_ride_rejected(client):
    headers = auth_headers(client)
    res = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "bike"})
    assert res.status_code == 201
    res2 = client.post("/rides/request", headers=headers, json={**PICKUP, **DROP, "vehicle_type": "auto"})
    assert res2.status_code == 409


def test_existing_endpoints_remain_available(client):
    assert client.get("/health").status_code == 200
    headers = auth_headers(client)
    assert client.get("/auth/me", headers=headers).status_code == 200
    assert client.patch("/auth/me", headers=headers, json={"name": "Updated Rider"}).status_code == 200
    assert client.post("/auth/device", headers=headers, json={"device_id": "TEST-DEVICE-1"}).status_code == 200
    contact = client.post("/contacts", headers=headers, json={"name": "Friend", "phone": "9000000009"}).json()
    assert client.get("/contacts", headers=headers).status_code == 200
    assert client.delete(f"/contacts/{contact['id']}", headers=headers).status_code == 204
    alert = client.post("/alerts/sos", headers=headers, json={"latitude": 1, "longitude": 2}).json()
    assert client.get("/alerts", headers=headers).status_code == 200
    assert client.patch(f"/alerts/{alert['id']}/resolve", headers=headers).status_code == 200
    assert client.post("/alerts/device-sos?device_id=TEST-DEVICE-1", headers={"X-Device-Key": "dev-device-key-change-me"}, json={}).status_code == 201
    assert client.post("/location/refresh", headers=headers, json={"latitude": 1, "longitude": 2}).status_code == 200
    assert client.get("/location/latest", headers=headers).status_code == 200
    assert client.get("/location/history", headers=headers).status_code == 200
    assert client.post("/location/device-ping?device_id=TEST-DEVICE-1", headers={"X-Device-Key": "dev-device-key-change-me"}, json={"latitude": 1, "longitude": 2}).status_code == 200

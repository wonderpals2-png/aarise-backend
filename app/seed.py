import math
import random
from sqlalchemy.orm import Session
from . import models
from .database import SessionLocal

# Fixed demo center point (Aarise Hyderabad campus/city coordinates)
DEMO_CENTER_LAT = 17.3850
DEMO_CENTER_LNG = 78.4867

SEED_DRIVERS_DATA = [
    # Bikes (Rapido style)
    {"name": "Ramesh Kumar", "phone": "+91 98480 12001", "vehicle_type": "bike", "vehicle_number": "TS 09 UA 1024", "rating": 4.8},
    {"name": "Priya Sharma", "phone": "+91 98480 12002", "vehicle_type": "bike", "vehicle_number": "TS 07 CD 7192", "rating": 4.9},
    {"name": "Anand Rao", "phone": "+91 98480 12003", "vehicle_type": "bike", "vehicle_number": "TS 08 KL 9201", "rating": 4.7},
    {"name": "Sunita Bai", "phone": "+91 98480 12004", "vehicle_type": "bike", "vehicle_number": "TS 11 MN 4059", "rating": 4.6},
    {"name": "Syed Farooq", "phone": "+91 98480 12005", "vehicle_type": "bike", "vehicle_number": "TS 10 AB 3847", "rating": 4.9},
    {"name": "Santosh Yadav", "phone": "+91 98480 12006", "vehicle_type": "bike", "vehicle_number": "TS 09 BC 1122", "rating": 4.8},

    # Autos
    {"name": "Suresh Reddy", "phone": "+91 98480 12007", "vehicle_type": "auto", "vehicle_number": "AP 29 EF 6310", "rating": 4.7},
    {"name": "Vikram Singh", "phone": "+91 98480 12008", "vehicle_type": "auto", "vehicle_number": "TS 12 GH 8402", "rating": 4.5},
    {"name": "Kavya Patel", "phone": "+91 98480 12009", "vehicle_type": "auto", "vehicle_number": "TS 09 JK 5123", "rating": 5.0},
    {"name": "Pooja Hegde", "phone": "+91 98480 12010", "vehicle_type": "auto", "vehicle_number": "TS 08 RQ 2390", "rating": 4.8},
    {"name": "Neha Naidu", "phone": "+91 98480 12011", "vehicle_type": "auto", "vehicle_number": "TS 10 XY 6712", "rating": 4.6},
    {"name": "Bhavani Prasad", "phone": "+91 98480 12012", "vehicle_type": "auto", "vehicle_number": "TS 07 DE 3344", "rating": 4.9},

    # Cabs
    {"name": "Mohammed Imran", "phone": "+91 98480 12013", "vehicle_type": "cab", "vehicle_number": "TS 07 AB 4455", "rating": 4.9},
    {"name": "Lakshmi Narayana", "phone": "+91 98480 12014", "vehicle_type": "cab", "vehicle_number": "TS 09 ZZ 9876", "rating": 4.7},
    {"name": "Rajesh Varma", "phone": "+91 98480 12015", "vehicle_type": "cab", "vehicle_number": "TS 11 KP 3141", "rating": 4.8},
    {"name": "Arjun Reddy", "phone": "+91 98480 12016", "vehicle_type": "cab", "vehicle_number": "AP 31 TR 8812", "rating": 5.0},
    {"name": "Deepak Joshi", "phone": "+91 98480 12017", "vehicle_type": "cab", "vehicle_number": "TS 08 VX 7234", "rating": 4.4},
    {"name": "Manish Goud", "phone": "+91 98480 12018", "vehicle_type": "cab", "vehicle_number": "TS 10 QM 5566", "rating": 4.8},
]


def generate_coordinates(center_lat: float, center_lng: float, index: int, total: int) -> tuple[float, float]:
    """Generates coordinates spread in a circle around center within ~0.4km to 2.8km."""
    rng = random.Random(42 + index)
    angle = (2 * math.pi * index / total) + rng.uniform(-0.15, 0.15)
    radius_km = rng.uniform(0.4, 2.8)  # strictly within 3km

    lat_offset = (radius_km * math.cos(angle)) / 111.0
    lng_offset = (radius_km * math.sin(angle)) / (111.0 * math.cos(math.radians(center_lat)))
    return round(center_lat + lat_offset, 6), round(center_lng + lng_offset, 6)


def seed_drivers(db: Session, force: bool = False) -> list[models.Driver]:
    count = db.query(models.Driver).count()
    if count > 0 and not force:
        return db.query(models.Driver).all()

    if force and count > 0:
        db.query(models.Driver).delete()
        db.commit()

    created_drivers = []
    total = len(SEED_DRIVERS_DATA)
    for i, data in enumerate(SEED_DRIVERS_DATA):
        lat, lng = generate_coordinates(DEMO_CENTER_LAT, DEMO_CENTER_LNG, i, total)
        driver = models.Driver(
            name=data["name"],
            phone=data["phone"],
            vehicle_type=data["vehicle_type"],
            vehicle_number=data["vehicle_number"],
            rating=data["rating"],
            lat=lat,
            lng=lng,
            status="available",
        )
        db.add(driver)
        created_drivers.append(driver)

    db.commit()
    for d in created_drivers:
        db.refresh(d)
    return created_drivers


def ensure_seeded():
    db = SessionLocal()
    try:
        seed_drivers(db)
    finally:
        db.close()

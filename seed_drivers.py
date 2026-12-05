#!/usr/bin/env python3
"""
Seed script for Aarise fake driver network.
Inserts 18 fake drivers (bikes, autos, cabs) within ~3km of the Aarise Hyderabad demo center point.
All data is fake for simulation and demo purposes.
"""
import sys
import os

# Ensure aarise-backend root is in path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database import SessionLocal, Base, engine
from app.seed import seed_drivers
from app import models

def main():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        drivers = seed_drivers(db, force=True)
        print(f"Successfully seeded {len(drivers)} fake drivers:")
        for d in drivers:
            print(f" - [{d.vehicle_type.upper():5}] {d.name:18} | Plate: {d.vehicle_number:14} | Rating: {d.rating} | Phone: {d.phone} | Lat: {d.lat:.5f}, Lng: {d.lng:.5f}")
    finally:
        db.close()

if __name__ == "__main__":
    main()

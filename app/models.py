import datetime
import uuid

from sqlalchemy import Column, String, Float, Integer, ForeignKey, DateTime, Boolean, Text
from sqlalchemy.orm import relationship

from .database import Base


def gen_id():
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=gen_id)
    name = Column(String, nullable=False, default="Aarise User")
    phone = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    device_id = Column(String, unique=True, nullable=True)  # paired watch ESP32 id
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    contacts = relationship("Contact", back_populates="owner", cascade="all, delete-orphan")
    alerts = relationship("Alert", back_populates="owner", cascade="all, delete-orphan")
    locations = relationship("LocationPing", back_populates="owner", cascade="all, delete-orphan")
    rides = relationship("Ride", back_populates="user", cascade="all, delete-orphan")


class Contact(Base):
    __tablename__ = "contacts"

    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    name = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    relationship_label = Column(String, nullable=True)

    owner = relationship("User", back_populates="contacts")


class LocationPing(Base):
    __tablename__ = "location_pings"

    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    accuracy_m = Column(Float, nullable=True)
    battery_pct = Column(Integer, nullable=True)
    source = Column(String, default="watch")  # watch | app
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)

    owner = relationship("User", back_populates="locations")


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    type = Column(String, default="SOS")  # SOS | Fall detected | Check-in
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    status = Column(String, default="Active")  # Active | Resolved
    contacts_notified = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    resolved_at = Column(DateTime, nullable=True)

    owner = relationship("User", back_populates="alerts")


class Driver(Base):
    __tablename__ = "drivers"

    id = Column(String, primary_key=True, default=gen_id)
    name = Column(String, nullable=False)
    phone = Column(String, nullable=False)  # fake
    vehicle_type = Column(String, nullable=False)  # bike / auto / cab
    vehicle_number = Column(String, nullable=False)  # fake plate
    rating = Column(Float, nullable=False, default=4.8)  # 4.2 - 5.0
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    status = Column(String, default="available", nullable=False)  # available / busy / offline
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    rides = relationship("Ride", back_populates="driver")


class Ride(Base):
    __tablename__ = "rides"

    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    driver_id = Column(String, ForeignKey("drivers.id"), nullable=True, index=True)
    pickup_lat = Column(Float, nullable=False)
    pickup_lng = Column(Float, nullable=False)
    pickup_label = Column(String, nullable=True, default="Pickup location")
    drop_lat = Column(Float, nullable=False)
    drop_lng = Column(Float, nullable=False)
    drop_label = Column(String, nullable=True, default="Destination")
    vehicle_type = Column(String, default="cab", nullable=False)
    distance_km = Column(Float, default=0.0, nullable=False)
    fare = Column(Float, nullable=False)
    otp = Column(String, nullable=False)
    status = Column(String, default="requested", nullable=False, index=True)
    # status: requested | accepted | arriving | in_progress | completed | cancelled
    eta_minutes = Column(Integer, default=4, nullable=True)
    driver_start_lat = Column(Float, nullable=True)
    driver_start_lng = Column(Float, nullable=True)
    is_sos = Column(Boolean, default=False, nullable=False)

    requested_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False, index=True)
    accepted_at = Column(DateTime, nullable=True)
    arrived_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    # Legacy field compatibility
    @property
    def rider_id(self):
        return self.user_id

    @rider_id.setter
    def rider_id(self, val):
        self.user_id = val

    @property
    def est_fare(self):
        return int(round(self.fare)) if self.fare is not None else 0

    @est_fare.setter
    def est_fare(self, val):
        self.fare = float(val)

    user = relationship("User", back_populates="rides")
    driver = relationship("Driver", back_populates="rides")


class SosSession(Base):
    """Live SOS tracking session stored in SQLite (aarise.db)."""

    __tablename__ = "sos_sessions"

    id = Column(String, primary_key=True, index=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    user_name = Column(String, nullable=False)
    active = Column(Boolean, default=True, nullable=False)
    latest_json = Column(Text, nullable=True)
    trail_json = Column(Text, default="[]", nullable=False)
    started_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)

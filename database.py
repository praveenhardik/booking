"""SQLite database initialization, seeding, cross-site inventory locking, and booking persistence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from data.seed_data import CURATED_BUSES, CURATED_FLIGHTS, CURATED_TRAINS


# Statuses in which a payment can still be completed (or declined).
PAYABLE_STATUSES = ("PENDING_PAYMENT", "AWAITING_UPI_PAYMENT", "AWAITING_CARD_OTP", "PAYMENT_SUBMITTED")


class TravelDatabase:
    """Manages SQLite persistence, cross-platform inventory locks, and confirmed bookings."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_if_empty()
        self._sync_curated_buses()
        self._sync_curated_flights()
        self._sync_curated_trains()
        self._migrate_legacy_platforms()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS buses (
                    id TEXT PRIMARY KEY,
                    from_city TEXT NOT NULL,
                    to_city TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    bus_type TEXT NOT NULL,
                    departure TEXT NOT NULL,
                    arrival TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    rating REAL NOT NULL,
                    reviews INTEGER NOT NULL,
                    seats_available INTEGER NOT NULL,
                    total_seats INTEGER NOT NULL,
                    amenities_json TEXT NOT NULL,
                    boarding_json TEXT NOT NULL,
                    dropping_json TEXT NOT NULL,
                    listed_platforms_json TEXT NOT NULL,
                    platform_prices_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS flights (
                    id TEXT PRIMARY KEY,
                    from_city TEXT NOT NULL,
                    to_city TEXT NOT NULL,
                    from_code TEXT NOT NULL,
                    to_code TEXT NOT NULL,
                    airline TEXT NOT NULL,
                    airline_code TEXT NOT NULL,
                    flight_number TEXT NOT NULL,
                    aircraft TEXT NOT NULL,
                    departure TEXT NOT NULL,
                    arrival TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    stops INTEGER NOT NULL,
                    stop_info TEXT NOT NULL,
                    cabin_baggage TEXT NOT NULL,
                    checkin_baggage TEXT NOT NULL,
                    seats_left INTEGER NOT NULL,
                    fares_json TEXT NOT NULL,
                    meal TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trains (
                    train_number TEXT PRIMARY KEY,
                    train_name TEXT NOT NULL,
                    train_type TEXT NOT NULL,
                    from_city TEXT NOT NULL,
                    to_city TEXT NOT NULL,
                    from_station TEXT NOT NULL,
                    from_code TEXT NOT NULL,
                    to_station TEXT NOT NULL,
                    to_code TEXT NOT NULL,
                    departure TEXT NOT NULL,
                    arrival TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    distance_km INTEGER NOT NULL,
                    runs_on_json TEXT NOT NULL,
                    classes_json TEXT NOT NULL,
                    schedule_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bookings (
                    booking_id TEXT PRIMARY KEY,
                    pnr TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'CONFIRMED',
                    mode TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    from_location TEXT NOT NULL,
                    to_location TEXT NOT NULL,
                    travel_date TEXT NOT NULL,
                    passenger_name TEXT NOT NULL,
                    passenger_count INTEGER NOT NULL,
                    total_price INTEGER NOT NULL,
                    payment_method TEXT NOT NULL DEFAULT 'UPI',
                    payment_ref TEXT NOT NULL DEFAULT '',
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS booked_inventory (
                    mode TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    travel_date TEXT NOT NULL,
                    booked_seats_json TEXT NOT NULL DEFAULT '[]',
                    booked_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (mode, item_key, travel_date)
                );

                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    phone TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'customer',
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    approved_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS email_outbox (
                    email_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    to_email TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    delivery_mode TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS password_reset_otps (
                    phone TEXT PRIMARY KEY,
                    email TEXT NOT NULL,
                    otp_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Migrate existing bookings & users tables safely if created before new columns existed.
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(bookings)").fetchall()}
            if "status" not in cols:
                conn.execute("ALTER TABLE bookings ADD COLUMN status TEXT NOT NULL DEFAULT 'CONFIRMED'")
            if "payment_method" not in cols:
                conn.execute("ALTER TABLE bookings ADD COLUMN payment_method TEXT NOT NULL DEFAULT 'UPI'")
            if "payment_ref" not in cols:
                conn.execute("ALTER TABLE bookings ADD COLUMN payment_ref TEXT NOT NULL DEFAULT ''")
            user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "role" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'customer'")
            if "status" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'ACTIVE'")
            if "approved_by" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN approved_by TEXT NOT NULL DEFAULT ''")

    def _seed_if_empty(self) -> None:
        with self._connect() as conn:
            bus_count = conn.execute("SELECT COUNT(*) FROM buses").fetchone()[0]
            if bus_count == 0:
                conn.executemany(
                    """
                    INSERT INTO buses (
                        id, from_city, to_city, operator, bus_type, departure, arrival,
                        duration, rating, reviews, seats_available, total_seats,
                        amenities_json, boarding_json, dropping_json,
                        listed_platforms_json, platform_prices_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            b["id"],
                            b["from_city"],
                            b["to_city"],
                            b["operator"],
                            b["bus_type"],
                            b["departure"],
                            b["arrival"],
                            b["duration"],
                            b["rating"],
                            b["reviews"],
                            b["seats_available"],
                            b["total_seats"],
                            json.dumps(b["amenities"]),
                            json.dumps(b["boarding_points"]),
                            json.dumps(b["dropping_points"]),
                            json.dumps(b["listed_platforms"]),
                            json.dumps(b["platform_prices"]),
                        )
                        for b in CURATED_BUSES
                    ],
                )

            flight_count = conn.execute("SELECT COUNT(*) FROM flights").fetchone()[0]
            if flight_count == 0:
                conn.executemany(
                    """
                    INSERT INTO flights (
                        id, from_city, to_city, from_code, to_code, airline, airline_code,
                        flight_number, aircraft, departure, arrival, duration, stops,
                        stop_info, cabin_baggage, checkin_baggage, seats_left, fares_json, meal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            f["id"],
                            f["from_city"],
                            f["to_city"],
                            f["from_code"],
                            f["to_code"],
                            f["airline"],
                            f["airline_code"],
                            f["flight_number"],
                            f["aircraft"],
                            f["departure"],
                            f["arrival"],
                            f["duration"],
                            f["stops"],
                            f["stop_info"],
                            f["cabin_baggage"],
                            f["checkin_baggage"],
                            f["seats_left"],
                            json.dumps(f["fares"]),
                            f["meal"],
                        )
                        for f in CURATED_FLIGHTS
                    ],
                )

            train_count = conn.execute("SELECT COUNT(*) FROM trains").fetchone()[0]
            if train_count == 0:
                conn.executemany(
                    """
                    INSERT INTO trains (
                        train_number, train_name, train_type, from_city, to_city,
                        from_station, from_code, to_station, to_code, departure,
                        arrival, duration, distance_km, runs_on_json, classes_json, schedule_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            t["train_number"],
                            t["train_name"],
                            t["train_type"],
                            t["from_city"],
                            t["to_city"],
                            t["from_station"],
                            t["from_code"],
                            t["to_station"],
                            t["to_code"],
                            t["departure"],
                            t["arrival"],
                            t["duration"],
                            t["distance_km"],
                            json.dumps(t["runs_on"]),
                            json.dumps(t["classes"]),
                            json.dumps(t["schedule"]),
                        )
                        for t in CURATED_TRAINS
                    ],
                )

    def _sync_curated_buses(self) -> None:
        """Upsert curated buses on startup so newly added or updated buses always reflect."""
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO buses (
                    id, from_city, to_city, operator, bus_type, departure, arrival,
                    duration, rating, reviews, seats_available, total_seats,
                    amenities_json, boarding_json, dropping_json,
                    listed_platforms_json, platform_prices_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    from_city = excluded.from_city,
                    to_city = excluded.to_city,
                    operator = excluded.operator,
                    bus_type = excluded.bus_type,
                    departure = excluded.departure,
                    arrival = excluded.arrival,
                    duration = excluded.duration,
                    rating = excluded.rating,
                    reviews = excluded.reviews,
                    seats_available = excluded.seats_available,
                    total_seats = excluded.total_seats,
                    amenities_json = excluded.amenities_json,
                    boarding_json = excluded.boarding_json,
                    dropping_json = excluded.dropping_json,
                    listed_platforms_json = excluded.listed_platforms_json,
                    platform_prices_json = excluded.platform_prices_json
                """,
                [
                    (
                        b["id"],
                        b["from_city"],
                        b["to_city"],
                        b["operator"],
                        b["bus_type"],
                        b["departure"],
                        b["arrival"],
                        b["duration"],
                        b["rating"],
                        b["reviews"],
                        b["seats_available"],
                        b["total_seats"],
                        json.dumps(b["amenities"]),
                        json.dumps(b["boarding_points"]),
                        json.dumps(b["dropping_points"]),
                        json.dumps(b["listed_platforms"]),
                        json.dumps(b["platform_prices"]),
                    )
                    for b in CURATED_BUSES
                ],
            )

    def _sync_curated_flights(self) -> None:
        """Upsert curated flights on startup so newly added airlines/routes always reflect."""
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO flights (
                    id, from_city, to_city, from_code, to_code, airline, airline_code,
                    flight_number, aircraft, departure, arrival, duration, stops,
                    stop_info, cabin_baggage, checkin_baggage, seats_left, fares_json, meal
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    from_city = excluded.from_city,
                    to_city = excluded.to_city,
                    from_code = excluded.from_code,
                    to_code = excluded.to_code,
                    airline = excluded.airline,
                    airline_code = excluded.airline_code,
                    flight_number = excluded.flight_number,
                    aircraft = excluded.aircraft,
                    departure = excluded.departure,
                    arrival = excluded.arrival,
                    duration = excluded.duration,
                    stops = excluded.stops,
                    stop_info = excluded.stop_info,
                    cabin_baggage = excluded.cabin_baggage,
                    checkin_baggage = excluded.checkin_baggage,
                    seats_left = excluded.seats_left,
                    fares_json = excluded.fares_json,
                    meal = excluded.meal
                """,
                [
                    (
                        f["id"],
                        f["from_city"],
                        f["to_city"],
                        f["from_code"],
                        f["to_code"],
                        f["airline"],
                        f["airline_code"],
                        f["flight_number"],
                        f["aircraft"],
                        f["departure"],
                        f["arrival"],
                        f["duration"],
                        f["stops"],
                        f["stop_info"],
                        f["cabin_baggage"],
                        f["checkin_baggage"],
                        f["seats_left"],
                        json.dumps(f["fares"]),
                        f["meal"],
                    )
                    for f in CURATED_FLIGHTS
                ],
            )

    def _sync_curated_trains(self) -> None:
        """Upsert curated IRCTC trains on startup so new or updated trains always reflect."""
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO trains (
                    train_number, train_name, train_type, from_city, to_city,
                    from_station, from_code, to_station, to_code, departure,
                    arrival, duration, distance_km, runs_on_json, classes_json, schedule_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(train_number) DO UPDATE SET
                    train_name = excluded.train_name,
                    train_type = excluded.train_type,
                    from_city = excluded.from_city,
                    to_city = excluded.to_city,
                    from_station = excluded.from_station,
                    from_code = excluded.from_code,
                    to_station = excluded.to_station,
                    to_code = excluded.to_code,
                    departure = excluded.departure,
                    arrival = excluded.arrival,
                    duration = excluded.duration,
                    distance_km = excluded.distance_km,
                    runs_on_json = excluded.runs_on_json,
                    classes_json = excluded.classes_json,
                    schedule_json = excluded.schedule_json
                """,
                [
                    (
                        t["train_number"],
                        t["train_name"],
                        t["train_type"],
                        t["from_city"],
                        t["to_city"],
                        t["from_station"],
                        t["from_code"],
                        t["to_station"],
                        t["to_code"],
                        t["departure"],
                        t["arrival"],
                        t["duration"],
                        t["distance_km"],
                        json.dumps(t["runs_on"]),
                        json.dumps(t["classes"]),
                        json.dumps(t["schedule"]),
                    )
                    for t in CURATED_TRAINS
                ],
            )

    def _migrate_legacy_platforms(self) -> None:
        """Normalize any SQLite rows that reference INPAND Bus as a platform back to RedBus."""
        with self._connect() as conn:
            bus_rows = conn.execute("SELECT id, listed_platforms_json, platform_prices_json FROM buses").fetchall()
            for r in bus_rows:
                listed = json.loads(r["listed_platforms_json"])
                prices = json.loads(r["platform_prices_json"])
                changed = False
                if "INPAND Bus" in listed:
                    listed = ["RedBus" if p == "INPAND Bus" else p for p in listed]
                    changed = True
                if "INPAND Bus" in prices:
                    rb = dict(prices.pop("INPAND Bus"))
                    rb["platform"] = "RedBus"
                    if rb.get("coupon_code") == "INPAND10":
                        rb["coupon_code"] = "RED10"
                    if isinstance(rb.get("perk"), str):
                        rb["perk"] = rb["perk"].replace("INPAND Bus", "RedBus")
                    prices["RedBus"] = rb
                    changed = True
                if changed:
                    conn.execute(
                        "UPDATE buses SET listed_platforms_json = ?, platform_prices_json = ? WHERE id = ?",
                        (json.dumps(listed), json.dumps(prices), r["id"]),
                    )

            booking_rows = conn.execute("SELECT booking_id, provider, details_json FROM bookings").fetchall()
            for b in booking_rows:
                details = json.loads(b["details_json"])
                new_provider = "RedBus" if b["provider"] == "INPAND Bus" else b["provider"]
                changed = new_provider != b["provider"]
                synced = details.get("synced_sites")
                if isinstance(synced, list) and "INPAND Bus" in synced:
                    details["synced_sites"] = ["RedBus" if p == "INPAND Bus" else p for p in synced]
                    changed = True
                if changed:
                    conn.execute(
                        "UPDATE bookings SET provider = ?, details_json = ? WHERE booking_id = ?",
                        (new_provider, json.dumps(details), b["booking_id"]),
                    )

    def get_buses(self, from_city: str, to_city: str) -> list[dict[str, Any]]:
        """Return curated buses matching the normalized city pair."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM buses WHERE LOWER(from_city) = LOWER(?) AND LOWER(to_city) = LOWER(?)",
                (from_city, to_city),
            ).fetchall()
        return [self._row_to_bus(r) for r in rows]

    def get_bus_by_id(self, bus_id: str) -> dict[str, Any] | None:
        """Fetch a single curated bus record by ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM buses WHERE id = ?", (bus_id,)).fetchone()
        return self._row_to_bus(row) if row else None

    def get_flights(self, from_city: str, to_city: str) -> list[dict[str, Any]]:
        """Return curated flights matching the normalized city pair."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM flights WHERE LOWER(from_city) = LOWER(?) AND LOWER(to_city) = LOWER(?)",
                (from_city, to_city),
            ).fetchall()
        return [self._row_to_flight(r) for r in rows]

    def get_trains(self, from_city: str, to_city: str) -> list[dict[str, Any]]:
        """Return curated trains matching the normalized city pair."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trains WHERE LOWER(from_city) = LOWER(?) AND LOWER(to_city) = LOWER(?)",
                (from_city, to_city),
            ).fetchall()
        return [self._row_to_train(r) for r in rows]

    def get_booked_bus_seats(self, bus_id: str, travel_date: str) -> list[str]:
        """Return dynamically booked seat IDs across all platforms for a bus & date."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT booked_seats_json FROM booked_inventory WHERE mode = 'bus' AND item_key = ? AND travel_date = ?",
                (bus_id, travel_date),
            ).fetchone()
        return json.loads(row["booked_seats_json"]) if row else []

    def get_held_bus_seats(self, bus_id: str, travel_date: str) -> list[str]:
        """Return seats currently in PAYMENT_SUBMITTED (awaiting verification) for a bus & date."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT details_json FROM bookings WHERE mode = 'bus' AND travel_date = ? AND status = 'PAYMENT_SUBMITTED'",
                (travel_date,),
            ).fetchall()
        held: list[str] = []
        for r in rows:
            try:
                details = json.loads(r["details_json"])
                bus_info = details.get("bus") if isinstance(details.get("bus"), dict) else {}
                if str(bus_info.get("id") or details.get("bus_id") or "") == bus_id:
                    seats = bus_info.get("selected_seats") or details.get("selected_seats") or []
                    held.extend(str(s).strip() for s in seats if str(s).strip())
            except (ValueError, TypeError):
                continue
        return sorted(set(held))

    def get_booked_count(self, mode: str, item_key: str, travel_date: str) -> int:
        """Return dynamically booked ticket/seat count across all sites."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT booked_count FROM booked_inventory WHERE mode = ? AND item_key = ? AND travel_date = ?",
                (mode, item_key, travel_date),
            ).fetchone()
        return int(row["booked_count"]) if row else 0

    @staticmethod
    def _synced_sites_for(mode: str, provider: str) -> list[str]:
        return {
            "bus": ["RedBus", "AbhiBus", "Zingbus"],
            "flight": ["Airline Direct", "MakeMyTrip", "Goibibo", "Cleartrip", "EaseMyTrip"],
            "train": ["IRCTC", "ConfirmTkt", "Ixigo", "RailYatri"],
        }.get(mode, [provider])

    @staticmethod
    def _validate_bus_seats_available(
        conn: sqlite3.Connection, bus_id: str, travel_date: str, seats: list[str]
    ) -> list[str]:
        row = conn.execute(
            "SELECT booked_seats_json FROM booked_inventory WHERE mode = 'bus' AND item_key = ? AND travel_date = ?",
            (bus_id, travel_date),
        ).fetchone()
        existing_seats = json.loads(row["booked_seats_json"]) if row else []
        overlap = sorted(set(existing_seats) & set(seats))
        if overlap:
            raise ValueError(
                f"Seat(s) {', '.join(overlap)} already booked across RedBus / AbhiBus / Zingbus."
            )
        return existing_seats

    def _lock_inventory(
        self,
        conn: sqlite3.Connection,
        mode: str,
        travel_date: str,
        passenger_count: int,
        details: dict[str, Any],
    ) -> None:
        """Lock seats/counts across all portals once payment is confirmed."""
        if mode == "bus":
            bus_info = details.get("bus") if isinstance(details.get("bus"), dict) else {}
            bus_id = str(bus_info.get("id") or details.get("bus_id") or "")
            seats = [
                str(s).strip()
                for s in (bus_info.get("selected_seats") or details.get("selected_seats") or [])
                if str(s).strip()
            ]
            if bus_id and seats:
                existing_seats = self._validate_bus_seats_available(conn, bus_id, travel_date, seats)
                updated_seats = existing_seats + seats
                conn.execute(
                    """
                    INSERT INTO booked_inventory (mode, item_key, travel_date, booked_seats_json, booked_count)
                    VALUES ('bus', ?, ?, ?, ?)
                    ON CONFLICT(mode, item_key, travel_date) DO UPDATE SET
                        booked_seats_json = excluded.booked_seats_json,
                        booked_count = excluded.booked_count
                    """,
                    (bus_id, travel_date, json.dumps(updated_seats), len(updated_seats)),
                )
        elif mode == "flight":
            flight_id = str(details.get("id") or details.get("flight_id") or "")
            if flight_id:
                row = conn.execute(
                    "SELECT booked_count FROM booked_inventory WHERE mode = 'flight' AND item_key = ? AND travel_date = ?",
                    (flight_id, travel_date),
                ).fetchone()
                new_count = (int(row["booked_count"]) if row else 0) + passenger_count
                conn.execute(
                    """
                    INSERT INTO booked_inventory (mode, item_key, travel_date, booked_seats_json, booked_count)
                    VALUES ('flight', ?, ?, '[]', ?)
                    ON CONFLICT(mode, item_key, travel_date) DO UPDATE SET
                        booked_count = excluded.booked_count
                    """,
                    (flight_id, travel_date, new_count),
                )
        elif mode == "train":
            trn_num = str(details.get("train_number") or "")
            cls_obj = details.get("class") if isinstance(details.get("class"), dict) else {}
            cls_code = str(cls_obj.get("code") or details.get("class_code") or "")
            quota = str(details.get("quota") or "GENERAL").upper()
            if trn_num and cls_code:
                item_key = f"{trn_num}:{cls_code}:{quota}"
                row = conn.execute(
                    "SELECT booked_count FROM booked_inventory WHERE mode = 'train' AND item_key = ? AND travel_date = ?",
                    (item_key, travel_date),
                ).fetchone()
                new_count = (int(row["booked_count"]) if row else 0) + passenger_count
                conn.execute(
                    """
                    INSERT INTO booked_inventory (mode, item_key, travel_date, booked_seats_json, booked_count)
                    VALUES ('train', ?, ?, '[]', ?)
                    ON CONFLICT(mode, item_key, travel_date) DO UPDATE SET
                        booked_count = excluded.booked_count
                    """,
                    (item_key, travel_date, new_count),
                )

    def create_pending_booking(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a PENDING_PAYMENT booking and notify the payment/portal apps without generating PNR yet."""
        mode = str(payload.get("mode", "bus")).lower()
        booking_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        travel_date = str(payload.get("travel_date", ""))
        passenger_count = max(1, int(payload.get("passenger_count", 1)))
        details = dict(payload.get("details") or {})
        provider = str(payload.get("provider", ""))
        payment_method = str(payload.get("payment_method", "UPI"))

        with self._connect() as conn:
            if mode == "bus":
                bus_info = details.get("bus") if isinstance(details.get("bus"), dict) else {}
                bus_id = str(bus_info.get("id") or details.get("bus_id") or "")
                seats = [
                    str(s).strip()
                    for s in (bus_info.get("selected_seats") or details.get("selected_seats") or [])
                    if str(s).strip()
                ]
                if bus_id and seats:
                    self._validate_bus_seats_available(conn, bus_id, travel_date, seats)

            synced_sites = self._synced_sites_for(mode, provider)
            details["synced_sites"] = synced_sites
            details["notification_sent"] = True

            record = {
                "booking_id": booking_id,
                "pnr": "",
                "status": "PENDING_PAYMENT",
                "mode": mode,
                "provider": provider,
                "from_location": str(payload.get("from_location", "")),
                "to_location": str(payload.get("to_location", "")),
                "travel_date": travel_date,
                "passenger_name": str(payload.get("passenger_name", "Traveller")),
                "passenger_count": passenger_count,
                "total_price": int(payload.get("total_price", 0)),
                "payment_method": payment_method,
                "payment_ref": "",
                "details": details,
                "synced_sites": synced_sites,
                "created_at": created_at,
            }

            conn.execute(
                """
                INSERT INTO bookings (
                    booking_id, pnr, status, mode, provider, from_location, to_location,
                    travel_date, passenger_name, passenger_count, total_price,
                    payment_method, payment_ref, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["booking_id"],
                    record["pnr"],
                    record["status"],
                    record["mode"],
                    record["provider"],
                    record["from_location"],
                    record["to_location"],
                    record["travel_date"],
                    record["passenger_name"],
                    record["passenger_count"],
                    record["total_price"],
                    record["payment_method"],
                    record["payment_ref"],
                    json.dumps(record["details"]),
                    record["created_at"],
                ),
            )
        return record

    def confirm_booking_payment(self, booking_id: str, gateway_txn_id: str | None = None) -> dict[str, Any]:
        """Confirm a PAID booking (called only from verified payment notifications): lock inventory, generate PNR."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
            if not row:
                raise ValueError("Booking session not found.")
            if row["status"] == "CONFIRMED":
                return self._row_to_booking(row)
            if row["status"] not in PAYABLE_STATUSES:
                raise ValueError("This payment request was declined or cancelled. Please start a new booking.")

            mode = row["mode"]
            details = json.loads(row["details_json"])
            self._lock_inventory(conn, mode, row["travel_date"], int(row["passenger_count"]), details)

            prefix = {"bus": "BUS", "flight": "FLT", "train": "IRCTC"}.get(mode, "TRV")
            pnr = f"{prefix}-{uuid.uuid4().hex[:8].upper()}"
            payment_ref = gateway_txn_id or f"TXN-{uuid.uuid4().hex[:10].upper()}"
            details["payment_confirmed_at"] = datetime.now(timezone.utc).isoformat()

            conn.execute(
                """
                UPDATE bookings
                SET status = 'CONFIRMED', pnr = ?, payment_ref = ?, details_json = ?
                WHERE booking_id = ?
                """,
                (pnr, payment_ref, json.dumps(details), booking_id),
            )
            updated = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(updated)

    def decline_booking_payment(self, booking_id: str, reason: str = "declined") -> dict[str, Any]:
        """Mark a pending payment request as declined or cancelled. No seats are locked before payment, so none are released."""
        reason = reason if reason in {"declined", "cancelled", "failed", "inventory_unavailable_refund_required"} else "declined"
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
            if not row:
                raise ValueError("Booking session not found.")
            if row["status"] == "CONFIRMED":
                raise ValueError("Payment is already confirmed for this booking.")
            if row["status"] in PAYABLE_STATUSES:
                details = json.loads(row["details_json"])
                details["decline_reason"] = reason
                details["payment_declined_at"] = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "UPDATE bookings SET status = 'PAYMENT_DECLINED', details_json = ? WHERE booking_id = ?",
                    (json.dumps(details), booking_id),
                )
            updated = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(updated)

    def mark_payment_sent(self, booking_id: str) -> dict[str, Any]:
        """Record that the payment request was handed to the UPI app. Does NOT confirm the booking."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
            if not row:
                raise ValueError("Booking session not found.")
            if row["status"] == "PENDING_PAYMENT":
                details = json.loads(row["details_json"])
                details["sent_to_upi_app_at"] = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "UPDATE bookings SET status = 'AWAITING_UPI_PAYMENT', details_json = ? WHERE booking_id = ?",
                    (json.dumps(details), booking_id),
                )
            elif row["status"] != "AWAITING_UPI_PAYMENT":
                raise ValueError("This booking is no longer waiting for payment.")
            updated = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(updated)

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        """Fetch a single booking by ID."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(row) if row else None

    def create_booking(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create and immediately confirm a booking (used for direct confirmed API calls)."""
        pending = self.create_pending_booking(payload)
        return self.confirm_booking_payment(pending["booking_id"])

    def update_booking_details(self, booking_id: str, patch: dict[str, Any], status: str | None = None) -> dict[str, Any]:
        """Merge keys into the booking's details (and optionally set status). Used for card OTP state."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
            if not row:
                raise ValueError("Booking session not found.")
            details = json.loads(row["details_json"])
            details.update(patch)
            conn.execute(
                "UPDATE bookings SET details_json = ?, status = COALESCE(?, status) WHERE booking_id = ?",
                (json.dumps(details), status, booking_id),
            )
            updated = conn.execute("SELECT * FROM bookings WHERE booking_id = ?", (booking_id,)).fetchone()
        return self._row_to_booking(updated)

    def list_by_status(self, status: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bookings WHERE status = ? ORDER BY created_at DESC LIMIT 200", (status,)
            ).fetchall()
        return [self._row_to_booking(r) for r in rows]

    def utr_in_use(self, utr: str, exclude_booking_id: str) -> bool:
        """A UPI transaction ID can be used for one booking only."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT booking_id, details_json FROM bookings WHERE status IN ('PAYMENT_SUBMITTED', 'CONFIRMED')"
            ).fetchall()
        return any(
            r["booking_id"] != exclude_booking_id and json.loads(r["details_json"]).get("utr") == utr
            for r in rows
        )

    def list_awaiting_for_upi(self, upi: str) -> list[dict[str, Any]]:
        """Payment requests sent to this UPI ID that are still waiting for payment in the UPI app."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bookings WHERE status = 'AWAITING_UPI_PAYMENT' ORDER BY created_at DESC LIMIT 200"
            ).fetchall()
        wanted = upi.strip().lower()
        return [
            b for b in (self._row_to_booking(r) for r in rows)
            if str(b["details"].get("entered_upi", "")).lower() == wanted
        ]

    def list_bookings(self) -> list[dict[str, Any]]:
        """List recent bookings newest first."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM bookings ORDER BY created_at DESC LIMIT 50").fetchall()
        return [self._row_to_booking(r) for r in rows]

    @staticmethod
    def _row_to_booking(r: sqlite3.Row) -> dict[str, Any]:
        details = json.loads(r["details_json"])
        return {
            "booking_id": r["booking_id"],
            "pnr": r["pnr"],
            "status": r["status"],
            "mode": r["mode"],
            "provider": r["provider"],
            "from_location": r["from_location"],
            "to_location": r["to_location"],
            "travel_date": r["travel_date"],
            "passenger_name": r["passenger_name"],
            "passenger_count": r["passenger_count"],
            "total_price": r["total_price"],
            "payment_method": r["payment_method"],
            "payment_ref": r["payment_ref"],
            "synced_sites": details.get("synced_sites", []),
            "details": details,
            "created_at": r["created_at"],
        }

    @staticmethod
    def _row_to_bus(row: sqlite3.Row) -> dict[str, Any]:
        listed = json.loads(row["listed_platforms_json"])
        prices = json.loads(row["platform_prices_json"])
        if "INPAND Bus" in listed:
            listed = ["RedBus" if p == "INPAND Bus" else p for p in listed]
        if "INPAND Bus" in prices:
            rb = dict(prices.pop("INPAND Bus"))
            rb["platform"] = "RedBus"
            if rb.get("coupon_code") == "INPAND10":
                rb["coupon_code"] = "RED10"
            if isinstance(rb.get("perk"), str):
                rb["perk"] = rb["perk"].replace("INPAND Bus", "RedBus")
            prices["RedBus"] = rb
        return {
            "id": row["id"],
            "from_city": row["from_city"],
            "to_city": row["to_city"],
            "operator": row["operator"],
            "bus_type": row["bus_type"],
            "departure": row["departure"],
            "arrival": row["arrival"],
            "duration": row["duration"],
            "rating": row["rating"],
            "reviews": row["reviews"],
            "seats_available": row["seats_available"],
            "total_seats": row["total_seats"],
            "amenities": json.loads(row["amenities_json"]),
            "boarding_points": json.loads(row["boarding_json"]),
            "dropping_points": json.loads(row["dropping_json"]),
            "listed_platforms": listed,
            "platform_prices": prices,
        }

    @staticmethod
    def _row_to_flight(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "from_city": row["from_city"],
            "to_city": row["to_city"],
            "from_code": row["from_code"],
            "to_code": row["to_code"],
            "airline": row["airline"],
            "airline_code": row["airline_code"],
            "flight_number": row["flight_number"],
            "aircraft": row["aircraft"],
            "departure": row["departure"],
            "arrival": row["arrival"],
            "duration": row["duration"],
            "stops": row["stops"],
            "stop_info": row["stop_info"],
            "cabin_baggage": row["cabin_baggage"],
            "checkin_baggage": row["checkin_baggage"],
            "seats_left": row["seats_left"],
            "fares": json.loads(row["fares_json"]),
            "meal": row["meal"],
        }

    @staticmethod
    def _row_to_user(row: sqlite3.Row, include_secret: bool = False) -> dict[str, Any]:
        keys = set(row.keys())
        out = {
            "user_id": row["user_id"],
            "full_name": row["full_name"],
            "phone": row["phone"],
            "email": row["email"],
            "role": row["role"] if "role" in keys else "customer",
            "status": row["status"] if "status" in keys else "ACTIVE",
            "approved_by": row["approved_by"] if "approved_by" in keys else "",
            "created_at": row["created_at"],
        }
        if include_secret:
            out["password_hash"] = row["password_hash"]
        return out

    def has_active_manager(self) -> bool:
        """Return True if at least one active Manager account exists."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM users WHERE role = 'manager' AND status = 'ACTIVE' LIMIT 1"
            ).fetchone()
        return row is not None

    def create_user(
        self,
        full_name: str,
        phone: str,
        email: str,
        password_hash: str,
        role: str = "customer",
        status: str = "ACTIVE",
        approved_by: str = "",
    ) -> dict[str, Any]:
        """Create a new user account with unique phone, email, role, and activation status."""
        user_id = f"USR-{uuid.uuid4().hex[:10].upper()}"
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE phone = ?", (phone,)).fetchone():
                raise ValueError("An account with this phone number already exists.")
            if conn.execute("SELECT 1 FROM users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone():
                raise ValueError("An account with this email address already exists.")
            conn.execute(
                """
                INSERT INTO users (user_id, full_name, phone, email, password_hash, role, status, approved_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, full_name.strip(), phone, email.strip().lower(), password_hash, role, status, approved_by, created_at),
            )
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(row)

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def list_accounts_for_manager(self) -> list[dict[str, Any]]:
        """List pending approvals first, followed by recent staff/manager/customer accounts."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM users
                ORDER BY CASE WHEN status = 'PENDING_APPROVAL' THEN 0 ELSE 1 END, created_at DESC
                LIMIT 200
                """
            ).fetchall()
        return [self._row_to_user(r) for r in rows]

    def update_user_approval(self, user_id: str, status: str, approved_by: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("Account not found.")
            conn.execute(
                "UPDATE users SET status = ?, approved_by = ? WHERE user_id = ?",
                (status, approved_by, user_id),
            )
            updated = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(updated)

    def first_manager_id(self) -> str | None:
        """user_id of the earliest Manager account (None while no manager exists yet)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT user_id FROM users WHERE role = 'manager' ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
        return row["user_id"] if row else None

    def list_users_by_role_status(self, role: str, status: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM users WHERE role = ? AND status = ? ORDER BY created_at ASC",
                (role, status),
            ).fetchall()
        return [self._row_to_user(r) for r in rows]

    def record_email(self, to_email: str, subject: str, body: str, delivery_mode: str) -> None:
        """Keep a copy of every outgoing account / ticket email (also the only copy when SMTP is not set up)."""
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO email_outbox (to_email, subject, body, delivery_mode, created_at) VALUES (?, ?, ?, ?, ?)",
                (to_email, subject, body, delivery_mode, created_at),
            )

    def list_emails(self, to_email: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if to_email:
                rows = conn.execute(
                    "SELECT * FROM email_outbox WHERE LOWER(to_email) = LOWER(?) ORDER BY email_id ASC", (to_email,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM email_outbox ORDER BY email_id ASC").fetchall()
        return [dict(r) for r in rows]

    def get_user_by_phone(self, phone: str, include_secret: bool = False) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
        return self._row_to_user(row, include_secret=include_secret) if row else None

    def get_user_by_email(self, email: str, include_secret: bool = False) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (email.strip(),)).fetchone()
        return self._row_to_user(row, include_secret=include_secret) if row else None

    def get_user_by_identifier(self, identifier: str, include_secret: bool = False) -> dict[str, Any] | None:
        ident = identifier.strip()
        if "@" in ident:
            return self.get_user_by_email(ident, include_secret=include_secret)
        digits = "".join(ch for ch in ident if ch.isdigit())
        if len(digits) > 10 and digits.startswith("91"):
            digits = digits[-10:]
        return self.get_user_by_phone(digits or ident, include_secret=include_secret)

    def update_user_password(self, phone: str, password_hash: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
            if not row:
                raise ValueError("Account not found for this phone number.")
            conn.execute("UPDATE users SET password_hash = ? WHERE phone = ?", (password_hash, phone))
            updated = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
        return self._row_to_user(updated)

    def create_session(self, user_id: str, expires_at: str) -> str:
        token = uuid.uuid4().hex + uuid.uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO user_sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token, user_id, created_at, expires_at),
            )
        return token

    def get_user_by_session(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.*, s.expires_at
                FROM user_sessions s
                JOIN users u ON u.user_id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if not row:
                return None
            if datetime.now(timezone.utc) > datetime.fromisoformat(row["expires_at"]):
                conn.execute("DELETE FROM user_sessions WHERE token = ?", (token,))
                return None
        return self._row_to_user(row)

    def delete_session(self, token: str) -> None:
        if not token:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM user_sessions WHERE token = ?", (token,))

    def save_password_otp(self, phone: str, email: str, otp_hash: str, expires_at: str) -> None:
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO password_reset_otps (phone, email, otp_hash, expires_at, attempts, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                ON CONFLICT(phone) DO UPDATE SET
                    email = excluded.email,
                    otp_hash = excluded.otp_hash,
                    expires_at = excluded.expires_at,
                    attempts = 0,
                    created_at = excluded.created_at
                """,
                (phone, email, otp_hash, expires_at, created_at),
            )

    def get_password_otp(self, phone: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM password_reset_otps WHERE phone = ?", (phone,)).fetchone()
        return dict(row) if row else None

    def increment_otp_attempts(self, phone: str) -> int:
        with self._connect() as conn:
            conn.execute("UPDATE password_reset_otps SET attempts = attempts + 1 WHERE phone = ?", (phone,))
            row = conn.execute("SELECT attempts FROM password_reset_otps WHERE phone = ?", (phone,)).fetchone()
        return int(row["attempts"]) if row else 0

    def delete_password_otp(self, phone: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM password_reset_otps WHERE phone = ?", (phone,))

    @staticmethod
    def _row_to_train(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "train_number": row["train_number"],
            "train_name": row["train_name"],
            "train_type": row["train_type"],
            "from_city": row["from_city"],
            "to_city": row["to_city"],
            "from_station": row["from_station"],
            "from_code": row["from_code"],
            "to_station": row["to_station"],
            "to_code": row["to_code"],
            "departure": row["departure"],
            "arrival": row["arrival"],
            "duration": row["duration"],
            "distance_km": row["distance_km"],
            "runs_on": json.loads(row["runs_on_json"]),
            "classes": json.loads(row["classes_json"]),
            "schedule": json.loads(row["schedule_json"]),
        }

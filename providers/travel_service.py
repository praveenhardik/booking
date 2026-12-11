"""Business logic for INPAND Bus (RedBus/Zingbus/AbhiBus), Flight, and IRCTC Train search & booking."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import smtplib
import uuid
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import ExternalAPIConfig, SMTPConfig
from data.seed_data import (
    CITIES,
    resolve_city,
    synthesize_buses,
    synthesize_flights,
    synthesize_trains,
)
from database import TravelDatabase

PLATFORMS = ("RedBus", "AbhiBus", "Zingbus")
FLIGHT_PORTALS = ("Airline Direct", "MakeMyTrip", "Goibibo", "Cleartrip", "EaseMyTrip")
AIRLINES = ("AirAsia", "Air India", "IndiGo", "Akasa Air", "SpiceJet", "Air India Express")

PAYMENT_METHODS = ("GPay", "PhonePe", "Paytm", "BHIM", "UPI")
# Payee (merchant) UPI handle used in upi:// links. Sandbox value; replace with your PSP merchant VPA.
MERCHANT_VPA = os.environ.get("TRAVEL_HUB_MERCHANT_VPA", "praveenrps3008@oksbi").strip()  # receiving UPI ID (bank-linked); override with TRAVEL_HUB_MERCHANT_VPA
MERCHANT_VPA_CONFIGURED = MERCHANT_VPA.lower() not in ("", "yourname@upi")
MERCHANT_NAME = os.environ.get("TRAVEL_HUB_MERCHANT_NAME", "INPAND Bus").strip() or "INPAND Bus"
# Optional 4-digit MCC (set only for registered PG/merchant accounts so tr/mc follow NPCI merchant rules).
MERCHANT_MC = os.environ.get("TRAVEL_HUB_MERCHANT_MC", "").strip()
# Session & password reset OTP settings.
SESSION_TTL = timedelta(hours=72)
AUTH_OTP_TTL = timedelta(minutes=10)
AUTH_OTP_MAX_ATTEMPTS = 5
# Android package names used to open the selected UPI app directly (intent:// links).
UPI_APP_PACKAGES = {
    "GPay": "com.google.android.apps.nbu.paisa.user",
    "PhonePe": "com.phonepe.app",
    "Paytm": "net.one97.paytm",
    "BHIM": "in.org.npci.upiapp",
}
# Sandbox UPI app screen + sandbox pay endpoints. Set TRAVEL_HUB_SANDBOX_UPI=0 in production.
PAYMENT_SANDBOX_ENABLED = os.environ.get("TRAVEL_HUB_SANDBOX_UPI", "0").lower() in {"1", "true", "yes"}
# Shared secret for signing payment-provider webhooks (HMAC-SHA256 over the raw body).
PAYMENT_WEBHOOK_SECRET = os.environ.get("TRAVEL_HUB_WEBHOOK_SECRET", "sandbox-webhook-secret-change-me")
# Build marker: the browser page checks it and warns when the server process is older than the page.
APP_BUILD = "upi-manual-verify-v5"
# Card OTP: valid for 5 minutes, 3 attempts.
CARD_OTP_TTL = timedelta(minutes=5)
CARD_OTP_MAX_ATTEMPTS = 3
# Account roles and activation status. Staff need a manager's approval; customers and managers are active at once.
ROLE_CUSTOMER = "customer"
ROLE_STAFF = "staff"
ROLE_MANAGER = "manager"
ACCOUNT_ROLES = (ROLE_CUSTOMER, ROLE_STAFF, ROLE_MANAGER)
ROLE_LABELS = {ROLE_CUSTOMER: "Customer", ROLE_STAFF: "Staff", ROLE_MANAGER: "Manager"}
STATUS_ACTIVE = "ACTIVE"
STATUS_PENDING = "PENDING_APPROVAL"
STATUS_REJECTED = "REJECTED"


class AuthError(ValueError):
    """Login or manager permission is missing. ``status`` is the HTTP status to return (401 or 403)."""

    def __init__(self, message: str, status: int = 401) -> None:
        super().__init__(message)
        self.status = status

# Seat fare rule (placeholder for the operator's real fare feed): lower-berth seats cost this % more
# than upper-berth seats on sleeper coaches. Seater coaches have one fare for every seat.
DECK_PREMIUM_PERCENT = {"lower": 10, "upper": 0}

RESERVATION_CHARGES = {
    "2S": 15,
    "SL": 20,
    "CC": 40,
    "EC": 60,
    "3E": 40,
    "3A": 40,
    "2A": 50,
    "1A": 60,
}

SUPERFAST_CHARGES = {
    "2S": 15,
    "SL": 30,
    "CC": 45,
    "EC": 75,
    "3E": 45,
    "3A": 45,
    "2A": 45,
    "1A": 75,
}

TATKAL_CAPS = {
    "2S": (10, 15),
    "SL": (100, 200),
    "CC": (125, 225),
    "EC": (400, 500),
    "3E": (300, 400),
    "3A": (300, 400),
    "2A": (400, 500),
    "1A": (400, 500),
}


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _adjust_train_status(base_status: str, booked_extra: int) -> str:
    """Decrement IRCTC availability or advance RAC/WL after bookings across sites."""
    if booked_extra <= 0:
        return base_status
    m_avail = re.match(r"AVAILABLE-(\d+)", base_status)
    if m_avail:
        rem = int(m_avail.group(1)) - booked_extra
        if rem > 0:
            return f"AVAILABLE-{rem:04d}"
        rac_num = 1 + abs(rem)
        return f"RAC {rac_num}"
    m_rac = re.match(r"RAC\s+(\d+)", base_status)
    if m_rac:
        return f"RAC {int(m_rac.group(1)) + booked_extra}"
    m_wl = re.match(r"(TQWL|WL)\s+(\d+)", base_status)
    if m_wl:
        return f"{m_wl.group(1)} {int(m_wl.group(2)) + booked_extra}"
    return base_status


class TravelService:
    """Unified travel search, seat layout, price comparison, payment, and booking service."""

    def __init__(
        self,
        db: TravelDatabase,
        external_api: ExternalAPIConfig | None = None,
        smtp_config: SMTPConfig | None = None,
    ) -> None:
        self.db = db
        self.external_api = external_api or ExternalAPIConfig()
        self.smtp = smtp_config or SMTPConfig()

    def get_metadata(self) -> dict[str, Any]:
        """Return supported cities, platforms, payment methods, and provider mode."""
        return {
            "cities": CITIES,
            "bus_platforms": list(PLATFORMS),
            "flight_portals": list(FLIGHT_PORTALS),
            "airlines": list(AIRLINES),
            "payment_methods": list(PAYMENT_METHODS),
            "build": APP_BUILD,
            "quotas": ["GENERAL", "TATKAL", "PREMIUM TATKAL", "LADIES", "SENIOR CITIZEN"],
            "cabins": ["Economy", "Premium Economy", "Business"],
            "external_api_enabled": self.external_api.enabled,
        }

    def _find_bus(self, bus_id: str, from_city: str, to_city: str) -> dict[str, Any]:
        bus = self.db.get_bus_by_id(bus_id)
        if bus:
            return bus
        f_rec = resolve_city(from_city)
        t_rec = resolve_city(to_city)
        candidates = synthesize_buses(f_rec["city"], t_rec["city"])
        bus = next((b for b in candidates if b["id"] == bus_id), candidates[0] if candidates else None)
        if not bus:
            raise ValueError(f"Bus '{bus_id}' was not found.")
        return bus

    @staticmethod
    def _parse_travel_date(travel_date: str) -> date:
        try:
            return date.fromisoformat(str(travel_date).strip()[:10])
        except ValueError:
            return date.today() + timedelta(days=1)

    @staticmethod
    def _decode_running_weekdays(runs_on: list[str]) -> set[int]:
        """Map IRCTC-style runs_on codes (e.g. ['M','T','W','F','S','S']) to weekday indices 0..6."""
        tokens = [str(x).strip().upper() for x in runs_on]
        if len(tokens) == 7:
            return set(range(7))
        if tokens == ["M", "T", "W", "F", "S", "S"]:
            return {0, 1, 2, 4, 5, 6}  # no Thursday
        if tokens == ["M", "T", "T", "F", "S", "S"]:
            return {0, 1, 3, 4, 5, 6}  # no Wednesday
        if tokens == ["M", "W", "F", "S"]:
            return {0, 2, 4, 6}
        days: set[int] = set()
        t_seen = 0
        s_seen = 0
        for tok in tokens:
            if tok == "M":
                days.add(0)
            elif tok == "T":
                days.add(1 if t_seen == 0 else 3)
                t_seen += 1
            elif tok == "W":
                days.add(2)
            elif tok == "F":
                days.add(4)
            elif tok == "S":
                days.add(5 if s_seen == 0 else 6)
                s_seen += 1
        return days or set(range(7))

    @staticmethod
    def _bus_has_upper(bus: dict[str, Any]) -> bool:
        t = bus["bus_type"].lower()
        return ("sleeper" in t and "semi-sleeper" not in t) or "seater / sleeper" in t

    def _seat_factor(self, bus: dict[str, Any], seat: str) -> float:
        if not self._bus_has_upper(bus):
            return 1.0
        return 1 + DECK_PREMIUM_PERCENT["upper" if seat.startswith("U") else "lower"] / 100

    def _bus_quote(self, bus: dict[str, Any], seats: list[str], provider: str) -> dict[str, Any]:
        """Per-seat fares for one platform. The same function prices the comparison and the payment."""
        prices = bus["platform_prices"]
        pdata = prices.get(provider)
        if not pdata:
            norm = re.sub(r"\s+", "", provider.strip().lower())
            pdata = next(
                (v for k, v in prices.items() if re.sub(r"\s+", "", k.lower()) == norm),
                None,
            )
        if not pdata:
            raise ValueError(f"Unknown platform '{provider}'.")
        per_seat = []
        for seat in seats:
            f = self._seat_factor(bus, seat)
            fare = round(int(pdata["final_price"]) * f)
            base = round(int(pdata["base_fare"]) * f)
            disc = round(int(pdata["discount"]) * f)
            per_seat.append({
                "seat": seat,
                "base_fare": base,
                "discount": disc,
                "taxes_and_fee": fare - base + disc,
                "fare": fare,
            })
        return {
            "available": bool(pdata.get("available", True)),
            "per_seat": per_seat,
            "base_total": sum(x["base_fare"] for x in per_seat),
            "discount_total": sum(x["discount"] for x in per_seat),
            "taxes_total": sum(x["taxes_and_fee"] for x in per_seat),
            "grand_total": sum(x["fare"] for x in per_seat),
        }

    def build_bus_seat_map(self, bus: dict[str, Any], travel_date: str) -> dict[str, Any]:
        """Build Lower Deck & Upper Deck seat layout with cross-platform booked seats."""
        bus_type = bus["bus_type"]
        has_sleeper = "sleeper" in bus_type.lower() and "semi-sleeper" not in bus_type.lower()
        is_seater_sleeper = "seater / sleeper" in bus_type.lower()
        is_semi_sleeper = "semi-sleeper" in bus_type.lower()

        if has_sleeper or is_seater_sleeper:
            # 2+1 layout: 6 rows x 3 seats = 18 per deck (36 total)
            lower_layout = "sleeper_2_1" if not is_seater_sleeper else "seater_2_1"
            upper_layout = "sleeper_2_1"
            lower_seats = [f"L{i}" for i in range(1, 19)]
            upper_seats = [f"U{i}" for i in range(1, 19)]
        else:
            # Pure Seater / Semi-Sleeper 2+2 layout on Lower Deck (10 rows x 4 = 40 seats)
            lower_layout = "seater_2_2"
            upper_layout = "none"
            total_l = 40 if int(bus.get("total_seats", 40)) >= 40 else 32
            lower_seats = [f"L{i}" for i in range(1, total_l + 1)]
            upper_seats = []

        all_seats = lower_seats + upper_seats
        external_booked: set[str] = {str(s).strip() for s in (bus.get("booked_seats") or []) if str(s).strip()}
        for plat_seats in (bus.get("booked_seats_by_platform") or {}).values():
            external_booked.update(str(s).strip() for s in (plat_seats or []) if str(s).strip())
        external_booked &= set(all_seats)

        # Date-aware pre-occupied seats when no external booked list was supplied
        if external_booked:
            seeded = sorted(external_booked)
        else:
            parsed_date = self._parse_travel_date(travel_date)
            days_ahead = (parsed_date - date.today()).days
            date_bias = 4 if days_ahead <= 1 else 2 if days_ahead <= 4 else 0 if days_ahead <= 14 else -3
            weekend_bias = 3 if parsed_date.weekday() in {4, 5, 6} else 0
            date_var = (int(hashlib.md5(f"occ:{bus['id']}:{travel_date}".encode("utf-8")).hexdigest()[:2], 16) % 7) - 3
            base_prebooked = len(all_seats) - int(bus.get("seats_available", 18)) + date_bias + weekend_bias + date_var
            target_prebooked = max(2, min(len(all_seats) - 6, base_prebooked))
            seed_pool = [s for s in all_seats if s not in {"L1", "L2"}]
            seeded = sorted(
                seed_pool,
                key=lambda s: hashlib.md5(f"{bus['id']}:{travel_date}:{s}".encode("utf-8")).hexdigest(),
            )[:target_prebooked]

        user_booked = self.db.get_booked_bus_seats(bus["id"], travel_date)
        held_seats = [s for s in self.db.get_held_bus_seats(bus["id"], travel_date) if s not in user_booked]
        booked_set = sorted(set(seeded) | set(user_booked))
        booked_lookup = set(booked_set) | set(held_seats)
        remaining = max(0, len(all_seats) - len(booked_set))

        avail_seats = [s for s in all_seats if s not in booked_lookup]
        ladies_seats = sorted(
            [
                s
                for s in avail_seats
                if s not in {"L1", "L2"}
                and int(hashlib.md5(f"ladies:{bus['id']}:{travel_date}:{s}".encode("utf-8")).hexdigest()[:2], 16) % 7 == 0
            ]
        )[:4]

        lower_avail = sum(1 for s in lower_seats if s not in set(booked_set))
        upper_avail = sum(1 for s in upper_seats if s not in set(booked_set))
        redbus_entry = bus["platform_prices"].get("RedBus") or next(iter(bus["platform_prices"].values()), {})
        redbus_price = int(redbus_entry.get("final_price", 500))

        seat_fares = {s: round(redbus_price * self._seat_factor(bus, s)) for s in all_seats}
        unique_fares = sorted({seat_fares[s] for s in avail_seats} or set(seat_fares.values()))

        return {
            "bus_id": bus["id"],
            "travel_date": travel_date,
            "has_upper_deck": bool(upper_seats),
            "lower_layout": lower_layout,
            "upper_layout": upper_layout,
            "lower_seats": lower_seats,
            "upper_seats": upper_seats,
            "booked_seats": booked_set,
            "held_seats": held_seats,
            "ladies_seats": ladies_seats,
            "user_booked_seats": user_booked,
            "total_seats": len(all_seats),
            "seats_available": remaining,
            "lower_available_count": lower_avail,
            "upper_available_count": upper_avail,
            "redbus_seat_price": redbus_price,
            "seat_fares": seat_fares,
            "unique_fares": unique_fares,
            "synced_platforms": list(PLATFORMS),
        }

    def get_bus_seats(self, bus_id: str, from_city: str, to_city: str, travel_date: str) -> dict[str, Any]:
        """Return full Lower/Upper deck seat map and live cross-platform booked seats."""
        bus = self._find_bus(bus_id, from_city, to_city)
        seat_map = self.build_bus_seat_map(bus, travel_date)
        return {"bus": bus, "seat_map": seat_map}

    def search_buses(
        self,
        from_city: str,
        to_city: str,
        travel_date: str,
        platform: str = "All",
    ) -> dict[str, Any]:
        """Search buses across RedBus, Zingbus, and AbhiBus with live cross-site seat counts."""
        f_rec = resolve_city(from_city)
        t_rec = resolve_city(to_city)
        if f_rec["city"].lower() == t_rec["city"].lower():
            raise ValueError("Source and destination cities must be different.")

        buses = self._fetch_external_buses(f_rec["city"], t_rec["city"], travel_date)
        source_mode = "external_api"
        if buses is None:
            buses = self.db.get_buses(f_rec["city"], t_rec["city"])
            if not buses:
                buses = synthesize_buses(f_rec["city"], t_rec["city"])
            source_mode = "local_dataset"

        normalized_platform = re.sub(r"\s+", "", platform.strip().lower())
        filtered: list[dict[str, Any]] = []
        for bus in buses:
            listed_lower = [re.sub(r"\s+", "", p.lower()) for p in bus["listed_platforms"]]
            if normalized_platform != "all" and normalized_platform not in listed_lower:
                continue

            seat_map = self.build_bus_seat_map(bus, travel_date)
            prices = bus["platform_prices"]
            available_offers = [p for p in prices.values() if p.get("available", True)]
            cheapest = min(available_offers, key=lambda p: p["final_price"]) if available_offers else None
            enriched = dict(bus)
            enriched["travel_date"] = travel_date
            enriched["seats_available"] = seat_map["seats_available"]
            enriched["lower_available_count"] = seat_map["lower_available_count"]
            enriched["upper_available_count"] = seat_map["upper_available_count"]
            enriched["total_seats"] = seat_map["total_seats"]
            enriched["has_upper_deck"] = seat_map["has_upper_deck"]
            enriched["booked_seats"] = seat_map["booked_seats"]
            enriched["unique_fares"] = seat_map["unique_fares"]
            enriched["best_platform"] = cheapest["platform"] if cheapest else "RedBus"
            enriched["lowest_price"] = cheapest["final_price"] if cheapest else 0
            filtered.append(enriched)

        filtered.sort(key=lambda b: b["lowest_price"])
        return {
            "from": f_rec,
            "to": t_rec,
            "travel_date": travel_date,
            "platform_filter": platform,
            "source_mode": source_mode,
            "count": len(filtered),
            "buses": filtered,
        }

    def compare_bus_prices(
        self,
        bus_id: str,
        from_city: str,
        to_city: str,
        travel_date: str,
        selected_seats: list[str] | None = None,
        boarding_point: str = "",
        dropping_point: str = "",
    ) -> dict[str, Any]:
        """Return confirmed bus details and side-by-side prices across RedBus, AbhiBus, and Zingbus."""
        seats = list(dict.fromkeys(s.strip() for s in (selected_seats or []) if s and s.strip()))
        if not seats:
            raise ValueError("Select at least one seat.")
        if len(seats) > 6:
            raise ValueError("You can select up to 6 seats per booking.")
        seat_count = len(seats)
        bus = self._find_bus(bus_id, from_city, to_city)
        seat_map = self.build_bus_seat_map(bus, travel_date)

        already_booked = sorted(set(seats) & set(seat_map["booked_seats"]))
        if already_booked:
            raise ValueError(
                f"Seat(s) {', '.join(already_booked)} are already booked across RedBus / AbhiBus / Zingbus."
            )

        comparisons: list[dict[str, Any]] = []
        for pname in PLATFORMS:
            pdata = bus["platform_prices"].get(pname)
            if not pdata:
                continue
            quote = self._bus_quote(bus, seats, pname)
            n = max(1, seat_count)
            comparisons.append({
                "platform": pname,
                "available": quote["available"],
                "coupon_code": pdata.get("coupon_code", ""),
                "perk": pdata.get("perk", ""),
                "cancellation_policy": pdata.get("cancellation_policy", ""),
                "seat_fares": [{"seat": x["seat"], "fare": x["fare"]} for x in quote["per_seat"]],
                "per_seat_base": round(quote["base_total"] / n),
                "per_seat_discount": round(quote["discount_total"] / n),
                "per_seat_taxes": round(quote["taxes_total"] / n),
                "per_seat_price": round(quote["grand_total"] / n),
                "base_total": quote["base_total"],
                "discount_total": quote["discount_total"],
                "taxes_total": quote["taxes_total"],
                "grand_total": quote["grand_total"],
            })

        avail_comps = [c for c in comparisons if c["available"]]
        min_total = min((c["grand_total"] for c in avail_comps), default=0)
        max_total = max((c["grand_total"] for c in avail_comps), default=0)
        for comp in comparisons:
            comp["is_cheapest"] = comp["available"] and comp["grand_total"] == min_total
            comp["savings_vs_highest"] = max(0, max_total - comp["grand_total"]) if comp["available"] else 0

        comparisons.sort(key=lambda c: (not c["available"], c["grand_total"]))

        seat_labels = [
            f"{s} ({'Upper' if s.startswith('U') else 'Lower'})" for s in seats
        ]

        return {
            "confirmed": True,
            "bus": {
                "id": bus["id"],
                "operator": bus["operator"],
                "bus_type": bus["bus_type"],
                "from_city": bus["from_city"],
                "to_city": bus["to_city"],
                "departure": bus["departure"],
                "arrival": bus["arrival"],
                "duration": bus["duration"],
                "rating": bus["rating"],
                "travel_date": travel_date,
                "selected_seats": seats,
                "selected_seat_labels": seat_labels,
                "seat_count": seat_count,
                "boarding_point": boarding_point or bus["boarding_points"][0],
                "dropping_point": dropping_point or bus["dropping_points"][0],
            },
            "platform_comparisons": comparisons,
            "cheapest_platform": comparisons[0]["platform"] if comparisons else "",
            "max_savings": max(0, max_total - min_total),
            "cross_site_sync": list(PLATFORMS),
        }

    @staticmethod
    def _flight_portal_prices(flt: dict[str, Any], base_per_pax: int, taxes_per_pax: int, pax: int) -> list[dict[str, Any]]:
        """Build fare comparisons across Airline Direct, MakeMyTrip, Goibibo, Cleartrip, and EaseMyTrip."""
        base_total = base_per_pax * pax
        taxes_total = taxes_per_pax * pax
        seed_val = int(hashlib.md5(str(flt.get("id", "")).encode("utf-8")).hexdigest()[:4], 16)
        specs = [
            ("Airline Direct", 0, 0, "DIRECT"),
            ("MakeMyTrip", 95 + (seed_val % 3) * 20, 220 + (seed_val % 4) * 30, "MMTFLY"),
            ("Goibibo", 80 + ((seed_val + 1) % 3) * 25, 210 + ((seed_val + 1) % 4) * 35, "GIFLY"),
            ("Cleartrip", 70 + ((seed_val + 2) % 3) * 20, 195 + ((seed_val + 2) % 4) * 25, "CTFLY"),
            ("EaseMyTrip", 0, 180 + (seed_val % 3) * 30, "EMTZERO"),
        ]
        offers = []
        for portal, conv_fee, discount, coupon in specs:
            total = max(1000 * pax, base_total + taxes_total + conv_fee * pax - discount)
            offers.append({
                "portal": portal,
                "base_total": base_total,
                "taxes_total": taxes_total,
                "convenience_fee": conv_fee * pax,
                "discount": discount,
                "coupon_code": coupon,
                "total_fare": total,
            })
        min_fare = min(o["total_fare"] for o in offers)
        for o in offers:
            o["is_cheapest"] = o["total_fare"] == min_fare
        return offers

    def search_flights(
        self,
        from_city: str,
        to_city: str,
        travel_date: str,
        cabin: str = "Economy",
        passengers: int = 1,
        nonstop_only: bool = False,
        airline: str = "All",
        portal: str = "All",
    ) -> dict[str, Any]:
        """Search all available flights (AirAsia, Air India, IndiGo, etc.) across all booking websites."""
        f_rec = resolve_city(from_city)
        t_rec = resolve_city(to_city)
        if f_rec["city"].lower() == t_rec["city"].lower():
            raise ValueError("Departure and arrival locations must be different.")

        pax = max(1, min(9, int(passengers)))
        flights = self._fetch_external_flights(f_rec["city"], t_rec["city"], travel_date)
        source_mode = "external_api"
        if flights is None:
            flights = self.db.get_flights(f_rec["city"], t_rec["city"])
            if not flights:
                flights = synthesize_flights(f_rec["city"], t_rec["city"])
            source_mode = "local_dataset"

        parsed_date = self._parse_travel_date(travel_date)
        days_ahead = (parsed_date - date.today()).days
        surge_factor = 1.08 if days_ahead <= 1 else 1.03 if days_ahead <= 4 else 1.0 if days_ahead <= 14 else 0.94

        norm_airline = re.sub(r"\s+", "", airline.strip().lower())
        norm_portal = re.sub(r"\s+", "", portal.strip().lower())
        results: list[dict[str, Any]] = []
        for flt in flights:
            if nonstop_only and int(flt["stops"]) > 0:
                continue
            if norm_airline not in {"", "all"}:
                if re.sub(r"\s+", "", str(flt["airline"]).lower()) != norm_airline:
                    continue
            booked_extra = self.db.get_booked_count("flight", flt["id"], travel_date)
            date_delta = int(hashlib.md5(f"{flt['id']}:{travel_date}".encode("utf-8")).hexdigest()[:2], 16) % 5
            base_seats = max(6, int(flt["seats_left"]) - date_delta + (3 if days_ahead > 14 else 0))
            seats_left = max(0, base_seats - booked_extra)

            raw_unit_fare = int(flt["fares"].get(cabin, flt["fares"].get("Economy", 4500)))
            unit_fare = max(1800, round((raw_unit_fare * surge_factor) / 10) * 10)
            taxes = round(unit_fare * 0.12)
            total_per_pax = unit_fare + taxes
            portal_offers = self._flight_portal_prices(flt, unit_fare, taxes, pax)
            if norm_portal not in {"", "all"}:
                matched_offers = [o for o in portal_offers if re.sub(r"\s+", "", o["portal"].lower()) == norm_portal]
                if not matched_offers:
                    continue
                selected_offer = matched_offers[0]
            else:
                selected_offer = min(portal_offers, key=lambda o: o["total_fare"])

            item = dict(flt)
            item["travel_date"] = travel_date
            item["cabin"] = cabin
            item["passengers"] = pax
            item["seats_left"] = seats_left
            item["base_fare_per_pax"] = unit_fare
            item["taxes_per_pax"] = taxes
            item["fare_per_pax"] = total_per_pax
            item["total_fare"] = total_per_pax * pax
            item["listed_portals"] = [o["portal"] for o in portal_offers]
            item["portal_prices"] = portal_offers
            item["best_portal"] = selected_offer["portal"]
            item["lowest_total_fare"] = selected_offer["total_fare"]
            item["refundable"] = "Free Date Change" if flt["airline"] in {"Air India", "Akasa Air"} else "Partially Refundable"
            results.append(item)

        results.sort(key=lambda f: f["lowest_total_fare"])
        # Build 5-day fare calendar strip around selected date matching exact portal pricing
        calendar_strip: list[dict[str, Any]] = []
        base_min_raw = min((int(f["fares"].get(cabin, f["fares"].get("Economy", 4500))) for f in flights), default=4500)
        start_strip = max(date.today(), parsed_date - timedelta(days=1))
        for offset in range(5):
            d_obj = start_strip + timedelta(days=offset)
            d_iso = d_obj.isoformat()
            d_ahead = (d_obj - date.today()).days
            d_surge = 1.08 if d_ahead <= 1 else 1.03 if d_ahead <= 4 else 1.0 if d_ahead <= 14 else 0.94
            d_unit = max(1800, round((base_min_raw * d_surge) / 10) * 10)
            d_tax = round(d_unit * 0.12)
            # Apply best portal discount ratio (~lowest portal price for the route)
            d_total = max(1800, (d_unit + d_tax) * pax - (220 * pax))
            if results and d_iso == travel_date:
                d_total = results[0]["lowest_total_fare"]
            calendar_strip.append({
                "date": d_iso,
                "label": d_obj.strftime("%a, %d %b"),
                "lowest_fare": d_total,
                "selected": d_iso == travel_date,
            })

        return {
            "from": f_rec,
            "to": t_rec,
            "travel_date": travel_date,
            "cabin": cabin,
            "passengers": pax,
            "airline_filter": airline,
            "portal_filter": portal,
            "source_mode": source_mode,
            "count": len(results),
            "calendar_strip": calendar_strip,
            "flights": results,
        }

    def search_trains(
        self,
        from_city: str,
        to_city: str,
        travel_date: str,
        quota: str = "GENERAL",
    ) -> dict[str, Any]:
        """Return IRCTC-formatted train availability, class fares, and schedule output."""
        f_rec = resolve_city(from_city)
        t_rec = resolve_city(to_city)
        if f_rec["city"].lower() == t_rec["city"].lower():
            raise ValueError("Origin and destination stations must be different.")

        parsed_date = self._parse_travel_date(travel_date)
        weekday_idx = parsed_date.weekday()
        weekday_name = parsed_date.strftime("%a")
        days_ahead = (parsed_date - date.today()).days

        norm_quota = quota.strip().upper() or "GENERAL"
        trains = self._fetch_external_trains(f_rec["station_code"], t_rec["station_code"], travel_date)
        source_mode = "external_api"
        if trains is None:
            trains = self.db.get_trains(f_rec["city"], t_rec["city"])
            if not trains:
                trains = synthesize_trains(f_rec["city"], t_rec["city"])
            source_mode = "local_dataset"

        running_trains = [t for t in trains if weekday_idx in self._decode_running_weekdays(t["runs_on"])]
        selected_trains = running_trains or trains

        enriched_trains: list[dict[str, Any]] = []
        for trn in selected_trains:
            run_weekdays = self._decode_running_weekdays(trn["runs_on"])
            runs_today = weekday_idx in run_weekdays
            day_letters = ["M", "T", "W", "T", "F", "S", "S"]
            running_days_flags = [
                {"day": letter, "runs": idx in run_weekdays}
                for idx, letter in enumerate(day_letters)
            ]
            # Collect next 5 running dates starting from travel_date
            upcoming_run_dates: list[date] = []
            probe = parsed_date
            for _ in range(14):
                if probe.weekday() in run_weekdays:
                    upcoming_run_dates.append(probe)
                    if len(upcoming_run_dates) >= 5:
                        break
                probe += timedelta(days=1)

            is_sf = trn["train_type"] in {"SUPERFAST", "RAJDHANI", "SHATABDI", "VANDE BHARAT"}
            classes_out: list[dict[str, Any]] = []
            for cls in trn["classes"]:
                code = cls["code"]
                base = int(cls["base_fare"])
                res_chg = RESERVATION_CHARGES.get(code, 40)
                sf_chg = SUPERFAST_CHARGES.get(code, 45) if is_sf else 0
                tatkal_chg = 0
                if norm_quota == "TATKAL":
                    low, high = TATKAL_CAPS.get(code, (200, 400))
                    pct = 0.10 if code == "2S" else 0.30
                    tatkal_chg = max(low, min(high, round(base * pct / 5) * 5))
                elif norm_quota == "PREMIUM TATKAL":
                    low, high = TATKAL_CAPS.get(code, (200, 400))
                    tatkal_chg = round(max(low, min(high, round(base * 0.30 / 5) * 5)) * 1.45 / 5) * 5

                subtotal = base + res_chg + sf_chg + tatkal_chg
                is_ac = code not in {"2S", "SL"}
                gst = round(subtotal * 0.05) if is_ac else 0
                conv_fee = 35 if is_ac else 20
                total_fare = subtotal + gst + conv_fee

                def _status_for_date(d_obj: date) -> str:
                    d_iso = d_obj.isoformat()
                    d_ahead = (d_obj - date.today()).days
                    st = cls["status"]
                    if st.startswith("AVAILABLE-"):
                        base_avail = int(st.split("-")[1])
                        date_shift = int(hashlib.md5(f"{trn['train_number']}:{code}:{d_iso}".encode("utf-8")).hexdigest()[:2], 16) % 9
                        adj_avail = max(3, base_avail - date_shift + (6 if d_ahead > 14 else 0))
                        st = f"AVAILABLE-{adj_avail:04d}"
                    if norm_quota == "TATKAL" and st.startswith("AVAILABLE"):
                        st = "TQWL 4" if code == "SL" else "AVAILABLE-0012"
                    booked_cnt = self.db.get_booked_count(
                        "train", f"{trn['train_number']}:{code}:{norm_quota}", d_iso
                    )
                    return _adjust_train_status(st, booked_cnt)

                status = _status_for_date(parsed_date)
                next_dates = []
                for d_obj in upcoming_run_dates:
                    d_status = status if d_obj == parsed_date else _status_for_date(d_obj)
                    cnf_hint = "Direct Confirm" if d_status.startswith("AVAILABLE") else "92% CNF" if d_status.startswith("RAC") else "74% CNF"
                    next_dates.append({
                        "date": d_obj.isoformat(),
                        "label": d_obj.strftime("%a, %d %b"),
                        "status": d_status,
                        "cnf_hint": cnf_hint,
                    })

                classes_out.append({
                    "code": code,
                    "name": cls["name"],
                    "status": status,
                    "base_fare": base,
                    "reservation_charge": res_chg,
                    "superfast_charge": sf_chg,
                    "tatkal_charge": tatkal_chg,
                    "gst": gst,
                    "irctc_convenience_fee": conv_fee,
                    "total_fare": total_fare,
                    "next_dates": next_dates,
                })

            t_out = dict(trn)
            t_out["travel_date"] = travel_date
            t_out["selected_day"] = weekday_name
            t_out["runs_on_selected_date"] = runs_today
            t_out["running_days_flags"] = running_days_flags
            t_out["quota"] = norm_quota
            t_out["classes"] = classes_out
            enriched_trains.append(t_out)

        irctc_text = self._format_irctc_output(f_rec, t_rec, f"{travel_date} ({weekday_name})", norm_quota, enriched_trains)
        return {
            "portal": "IRCTC Next Generation eTicketing System",
            "from": f_rec,
            "to": t_rec,
            "travel_date": travel_date,
            "selected_day": weekday_name,
            "quota": norm_quota,
            "source_mode": source_mode,
            "count": len(enriched_trains),
            "trains": enriched_trains,
            "irctc_output_text": irctc_text,
        }

    def _prepare_booking_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate booking mode, payment method/account, and inventory availability."""
        mode = str(payload.get("mode", "")).lower()
        if mode not in {"bus", "flight", "train"}:
            raise ValueError("Booking mode must be 'bus', 'flight', or 'train'.")
        if not payload.get("provider"):
            raise ValueError("Booking requires a provider.")

        payment_method = str(payload.get("payment_method", "")).strip()
        if payment_method not in PAYMENT_METHODS:
            raise ValueError(
                f"Please select a valid payment method ({', '.join(PAYMENT_METHODS)})."
            )

        payment_account = str(payload.get("payment_account", "")).strip()
        if payment_method == "Card":
            digits = re.sub(r"\D", "", payment_account)
            if not (12 <= len(digits) <= 19) or not _luhn_ok(digits):
                raise ValueError("Please enter a valid card number.")
            expiry = str(payload.get("card_expiry", "")).strip()
            m = re.match(r"^(0[1-9]|1[0-2])/(\d{2})$", expiry)
            if not m:
                raise ValueError("Please enter the card expiry as MM/YY.")
            now = datetime.now(timezone.utc)
            if (2000 + int(m.group(2)), int(m.group(1))) < (now.year, now.month):
                raise ValueError("This card has expired.")
            if not re.match(r"^\d{3,4}$", str(payload.get("card_cvv", "")).strip()):
                raise ValueError("Please enter a valid CVV.")
        else:
            if not re.match(r"^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$", payment_account):
                raise ValueError(f"Please enter a valid {payment_method} UPI ID (e.g. yourname@okicici).")

        details = dict(payload.get("details") or {})
        pax_count = max(1, int(payload.get("passenger_count", 1)))

        if mode == "flight":
            flight_id = str(details.get("id") or details.get("flight_id") or "")
            seats_left = int(details.get("seats_left", 9))
            if seats_left < pax_count:
                raise ValueError("Not enough flight seats remaining across booking portals.")
            details["flight_id"] = flight_id

        clean_payload = dict(payload)
        clean_payload["payment_method"] = payment_method
        if mode == "bus":
            bus_info = details.get("bus") if isinstance(details.get("bus"), dict) else {}
            seats = [str(s).strip() for s in (bus_info.get("selected_seats") or []) if str(s).strip()]
            if not seats:
                raise ValueError("Please select seats before paying.")
            bus = self._find_bus(str(bus_info.get("id", "")), str(payload.get("from_location", "")), str(payload.get("to_location", "")))
            quote = self._bus_quote(bus, seats, str(payload.get("provider", "")))
            if not quote["available"]:
                raise ValueError(f"{payload.get('provider', 'This platform')} has no seats available for this bus right now.")
            if int(payload.get("total_price", 0)) != quote["grand_total"]:
                raise ValueError(f"The fare for your seats is now ₹{quote['grand_total']}. Please review and confirm again.")
            clean_payload["total_price"] = quote["grand_total"]
        total_price = int(clean_payload.get("total_price", 0))
        provider = str(payload.get("provider", ""))
        req_id = "REQ-" + hashlib.md5(f"{mode}:{provider}:{payment_account}:{total_price}".encode("utf-8")).hexdigest()[:8].upper()

        extra_payment_info: dict[str, Any] = {
            "payment_account_masked": self._mask_payment(payment_method, payment_account),
            "payment_request_id": req_id,
        }
        if payment_method != "Card":
            extra_payment_info["entered_upi"] = payment_account
            tn_clean = re.sub(r"[^A-Za-z0-9 ]+", " ", f"{mode.upper()} Ticket {provider}").strip()[:50] or "INPAND Bus Ticket"
            upi_params: dict[str, str] = {
                "pa": MERCHANT_VPA,
                "pn": MERCHANT_NAME,
                "am": f"{float(total_price):.2f}",
                "cu": "INR",
                "tn": tn_clean,
            }
            if MERCHANT_MC:
                upi_params["mc"] = MERCHANT_MC
                upi_params["tr"] = req_id
            extra_payment_info["upi_collect_uri"] = (
                f"upi://pay?{urllib.parse.urlencode(upi_params, quote_via=urllib.parse.quote)}"
            )

        clean_payload["details"] = {
            **details,
            **extra_payment_info,
        }
        return clean_payload

    def initiate_booking(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send payment notification to the entered UPI / Card & site portal and return PENDING_PAYMENT."""
        clean_payload = self._prepare_booking_payload(payload)
        pending = self.db.create_pending_booking(clean_payload)
        details = pending["details"]
        entered_upi = details.get("entered_upi", "")
        target_label = entered_upi or details.get("payment_account_masked", "")
        return {
            "booking": pending,
            "notification": {
                "payment_app": pending["payment_method"],
                "entered_upi": entered_upi,
                "account_display": target_label,
                "upi_collect_uri": details.get("upi_collect_uri", ""),
                "payment_request_id": details.get("payment_request_id", ""),
                "site_portal": pending["provider"],
                "wait_until_confirmed": True,
                "timeout_seconds": None,
                "amount": pending["total_price"],
                "merchant": pending["provider"],
                "status_message": "Wait for the payment confirmation",
                "detail_message": (
                    f"Payment confirmation request sent to entered {pending['payment_method']} "
                    f"({target_label}) and {pending['provider']}."
                ),
            },
        }

    def get_booking_status(self, booking_id: str) -> dict[str, Any]:
        """Return current payment & ticket confirmation status."""
        booking = self.db.get_booking(booking_id)
        if not booking:
            raise ValueError("Booking session not found.")
        return {"booking": booking}

    @staticmethod
    def _upi_tr(booking_id: str) -> str:
        return "IB" + booking_id.replace("-", "").upper()[:20]

    def _upi_links(self, booking: dict[str, Any]) -> dict[str, Any]:
        """UPI hand-off links: the selected app opens with merchant, amount and note prefilled."""
        tr = self._upi_tr(booking["booking_id"])
        tn_clean = re.sub(
            r"[^A-Za-z0-9 ]+",
            " ",
            f"{booking['mode'].upper()} Ticket {booking['provider']}",
        ).strip()[:50] or "INPAND Bus Ticket"
        params: dict[str, str] = {
            "pa": MERCHANT_VPA,
            "pn": MERCHANT_NAME,
            "am": f"{float(booking['total_price']):.2f}",
            "cu": "INR",
            "tn": tn_clean,
        }
        if MERCHANT_MC:
            params["mc"] = MERCHANT_MC
            params["tr"] = tr
        query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        app = booking["payment_method"]
        pkg = UPI_APP_PACKAGES.get(app, "")
        pkg_part = f";package={pkg}" if pkg else ""
        payer_upi = str(booking["details"].get("entered_upi", "") or "").strip()
        return {
            "app": app,
            "merchant": booking["provider"],
            "merchant_vpa": MERCHANT_VPA,
            "payer_upi": payer_upi,
            "tr": tr,
            "amount": booking["total_price"],
            "upi_uri": f"upi://pay?{query}",
            "android_intent": f"intent://pay?{query}#Intent;scheme=upi{pkg_part};end",
            "sandbox_url": f"/upi-app.html?ref={urllib.parse.quote(booking['booking_id'])}",
        }

    def get_payment_qr(self, ref: str) -> dict[str, Any]:
        """QR code of the UPI payment request, encoded for universal scanning across GPay, PhonePe, Paytm, and BHIM."""
        import segno  # vendored pure-Python package in vendor/

        booking = self.db.get_booking(ref)
        if not booking or booking["status"] not in ("PENDING_PAYMENT", "AWAITING_UPI_PAYMENT", "PAYMENT_SUBMITTED"):
            raise ValueError("This payment request is not waiting for payment.")
        links = self._upi_links(booking)
        # Include exact amount (am) with no minimum-amount (mam) so UPI apps auto-fill and lock the price.
        # Omit unsigned tr/tn when MERCHANT_MC is not configured to keep the QR compact and P2P/P2M compliant.
        qr_params: dict[str, str] = {
            "pa": MERCHANT_VPA,
            "pn": MERCHANT_NAME,
            "am": f"{float(booking['total_price']):.2f}",
            "cu": "INR",
        }
        if MERCHANT_MC:
            qr_params["mc"] = MERCHANT_MC
            qr_params["tr"] = links["tr"]
        qr_uri = f"upi://pay?{urllib.parse.urlencode(qr_params, quote_via=urllib.parse.quote)}"

        qr_code = segno.make_qr(qr_uri, error="m")
        png_data_uri = qr_code.png_data_uri(scale=8, border=4, dark="#000000", light="#ffffff")
        svg = qr_code.svg_inline(scale=6, border=4, dark="#000000", light="#ffffff")
        self_pay_warning = bool(
            links["payer_upi"] and links["payer_upi"].lower() == MERCHANT_VPA.lower()
        )
        return {
            "png_data_uri": png_data_uri,
            "svg": svg,
            "upi_uri": qr_uri,
            "amount_prefilled_in_qr": True,
            "merchant_vpa": links["merchant_vpa"],
            "payer_upi": links["payer_upi"],
            "self_pay_warning": self_pay_warning,
            "amount": links["amount"],
            "app": links["app"],
        }

    def send_payment_request(self, booking_id: str) -> dict[str, Any]:
        """Approve & Pay: hand the request to the selected UPI app. This does NOT confirm the booking."""
        if not MERCHANT_VPA_CONFIGURED:
            raise ValueError("Payments are not set up yet: the receiving UPI ID is missing. Set TRAVEL_HUB_MERCHANT_VPA and restart the server.")
        existing = self.db.get_booking(booking_id)
        if existing and existing["payment_method"] == "Card":
            raise ValueError("Card payments are verified with an OTP, not a UPI app.")
        booking = self.db.mark_payment_sent(booking_id)
        return {"booking": booking, "upi_app": self._upi_links(booking)}

    def list_payment_notifications(self, upi: str) -> dict[str, Any]:
        """Payment notifications waiting in the UPI app for this UPI ID."""
        if not upi:
            return {"requests": []}
        items = self.db.list_awaiting_for_upi(upi)
        return {
            "requests": [
                {
                    "ref": b["booking_id"],
                    "app": b["payment_method"],
                    "merchant": b["provider"],
                    "amount": b["total_price"],
                    "route": f"{b['from_location']} → {b['to_location']} ({b['travel_date']})",
                    "tr": self._upi_tr(b["booking_id"]),
                    "sent_at": b["details"].get("sent_to_upi_app_at", ""),
                }
                for b in items
            ]
        }

    def get_payment_request(self, ref: str) -> dict[str, Any]:
        """What the payment page needs: amount, payee UPI ID and the links that open the UPI app."""
        booking = self.db.get_booking(ref)
        if not booking:
            raise ValueError("Payment request not found.")
        links = self._upi_links(booking)
        return {
            "status": booking["status"],
            "app": booking["payment_method"],
            "merchant": booking["provider"],
            "merchant_vpa": MERCHANT_VPA,
            "amount": booking["total_price"],
            "tr": links["tr"],
            "upi_uri": links["upi_uri"],
            "android_intent": links["android_intent"],
            "route": f"{booking['from_location']} → {booking['to_location']} ({booking['travel_date']})",
        }

    def _settle_success(self, ref: str, booking: dict[str, Any], amount: str, gateway_txn_id: str) -> dict[str, Any]:
        """Confirm a paid booking. Called only after a verified payment (UPI app, webhook or card OTP)."""
        if booking["status"] == "CONFIRMED":
            return {"booking": booking}
        try:
            paid = round(float(amount), 2)
        except (TypeError, ValueError):
            raise ValueError("Invalid payment amount.")
        expected = round(float(booking["total_price"]), 2)
        if paid != expected:
            raise ValueError(f"Amount mismatch: paid {paid:.2f}, expected {expected:.2f}. Payment not accepted.")
        try:
            confirmed = self.db.confirm_booking_payment(ref, gateway_txn_id or None)
        except ValueError as exc:
            # Money was captured but the seats were taken meanwhile: decline and flag for refund.
            self.db.decline_booking_payment(ref, "inventory_unavailable_refund_required")
            raise ValueError(f"{exc} The payment must be refunded.") from exc
        ticket_email = self._send_ticket_email(confirmed)
        return {"booking": self.db.update_booking_details(ref, {"ticket_email": ticket_email})}

    def submit_utr(self, booking_id: str, utr: str) -> dict[str, Any]:
        """Customer reports the UPI transaction ID (UTR) shown in their UPI app after paying."""
        utr = re.sub(r"\s+", "", str(utr)).upper()
        if not re.match(r"^[A-Z0-9]{10,22}$", utr):
            raise ValueError("Enter the UPI transaction ID (UTR) from your UPI app, usually 12 digits.")
        booking = self.db.get_booking(booking_id)
        if not booking:
            raise ValueError("Booking session not found.")
        if booking["status"] != "AWAITING_UPI_PAYMENT":
            raise ValueError("Tap Approve & Pay first, then pay in your UPI app and enter the transaction ID.")
        if self.db.utr_in_use(utr, booking_id):
            raise ValueError("This transaction ID was already used for another booking.")
        updated = self.db.update_booking_details(booking_id, {
            "utr": utr,
            "utr_submitted_at": datetime.now(timezone.utc).isoformat(),
        }, status="PAYMENT_SUBMITTED")
        return {"booking": updated}

    def list_pending_verification(self) -> dict[str, Any]:
        items = self.db.list_by_status("PAYMENT_SUBMITTED")
        return {"payments": [
            {
                "booking_id": b["booking_id"],
                "amount": b["total_price"],
                "utr": b["details"].get("utr", ""),
                "utr_submitted_at": b["details"].get("utr_submitted_at", ""),
                "customer": b["passenger_name"],
                "contact": b["details"].get("contact", ""),
                "route": f"{b['from_location']} → {b['to_location']} ({b['travel_date']})",
                "provider": b["provider"],
                "payer_upi": b["details"].get("entered_upi", ""),
            }
            for b in items
        ]}

    def admin_verify(self, booking_id: str, amount_received: str) -> dict[str, Any]:
        """Admin has found this payment in the bank account: confirm the ticket if the amount matches."""
        booking = self.db.get_booking(booking_id)
        if not booking:
            raise ValueError("Booking session not found.")
        if booking["status"] != "PAYMENT_SUBMITTED":
            raise ValueError("This booking is not waiting for verification.")
        return self._settle_success(booking_id, booking, amount_received, booking["details"].get("utr", ""))

    def admin_reject(self, booking_id: str) -> dict[str, Any]:
        """Admin could not find the payment: decline the booking. No seats are locked."""
        booking = self.db.get_booking(booking_id)
        if not booking or booking["status"] != "PAYMENT_SUBMITTED":
            raise ValueError("This booking is not waiting for verification.")
        return {"booking": self.db.decline_booking_payment(booking_id, "payment_not_received")}

    def handle_payment_notification(self, ref: str, status: str, amount: str, gateway_txn_id: str = "") -> dict[str, Any]:
        """Settle a UPI payment from the provider (signed webhook or the UPI app's own result).
        Card bookings are never settled here: they need the OTP check."""
        booking = self.db.get_booking(ref)
        if not booking:
            raise ValueError("Payment request not found.")
        status = str(status).upper()
        if status == "SUCCESS":
            if booking["status"] == "CONFIRMED":
                return {"booking": booking}
            if booking["payment_method"] == "Card" or booking["status"] != "AWAITING_UPI_PAYMENT":
                raise ValueError("Payment is not awaiting approval in a UPI app, so it cannot be confirmed.")
            return self._settle_success(ref, booking, amount, gateway_txn_id)
        if status == "FAILED":
            if booking["status"] == "CONFIRMED":
                raise ValueError("Payment is already confirmed for this booking.")
            if booking["status"] in PAYABLE_STATUSES:
                return {"booking": self.db.decline_booking_payment(ref, "failed")}
            return {"booking": booking}
        raise ValueError("Unknown payment status.")

    @staticmethod
    def _generate_otp() -> str:
        return f"{secrets.randbelow(1_000_000):06d}"

    @staticmethod
    def _otp_hash(booking_id: str, otp: str) -> str:
        return hashlib.sha256(f"{booking_id}:{otp}".encode("utf-8")).hexdigest()

    def request_card_otp(self, booking_id: str) -> dict[str, Any]:
        """Card payment step 1: send a one-time password to the cardholder's registered mobile."""
        booking = self.db.get_booking(booking_id)
        if not booking:
            raise ValueError("Booking session not found.")
        if booking["payment_method"] != "Card":
            raise ValueError("OTP verification is only used for card payments.")
        if booking["status"] not in ("PENDING_PAYMENT", "AWAITING_CARD_OTP"):
            raise ValueError("This payment can no longer be verified.")
        otp = self._generate_otp()
        expires = (datetime.now(timezone.utc) + CARD_OTP_TTL).isoformat()
        updated = self.db.update_booking_details(booking_id, {
            "card_otp": {"hash": self._otp_hash(booking_id, otp), "expires_at": expires, "attempts": 0},
        }, status="AWAITING_CARD_OTP")
        last4 = str(updated["details"].get("payment_account_masked", ""))[-4:]
        # Sandbox delivery: the OTP is printed in the server terminal instead of sent by SMS.
        print(f"[SANDBOX CARD OTP] booking {booking_id} card ending {last4}: {otp} (valid 5 minutes)", flush=True)
        return {"booking": updated, "otp_sent_to": f"mobile registered to card ending {last4}",
                "expires_in_seconds": int(CARD_OTP_TTL.total_seconds())}

    def verify_card_otp(self, booking_id: str, otp: str) -> dict[str, Any]:
        """Card payment step 2: check the OTP, then settle the exact booking amount."""
        booking = self.db.get_booking(booking_id)
        if not booking:
            raise ValueError("Booking session not found.")
        if booking["payment_method"] != "Card" or booking["status"] != "AWAITING_CARD_OTP":
            raise ValueError("No OTP is pending for this booking. Request a new OTP.")
        rec = dict(booking["details"].get("card_otp") or {})
        if not rec:
            raise ValueError("No OTP is pending for this booking. Request a new OTP.")
        if datetime.now(timezone.utc) > datetime.fromisoformat(rec["expires_at"]):
            raise ValueError("The OTP has expired. Request a new OTP.")
        if not hmac.compare_digest(rec["hash"], self._otp_hash(booking_id, str(otp).strip())):
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            if rec["attempts"] >= CARD_OTP_MAX_ATTEMPTS:
                self.db.update_booking_details(booking_id, {"card_otp": rec})
                self.db.decline_booking_payment(booking_id, "otp_attempts_exceeded")
                raise ValueError("Too many incorrect OTP attempts. The payment was declined and no ticket was booked.")
            self.db.update_booking_details(booking_id, {"card_otp": rec})
            left = CARD_OTP_MAX_ATTEMPTS - rec["attempts"]
            raise ValueError(f"Incorrect OTP. {left} attempt{'s' if left != 1 else ''} left.")
        self.db.update_booking_details(booking_id, {"card_otp": {}})
        return self._settle_success(
            booking_id, booking, f"{float(booking['total_price']):.2f}", f"CARD{uuid.uuid4().hex[:12].upper()}"
        )

    @staticmethod
    def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
        expected = hmac.new(PAYMENT_WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature or "")

    def sandbox_pay(self, ref: str) -> dict[str, Any]:
        """The UPI app screen's Pay button: pays exactly the booking amount through the same settlement path."""
        booking = self.db.get_booking(ref)
        if not booking:
            raise ValueError("Payment request not found.")
        return self.handle_payment_notification(
            ref, "SUCCESS", f"{float(booking['total_price']):.2f}", f"SBX{uuid.uuid4().hex[:12].upper()}"
        )

    def sandbox_decline(self, ref: str) -> dict[str, Any]:
        """The UPI app screen's Decline button."""
        return self.handle_payment_notification(ref, "FAILED", "0", "")

    def decline_booking_payment(self, booking_id: str, reason: str = "declined") -> dict[str, Any]:
        """Decline (or cancel) a pending payment request. The ticket is never booked."""
        booking = self.db.decline_booking_payment(booking_id, reason)
        return {"booking": booking}

    def create_validated_booking(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate payment method, cross-site inventory, and create a confirmed booking."""
        clean_payload = self._prepare_booking_payload(payload)
        booking = self.db.create_booking(clean_payload)
        ticket_email = self._send_ticket_email(booking)
        return self.db.update_booking_details(booking["booking_id"], {"ticket_email": ticket_email})

    @staticmethod
    def _mask_payment(method: str, account: str) -> str:
        if method == "Card":
            digits = re.sub(r"\D", "", account)
            return f"Card **** {digits[-4:]}"
        parts = account.split("@", 1)
        head = parts[0]
        masked_head = (head[:2] + "***") if len(head) > 2 else "***"
        return f"{masked_head}@{parts[1]}" if len(parts) == 2 else masked_head

    @staticmethod
    def _format_irctc_output(
        f_rec: dict[str, str],
        t_rec: dict[str, str],
        travel_date: str,
        quota: str,
        trains: list[dict[str, Any]],
    ) -> str:
        lines = [
            "==========================================================================",
            "  IRCTC NEXT GENERATION eTICKETING SYSTEM - TRAIN SEARCH OUTPUT",
            f"  Route: {f_rec['station_code']} ({f_rec['station_name']}) -> {t_rec['station_code']} ({t_rec['station_name']})",
            f"  Journey Date: {travel_date}   |   Quota: {quota}   |   Trains Found: {len(trains)}",
            "==========================================================================",
        ]
        for trn in trains:
            runs = " ".join(trn["runs_on"])
            lines.append(
                f"{trn['train_number']} | {trn['train_name']} [{trn['train_type']}] | Runs: {runs}"
            )
            lines.append(
                f"   Dep: {trn['departure']} ({trn['from_code']})  --[{trn['duration']} | {trn['distance_km']} km]-->  "
                f"Arr: {trn['arrival']} ({trn['to_code']})"
            )
            cls_str = " | ".join(
                f"{c['code']}: INR {c['total_fare']} ({c['status']})" for c in trn["classes"]
            )
            lines.append(f"   Classes & Fares: {cls_str}")
            lines.append("--------------------------------------------------------------------------")
        return "\n".join(lines)

    def _fetch_external_buses(self, from_city: str, to_city: str, travel_date: str) -> list[dict[str, Any]] | None:
        if not self.external_api.enabled:
            return None

        feeds = [
            ("All", self.external_api.bus_api_url, self.external_api.bus_api_key),
            ("RedBus", self.external_api.redbus_api_url, self.external_api.redbus_api_key),
            ("Zingbus", self.external_api.zingbus_api_url, self.external_api.zingbus_api_key),
            ("AbhiBus", self.external_api.abhibus_api_url, self.external_api.abhibus_api_key),
        ]
        merged_by_id: dict[str, dict[str, Any]] = {}
        any_configured = False
        for source_platform, url, key in feeds:
            if not (url and key):
                continue
            any_configured = True
            items = self._call_external_json(url, key, {"from": from_city, "to": to_city, "date": travel_date})
            if not items:
                continue
            for item in items:
                bid = str(item.get("id") or f"{item.get('operator', '')}:{item.get('departure', '')}")
                if bid not in merged_by_id:
                    merged_by_id[bid] = dict(item)
                else:
                    existing = merged_by_id[bid]
                    merged_booked = set(existing.get("booked_seats") or []) | set(item.get("booked_seats") or [])
                    existing["booked_seats"] = sorted(merged_booked)
                    if source_platform != "All":
                        listed = list(dict.fromkeys([*(existing.get("listed_platforms") or []), source_platform]))
                        existing["listed_platforms"] = listed
                        if isinstance(item.get("platform_prices"), dict):
                            existing.setdefault("platform_prices", {}).update(item["platform_prices"])

        if not any_configured:
            return None
        return list(merged_by_id.values()) if merged_by_id else None

    def _fetch_external_flights(self, from_city: str, to_city: str, travel_date: str) -> list[dict[str, Any]] | None:
        if not (self.external_api.enabled and self.external_api.flight_api_url and self.external_api.flight_api_key):
            return None
        return self._call_external_json(
            self.external_api.flight_api_url,
            self.external_api.flight_api_key,
            {"from": from_city, "to": to_city, "date": travel_date},
        )

    def _fetch_external_trains(self, from_code: str, to_code: str, travel_date: str) -> list[dict[str, Any]] | None:
        if not (self.external_api.enabled and self.external_api.train_api_url and self.external_api.train_api_key):
            return None
        return self._call_external_json(
            self.external_api.train_api_url,
            self.external_api.train_api_key,
            {"from": from_code, "to": to_code, "date": travel_date},
        )

    @staticmethod
    def _call_external_json(url: str, api_key: str, params: dict[str, str]) -> list[dict[str, Any]] | None:
        """Optional authorized API caller; returns None on error to allow local fallback."""
        try:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            req = urllib.request.Request(
                f"{url}{sep}{query}",
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, list) else data.get("results")
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            return None

    # ==================== USER AUTH, CREATE ACCOUNT & FORGOT PASSWORD OTP ====================

    @staticmethod
    def _normalize_phone(phone: str) -> str:
        digits = re.sub(r"\D", "", str(phone or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if not re.match(r"^\d{10}$", digits):
            raise ValueError("Enter a valid 10-digit mobile number.")
        return digits

    @staticmethod
    def _normalize_email(email: str) -> str:
        cleaned = str(email or "").strip().lower()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cleaned):
            raise ValueError("Enter a valid email address.")
        return cleaned

    @staticmethod
    def _hash_password(password: str) -> str:
        salt = secrets.token_hex(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        return f"{salt}${dk}"

    @staticmethod
    def _verify_password(password: str, stored_hash: str) -> bool:
        if "$" not in stored_hash:
            return False
        salt, expected_hex = stored_hash.split("$", 1)
        actual_hex = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
        return hmac.compare_digest(actual_hex, expected_hex)

    def _issue_session(self, user: dict[str, Any]) -> dict[str, Any]:
        expires_at = (datetime.now(timezone.utc) + SESSION_TTL).isoformat()
        token = self.db.create_session(user["user_id"], expires_at)
        return {"user": user, "token": token}

    def get_role_info(self) -> dict[str, Any]:
        """Shown on the Create Account form: whether a manager exists yet (the first manager is created there)."""
        return {
            "has_manager": self.db.first_manager_id() is not None,
            "roles": [{"value": r, "label": ROLE_LABELS[r]} for r in ACCOUNT_ROLES],
        }

    def register_user(self, full_name: str, phone: str, email: str, password: str, role: str = ROLE_CUSTOMER) -> dict[str, Any]:
        name = re.sub(r"\s+", " ", str(full_name or "")).strip()
        if len(name) < 2:
            raise ValueError("Enter your full name (at least 2 characters).")
        norm_phone = self._normalize_phone(phone)
        norm_email = self._normalize_email(email)
        raw_pass = str(password or "")
        if len(raw_pass) < 6:
            raise ValueError("Password must be at least 6 characters long.")
        role_clean = str(role or ROLE_CUSTOMER).strip().lower()
        if role_clean not in ACCOUNT_ROLES:
            raise ValueError("Choose Customer, Staff or Manager as the account type.")
        pwd_hash = self._hash_password(raw_pass)

        first_manager = role_clean == ROLE_MANAGER and self.db.first_manager_id() is None
        if role_clean == ROLE_STAFF:
            status, approved_by = STATUS_PENDING, ""
        elif role_clean == ROLE_MANAGER:
            status, approved_by = STATUS_ACTIVE, "SELF-REGISTERED"
        else:
            status, approved_by = STATUS_ACTIVE, ""

        user = self.db.create_user(name, norm_phone, norm_email, pwd_hash,
                                   role=role_clean, status=status, approved_by=approved_by)
        self._send_account_email(user, first_manager)

        if status == STATUS_PENDING:
            self._notify_managers_of_staff(user)
            return {
                "pending_approval": True,
                "is_first_manager": False,
                "user": user,
                "message": "Staff account created. A manager must approve it before you can log in. We have emailed you the details.",
            }
        if first_manager:
            message = "Manager account created. You are the first manager of INPAND Bus."
        elif role_clean == ROLE_MANAGER:
            message = "Manager account created and active."
        else:
            message = "Account created. Welcome to INPAND Bus!"
        session = self._issue_session(user)
        return {**session, "pending_approval": False, "is_first_manager": first_manager, "message": message}

    def login_user(self, identifier: str, password: str) -> dict[str, Any]:
        ident = str(identifier or "").strip()
        raw_pass = str(password or "")
        if not ident:
            raise ValueError("Enter your registered phone number or email.")
        if not raw_pass:
            raise ValueError("Enter your password.")
        user_with_secret = self.db.get_user_by_identifier(ident, include_secret=True)
        if not user_with_secret or not self._verify_password(raw_pass, user_with_secret["password_hash"]):
            raise ValueError("Invalid phone/email or password.")
        if user_with_secret["status"] == STATUS_PENDING:
            raise ValueError("Your staff account is waiting for manager approval. You can log in once a manager approves it.")
        if user_with_secret["status"] == STATUS_REJECTED:
            raise ValueError("Your staff account request was not approved. Please contact a manager.")
        safe_user = {k: v for k, v in user_with_secret.items() if k != "password_hash"}
        return self._issue_session(safe_user)

    def get_current_user(self, token: str) -> dict[str, Any] | None:
        user = self.db.get_user_by_session(token)
        # A session stops working as soon as the account is not active (e.g. a staff account is rejected).
        if user and user.get("status") != STATUS_ACTIVE:
            return None
        return user

    # ---------- Manager panel: staff approvals ----------

    def _require_manager(self, token: str) -> dict[str, Any]:
        user = self.get_current_user(token)
        if not user:
            raise AuthError("Log in with a manager account to open the Manager Panel.", 401)
        if user["role"] != ROLE_MANAGER:
            raise AuthError("Only manager accounts can approve staff.", 403)
        return user

    def list_accounts_for_manager(self, token: str) -> dict[str, Any]:
        self._require_manager(token)
        first_id = self.db.first_manager_id()
        accounts = []
        for acc in self.db.list_accounts_for_manager():
            item = dict(acc)
            item["is_first_manager"] = acc["user_id"] == first_id
            accounts.append(item)
        pending = sum(1 for a in accounts if a["role"] == ROLE_STAFF and a["status"] == STATUS_PENDING)
        return {"accounts": accounts, "pending_count": pending}

    def decide_staff_account(self, token: str, user_id: str, decision: str) -> dict[str, Any]:
        manager = self._require_manager(token)
        choice = str(decision or "").strip().lower()
        if choice not in ("approve", "reject"):
            raise ValueError("Decision must be 'approve' or 'reject'.")
        target = self.db.get_user_by_id(str(user_id or ""))
        if not target:
            raise ValueError("Account not found.")
        if target["role"] != ROLE_STAFF:
            raise ValueError("Only staff accounts need manager approval.")
        if target["status"] != STATUS_PENDING:
            raise ValueError("This staff account is not waiting for approval.")
        approved = choice == "approve"
        updated = self.db.update_user_approval(
            target["user_id"],
            STATUS_ACTIVE if approved else STATUS_REJECTED,
            f"{manager['full_name']} ({manager['user_id']})",
        )
        if approved:
            subject = "INPAND Bus — Your staff account is approved"
            body = (
                f"Hi {updated['full_name']},\n\n"
                "Your staff account has been approved. You can now log in with your mobile number or email.\n"
            )
        else:
            subject = "INPAND Bus — Staff account not approved"
            body = (
                f"Hi {updated['full_name']},\n\n"
                "Your staff account request was not approved. Please contact a manager for details.\n"
            )
        self._notify(updated["email"], subject, body)
        return {"account": updated}

    def logout_user(self, token: str) -> None:
        self.db.delete_session(token)

    def lookup_registered_email_by_phone(self, phone: str) -> dict[str, Any]:
        norm_phone = self._normalize_phone(phone)
        user = self.db.get_user_by_phone(norm_phone)
        if not user:
            return {"found": False, "phone": norm_phone, "email": "", "full_name": ""}
        return {
            "found": True,
            "phone": norm_phone,
            "email": user["email"],
            "full_name": user["full_name"],
        }

    def _smtp_send(self, to_email: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.smtp.from_email or self.smtp.user
        msg["To"] = to_email
        msg.set_content(body)
        if self.smtp.port == 465 and not self.smtp.use_tls:
            with smtplib.SMTP_SSL(self.smtp.host, self.smtp.port, timeout=10) as server:
                server.login(self.smtp.user, self.smtp.password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(self.smtp.host, self.smtp.port, timeout=10) as server:
                if self.smtp.use_tls:
                    server.starttls()
                server.login(self.smtp.user, self.smtp.password)
                server.send_message(msg)

    def _deliver_otp_email(self, to_email: str, full_name: str, phone: str, otp: str) -> tuple[str, str]:
        """Send password reset OTP via configured SMTP, or fall back to local demo delivery.

        OTP mails are deliberately NOT kept in the outbox table, so a code never sits in the database."""
        subject = "INPAND Bus — Password Reset OTP"
        body = (
            f"Hi {full_name},\n\n"
            f"Your OTP to reset the INPAND Bus password for phone number {phone} is:\n\n"
            f"    {otp}\n\n"
            f"This OTP is valid for 10 minutes. Do not share it with anyone.\n"
        )
        if self.smtp.is_configured:
            self._smtp_send(to_email, subject, body)
            return "smtp", f"OTP sent to registered email {to_email}."
        print(f"[INPAND BUS OTP] To: {to_email} (Phone: {phone}) -> OTP: {otp} (valid 10 minutes)", flush=True)
        return "local_demo", f"OTP generated for {to_email} (SMTP not configured locally — demo OTP shown below)."

    def _deliver_email(self, to_email: str, subject: str, body: str) -> str:
        """Send an account or ticket email over SMTP when configured, otherwise print it. Every mail is kept in the outbox."""
        if self.smtp.is_configured:
            self._smtp_send(to_email, subject, body)
            mode = "smtp"
        else:
            print(f"[INPAND BUS MAIL] To: {to_email}\nSubject: {subject}\n{body}", flush=True)
            mode = "local_demo"
        self.db.record_email(to_email, subject, body, mode)
        return mode

    def _notify(self, to_email: str, subject: str, body: str) -> str:
        """Best-effort mail. A failed send never undoes the account or booking it describes."""
        try:
            return self._deliver_email(to_email, subject, body)
        except Exception as exc:  # network / SMTP errors
            print(f"[INPAND BUS MAIL] Could not send '{subject}' to {to_email}: {exc}", flush=True)
            self.db.record_email(to_email, subject, body, "failed")
            return "failed"

    def _send_account_email(self, user: dict[str, Any], first_manager: bool) -> str:
        pending = user["status"] == STATUS_PENDING
        status_text = "Waiting for manager approval (you cannot log in until it is approved)" if pending else "Active"
        lines = [
            f"Hi {user['full_name']},",
            "",
            "Your INPAND Bus account has been created.",
            "",
            f"{'Account ID':<16}: {user['user_id']}",
            f"{'Full name':<16}: {user['full_name']}",
            f"{'Mobile number':<16}: {user['phone']}",
            f"{'Email':<16}: {user['email']}",
            f"{'Account type':<16}: {ROLE_LABELS[user['role']]}",
            f"{'Account status':<16}: {status_text}",
            f"{'Created on':<16}: {user['created_at']}",
            "",
        ]
        if first_manager:
            lines.append("You are the first manager of INPAND Bus. Your account is active. Approve staff accounts from the Manager Panel.")
        elif pending:
            lines.append("A manager has been asked to approve your staff account. We will email you when it is approved.")
        elif user["role"] == ROLE_MANAGER:
            lines.append("Your manager account is active. Approve staff accounts from the Manager Panel.")
        else:
            lines.append("You can log in now and book bus, flight and train tickets. Ticket details are emailed after each booking.")
        lines += ["", "For your security, your password is not included in this email."]
        return self._notify(user["email"], "INPAND Bus — Account created", "\n".join(lines))

    def _notify_managers_of_staff(self, staff: dict[str, Any]) -> None:
        subject = "INPAND Bus — New staff account waiting for approval"
        body = (
            f"{staff['full_name']} ({staff['phone']}, {staff['email']}) created a staff account.\n\n"
            f"Open the Manager Panel on the website to approve or reject it.\n"
            f"Account ID: {staff['user_id']}\n"
        )
        for manager in self.db.list_users_by_role_status(ROLE_MANAGER, STATUS_ACTIVE):
            self._notify(manager["email"], subject, body)

    @staticmethod
    def _ticket_email_body(booking: dict[str, Any]) -> str:
        d = booking.get("details") or {}
        bus = d.get("bus") if isinstance(d.get("bus"), dict) else {}
        route = f"{booking['from_location']} -> {booking['to_location']}"
        rows: list[tuple[str, str]] = [
            ("PNR / Ticket ID", str(booking["pnr"])),
            ("Booking ID", str(booking["booking_id"])),
            ("Service", f"{str(booking['mode']).upper()} via {booking['provider']}"),
        ]
        if booking["mode"] == "bus" and bus:
            seats = bus.get("selected_seat_labels") or bus.get("selected_seats") or []
            rows += [
                ("Operator", f"{bus.get('operator', '')} ({bus.get('bus_type', '')})".strip()),
                ("Route", route),
                ("Travel date", str(booking["travel_date"])),
                ("Departure", str(bus.get("departure", ""))),
                ("Arrival", str(bus.get("arrival", ""))),
                ("Seats", ", ".join(str(x) for x in seats)),
                ("Boarding point", str(bus.get("boarding_point", ""))),
                ("Dropping point", str(bus.get("dropping_point", ""))),
            ]
        else:
            rows += [("Route", route), ("Travel date", str(booking["travel_date"]))]
        rows += [
            ("Passengers", str(booking["passenger_count"])),
            ("Amount paid", f"INR {booking['total_price']}"),
            ("Payment method", str(booking["payment_method"])),
            ("Payment reference", str(d.get("utr") or booking.get("payment_ref") or "")),
            ("Paid from", str(d.get("entered_upi") or d.get("payment_account_masked") or "")),
        ]
        width = max(len(k) for k, _ in rows)
        lines = [f"Hi {booking['passenger_name']},", "", "Your ticket is confirmed. Booking details:", ""]
        lines += [f"{k:<{width}} : {v}" for k, v in rows]
        lines += [
            "",
            "Carry your PNR (or this email) when you travel.",
            "Tickets are not refunded automatically.",
            "",
            "Thank you for booking with INPAND Bus.",
        ]
        return "\n".join(lines)

    def _ticket_recipients(self, booking: dict[str, Any]) -> list[str]:
        """Account email of the logged-in customer, plus the contact email typed in the booking form."""
        emails: list[str] = []
        account_id = str(booking["details"].get("account_user_id") or "")
        if account_id:
            account = self.db.get_user_by_id(account_id)
            if account and account.get("email"):
                emails.append(account["email"])
        contact = str(booking["details"].get("contact", "")).strip().lower()
        if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", contact):
            emails.append(contact)
        return list(dict.fromkeys(emails))

    def _send_ticket_email(self, booking: dict[str, Any]) -> dict[str, Any]:
        """Email the full ticket details once a booking is confirmed. Returns a record stored on the booking."""
        sent_at = datetime.now(timezone.utc).isoformat()
        recipients = self._ticket_recipients(booking)
        if not recipients:
            return {"to": [], "mode": "skipped", "sent_at": sent_at}
        subject = f"INPAND Bus — Ticket confirmed (PNR {booking['pnr']})"
        body = self._ticket_email_body(booking)
        modes = [self._notify(addr, subject, body) for addr in recipients]
        return {"to": recipients, "mode": "failed" if "failed" in modes else modes[0], "sent_at": sent_at}

    def send_forgot_password_otp(self, phone: str) -> dict[str, Any]:
        norm_phone = self._normalize_phone(phone)
        user = self.db.get_user_by_phone(norm_phone)
        if not user:
            raise ValueError("No account found for this phone number. Create a new account first.")
        otp = self._generate_otp()
        otp_hash = self._otp_hash(f"reset:{norm_phone}", otp)
        expires_at = (datetime.now(timezone.utc) + AUTH_OTP_TTL).isoformat()
        self.db.save_password_otp(norm_phone, user["email"], otp_hash, expires_at)
        try:
            delivery_mode, detail_msg = self._deliver_otp_email(user["email"], user["full_name"], norm_phone, otp)
        except Exception as exc:
            raise ValueError(f"Could not send OTP email to {user['email']}: {exc}") from exc
        resp: dict[str, Any] = {
            "sent": True,
            "phone": norm_phone,
            "email": user["email"],
            "delivery_mode": delivery_mode,
            "message": detail_msg,
            "expires_in_seconds": int(AUTH_OTP_TTL.total_seconds()),
        }
        if delivery_mode == "local_demo":
            resp["demo_otp"] = otp
        return resp

    def reset_password_with_otp(self, phone: str, otp: str, new_password: str) -> dict[str, Any]:
        norm_phone = self._normalize_phone(phone)
        clean_otp = re.sub(r"\s+", "", str(otp or ""))
        if not re.match(r"^\d{6}$", clean_otp):
            raise ValueError("Enter the 6-digit OTP sent to your registered email.")
        raw_pass = str(new_password or "")
        if len(raw_pass) < 6:
            raise ValueError("New password must be at least 6 characters long.")
        rec = self.db.get_password_otp(norm_phone)
        if not rec:
            raise ValueError("No active OTP request found for this phone number. Request a new OTP.")
        if datetime.now(timezone.utc) > datetime.fromisoformat(rec["expires_at"]):
            self.db.delete_password_otp(norm_phone)
            raise ValueError("This OTP has expired. Please request a new OTP.")
        expected = rec["otp_hash"]
        actual = self._otp_hash(f"reset:{norm_phone}", clean_otp)
        if not hmac.compare_digest(expected, actual):
            attempts = self.db.increment_otp_attempts(norm_phone)
            if attempts >= AUTH_OTP_MAX_ATTEMPTS:
                self.db.delete_password_otp(norm_phone)
                raise ValueError("Too many wrong OTP attempts. Please request a new OTP.")
            left = AUTH_OTP_MAX_ATTEMPTS - attempts
            raise ValueError(f"Incorrect OTP. {left} attempt{'s' if left != 1 else ''} remaining.")
        pwd_hash = self._hash_password(raw_pass)
        user = self.db.update_user_password(norm_phone, pwd_hash)
        self.db.delete_password_otp(norm_phone)
        session = self._issue_session(user)
        return {"reset": True, "email": user["email"], **session}

"""Unit and HTTP integration tests for the Travel Booking & Comparison Hub."""

from __future__ import annotations

import os
os.environ.setdefault("TRAVEL_HUB_MERCHANT_VPA", "merchant@okicici")
import hashlib
import hmac
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from config import AppConfig
from database import TravelDatabase
from providers.travel_service import PAYMENT_WEBHOOK_SECRET, TravelService
from server import create_server, terminal_link


class TerminalLinkTests(unittest.TestCase):
    def test_terminal_link_is_clickable_in_interactive_terminal(self) -> None:
        with patch("server.sys.stdout") as stdout:
            stdout.isatty.return_value = True
            self.assertEqual(
                terminal_link("http://127.0.0.1:8080"),
                "\x1b]8;;http://127.0.0.1:8080\x1b\\http://127.0.0.1:8080\x1b]8;;\x1b\\",
            )

    def test_terminal_link_stays_plain_when_output_is_redirected(self) -> None:
        with patch("server.sys.stdout") as stdout:
            stdout.isatty.return_value = False
            self.assertEqual(terminal_link("http://127.0.0.1:8080"), "http://127.0.0.1:8080")


class TravelServiceTests(unittest.TestCase):
    """Tests bus Lower/Upper decks, cross-site inventory sync, payments, flights, and IRCTC trains."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_travel.db"
        self.db = TravelDatabase(self.db_path)
        self.service = TravelService(self.db)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_bus_lower_and_upper_seats_and_price_comparison(self) -> None:
        res = self.service.search_buses("Bangalore", "Chennai", "2026-12-10", platform="All")
        self.assertGreaterEqual(res["count"], 3)
        sleeper_bus = next(b for b in res["buses"] if "Sleeper" in b["bus_type"] and "Semi-Sleeper" not in b["bus_type"])

        seat_info = self.service.get_bus_seats(sleeper_bus["id"], "Bangalore", "Chennai", "2026-12-10")
        seat_map = seat_info["seat_map"]
        self.assertTrue(seat_map["has_upper_deck"])
        self.assertEqual(len(seat_map["lower_seats"]), 18)
        self.assertEqual(len(seat_map["upper_seats"]), 18)
        self.assertIn("ladies_seats", seat_map)
        self.assertGreater(seat_map["redbus_seat_price"], 0)
        self.assertEqual(
            seat_map["lower_available_count"] + seat_map["upper_available_count"],
            seat_map["seats_available"],
        )

        booked = set(seat_map["booked_seats"])
        avail_lower = next(s for s in seat_map["lower_seats"] if s not in booked)
        avail_upper = next(s for s in seat_map["upper_seats"] if s not in booked)

        comp = self.service.compare_bus_prices(
            bus_id=sleeper_bus["id"],
            from_city="Bangalore",
            to_city="Chennai",
            travel_date="2026-12-10",
            selected_seats=[avail_lower, avail_upper],
        )
        self.assertTrue(comp["confirmed"])
        self.assertEqual(comp["bus"]["seat_count"], 2)
        self.assertEqual(
            comp["bus"]["selected_seat_labels"],
            [f"{avail_lower} (Lower)", f"{avail_upper} (Upper)"],
        )
        platforms = {c["platform"] for c in comp["platform_comparisons"]}
        self.assertEqual(platforms, {"RedBus", "AbhiBus", "Zingbus"})

    def test_booking_locks_seats_across_redbus_abhibus_and_zingbus(self) -> None:
        res = self.service.search_buses("Bangalore", "Chennai", "2026-12-12", platform="RedBus")
        bus = res["buses"][0]
        seat_info = self.service.get_bus_seats(bus["id"], "Bangalore", "Chennai", "2026-12-12")["seat_map"]
        booked = set(seat_info["booked_seats"])
        target_seat = next(s for s in seat_info["lower_seats"] if s not in booked)
        before_avail = bus["seats_available"]

        booking = self.service.create_validated_booking({
            "mode": "bus",
            "provider": "RedBus",
            "from_location": "Bangalore",
            "to_location": "Chennai",
            "travel_date": "2026-12-12",
            "passenger_name": "Arjun Kumar",
            "passenger_count": 1,
            "total_price": next(
                c["grand_total"]
                for c in self.service.compare_bus_prices(bus["id"], "Bangalore", "Chennai", "2026-12-12", [target_seat])["platform_comparisons"]
                if c["platform"] == "RedBus"
            ),
            "payment_method": "GPay",
            "payment_account": "arjun@okicici",
            "details": {"bus": {"id": bus["id"], "selected_seats": [target_seat]}},
        })
        self.assertEqual(booking["payment_method"], "GPay")
        self.assertEqual(booking["synced_sites"], ["RedBus", "AbhiBus", "Zingbus"])

        # Now check Zingbus & AbhiBus search: seat is locked and seats_available decremented
        zing = self.service.search_buses("Bangalore", "Chennai", "2026-12-12", platform="Zingbus")
        same_bus = next(b for b in zing["buses"] if b["id"] == bus["id"])
        self.assertEqual(same_bus["seats_available"], before_avail - 1)
        self.assertIn(target_seat, same_bus["booked_seats"])

        # Attempting to book the same seat on AbhiBus must fail
        with self.assertRaises(ValueError):
            self.service.create_validated_booking({
                "mode": "bus",
                "provider": "AbhiBus",
                "from_location": "Bangalore",
                "to_location": "Chennai",
                "travel_date": "2026-12-12",
                "passenger_name": "Another User",
                "passenger_count": 1,
                "total_price": bus["platform_prices"]["AbhiBus"]["final_price"],
                "payment_method": "PhonePe",
                "payment_account": "9876543210@ybl",
                "details": {"bus": {"id": bus["id"], "selected_seats": [target_seat]}},
            })

    def test_flight_booking_updates_seats_across_portals(self) -> None:
        res = self.service.search_flights("Bangalore", "Delhi", "2026-12-10", cabin="Economy", passengers=2)
        airlines = {f["airline"] for f in res["flights"]}
        self.assertIn("AirAsia", airlines)
        self.assertIn("Air India", airlines)
        flt = res["flights"][0]
        self.assertEqual(
            flt["listed_portals"],
            ["Airline Direct", "MakeMyTrip", "Goibibo", "Cleartrip", "EaseMyTrip"],
        )
        before_left = flt["seats_left"]

        booking = self.service.create_validated_booking({
            "mode": "flight",
            "provider": f"{flt['airline']} ({flt['flight_number']})",
            "from_location": "Bangalore (BLR)",
            "to_location": "Delhi (DEL)",
            "travel_date": "2026-12-10",
            "passenger_name": "Priya Nair",
            "passenger_count": 2,
            "total_price": flt["total_fare"],
            "payment_method": "GPay",
            "payment_account": "traveller@okaxis",
            "details": flt,
        })
        self.assertTrue(booking["pnr"].startswith("FLT-"))
        self.assertEqual(booking["payment_method"], "GPay")
        self.assertEqual(
            booking["synced_sites"],
            ["Airline Direct", "MakeMyTrip", "Goibibo", "Cleartrip", "EaseMyTrip"],
        )

        res_after = self.service.search_flights("Bangalore", "Delhi", "2026-12-10", cabin="Economy", passengers=2)
        flt_after = next(f for f in res_after["flights"] if f["id"] == flt["id"])
        self.assertEqual(flt_after["seats_left"], before_left - 2)

    def test_train_search_and_booking_updates_irctc_availability(self) -> None:
        general = self.service.search_trains("SBC", "MAS", "2026-12-10", quota="GENERAL")
        tatkal = self.service.search_trains("SBC", "MAS", "2026-12-10", quota="TATKAL")
        self.assertEqual(general["portal"], "IRCTC Next Generation eTicketing System")
        self.assertIn("IRCTC NEXT GENERATION eTICKETING SYSTEM", general["irctc_output_text"])

        trn = general["trains"][0]
        cls = trn["classes"][0]
        self.assertTrue(cls["status"].startswith("AVAILABLE-"))
        before_num = int(cls["status"].split("-")[1])

        booking = self.service.create_validated_booking({
            "mode": "train",
            "provider": f"IRCTC ({trn['train_number']} {trn['train_name']})",
            "from_location": "KSR BENGALURU (SBC)",
            "to_location": "MGR CHENNAI CTL (MAS)",
            "travel_date": "2026-12-10",
            "passenger_name": "Rahul Verma",
            "passenger_count": 1,
            "total_price": cls["total_fare"],
            "payment_method": "BHIM",
            "payment_account": "rahul@upi",
            "details": {"train_number": trn["train_number"], "class": cls, "quota": "GENERAL"},
        })
        self.assertTrue(booking["pnr"].startswith("IRCTC-"))

        general_after = self.service.search_trains("SBC", "MAS", "2026-12-10", quota="GENERAL")
        cls_after = general_after["trains"][0]["classes"][0]
        after_num = int(cls_after["status"].split("-")[1])
        self.assertEqual(after_num, before_num - 1)
        self.assertGreater(tatkal["trains"][0]["classes"][0]["total_fare"], cls["total_fare"])

    def test_declined_payment_cannot_be_confirmed_later(self) -> None:
        created = self.service.initiate_booking({
            "mode": "flight",
            "provider": "IndiGo",
            "from_location": "BLR",
            "to_location": "DEL",
            "travel_date": "2026-12-10",
            "passenger_name": "Test",
            "passenger_count": 1,
            "total_price": 5000,
            "payment_method": "GPay",
            "payment_account": "tester@okicici",
            "details": {"id": "FLT-TEST"},
        })
        booking_id = created["booking"]["booking_id"]
        declined = self.service.decline_booking_payment(booking_id, "cancelled")
        self.assertEqual(declined["booking"]["status"], "PAYMENT_DECLINED")
        self.assertEqual(declined["booking"]["details"]["decline_reason"], "cancelled")
        with self.assertRaises(ValueError):
            self.service.handle_payment_notification(booking_id, "SUCCESS", "5000.00", "TXN-T")

    def test_payment_validation_rejects_invalid_payment(self) -> None:
        with self.assertRaises(ValueError):
            self.service.create_validated_booking({
                "mode": "flight",
                "provider": "IndiGo",
                "from_location": "BLR",
                "to_location": "DEL",
                "travel_date": "2026-12-10",
                "passenger_name": "Test",
                "passenger_count": 1,
                "total_price": 5000,
                "payment_method": "Paytm",
                "payment_account": "invalid_upi_without_at",
                "details": {},
            })


class CardAndSeatFareTests(unittest.TestCase):
    """Per-seat fares, server-side totals, card validation and card OTP."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db = TravelDatabase(Path(self.tmp_dir.name) / "card_test.db")
        self.service = TravelService(self.db)
        self.date = "2026-12-18"
        self.bus = self.service.search_buses("Bangalore", "Chennai", self.date, "All")["buses"][0]
        self.seat_map = self.service.get_bus_seats(self.bus["id"], "Bangalore", "Chennai", self.date)["seat_map"]

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _free_lower_seat(self) -> str:
        return next(s for s in self.seat_map["lower_seats"] if s not in self.seat_map["booked_seats"])

    def _bus_payload(self, method: str, upi_or_card: str, total: int | None = None, seat: str | None = None, **extra) -> dict:
        seat = seat or self._free_lower_seat()
        comp = self.service.compare_bus_prices(self.bus["id"], "Bangalore", "Chennai", self.date, [seat])
        payload = {
            "mode": "bus", "provider": comp["cheapest_platform"], "from_location": "Bangalore",
            "to_location": "Chennai", "travel_date": self.date, "passenger_name": "Test", "passenger_count": 1,
            "total_price": comp["platform_comparisons"][0]["grand_total"] if total is None else total,
            "payment_method": method, "payment_account": upi_or_card, "details": {"bus": comp["bus"]},
        }
        payload.update(extra)
        return payload

    def test_lower_berth_seats_cost_more_and_totals_add_up(self) -> None:
        fares = self.seat_map["seat_fares"]
        if self.seat_map["has_upper_deck"]:
            self.assertGreater(fares["L1"], fares["U1"])
        comp = self.service.compare_bus_prices(self.bus["id"], "Bangalore", "Chennai", self.date, ["L1", "L2"])
        redbus = next(c for c in comp["platform_comparisons"] if c["platform"] == "RedBus")
        self.assertEqual(redbus["grand_total"], sum(x["fare"] for x in redbus["seat_fares"]))

    def test_external_booked_seats_merge_across_platforms(self) -> None:
        bus = dict(self.service.search_buses("Bangalore", "Chennai", "2028-01-07", "All")["buses"][0])
        bus["booked_seats"] = ["L1", "U2"]
        bus["booked_seats_by_platform"] = {"Zingbus": ["L4"], "AbhiBus": ["U5"]}
        seat_map = self.service.build_bus_seat_map(bus, "2028-01-07")
        for seat in ("L1", "L4", "U2", "U5"):
            self.assertIn(seat, seat_map["booked_seats"])

    def test_selected_date_updates_buses_trains_and_flights(self) -> None:
        bus = self.service.search_buses("Bangalore", "Chennai", "2026-12-10", "All")["buses"][0]
        seat_map_d1 = self.service.build_bus_seat_map(bus, "2026-12-10")
        seats_d1 = seat_map_d1["booked_seats"]
        seats_d2 = self.service.build_bus_seat_map(bus, "2028-01-07")["booked_seats"]
        self.assertNotEqual(seats_d1, seats_d2)
        self.assertTrue(len(seat_map_d1["unique_fares"]) >= 1)

        # 2026-12-10 is Thursday -> Vande Bharat 20608 (M,T,W,F,S,S) does not run on Thu
        thu_res = self.service.search_trains("SBC", "MAS", "2026-12-10")
        fri_res = self.service.search_trains("SBC", "MAS", "2026-12-11")
        thu_trains = {t["train_number"] for t in thu_res["trains"]}
        fri_trains = {t["train_number"] for t in fri_res["trains"]}
        self.assertNotIn("20608", thu_trains)
        self.assertIn("20608", fri_trains)
        first_train = fri_res["trains"][0]
        self.assertEqual(len(first_train["running_days_flags"]), 7)
        self.assertEqual(len(first_train["classes"][0]["next_dates"]), 5)

        flt_search_d1 = self.service.search_flights("Bangalore", "Delhi", "2026-12-10")
        flt_d1 = flt_search_d1["flights"][0]
        flt_d2 = self.service.search_flights("Bangalore", "Delhi", "2028-01-07")["flights"][0]
        self.assertNotEqual(flt_d1["total_fare"], flt_d2["total_fare"])
        self.assertEqual(len(flt_search_d1["calendar_strip"]), 5)

    def test_server_rejects_a_tampered_bus_total(self) -> None:
        with self.assertRaises(ValueError):
            self.service.initiate_booking(self._bus_payload("UPI", "tester@okicici", total=1))

class HTTPServerTests(unittest.TestCase):
    """End-to-end HTTP tests against the running server."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        cfg = AppConfig(host="127.0.0.1", port=0, db_path=Path(self.tmp_dir.name) / "http_test.db")
        self.httpd, _, _ = create_server(cfg)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.tmp_dir.cleanup()

    def _get_json(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post_webhook(self, payload: dict) -> tuple[int, dict]:
        raw = json.dumps(payload).encode("utf-8")
        sig = hmac.new(PAYMENT_WEBHOOK_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            f"{self.base_url}/api/payments/webhook",
            data=raw,
            headers={"Content-Type": "application/json", "X-Payment-Signature": sig},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _initiate_bus(self, travel_date: str, method: str, upi: str) -> tuple[str, str, int, str]:
        bus = self._get_json(f"/api/buses/search?from=Bangalore&to=Chennai&date={travel_date}&platform=All")["buses"][0]
        seat_data = self._get_json(f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date={travel_date}")
        booked = set(seat_data["seat_map"]["booked_seats"])
        seat = next(s for s in seat_data["seat_map"]["lower_seats"] if s not in booked)
        _, comp = self._post_json("/api/buses/confirm", {
            "bus_id": bus["id"], "from_city": "Bangalore", "to_city": "Chennai",
            "travel_date": travel_date, "selected_seats": [seat],
        })
        _, initiated = self._post_json("/api/bookings/initiate", {
            "mode": "bus", "provider": comp["cheapest_platform"],
            "from_location": "Bangalore", "to_location": "Chennai", "travel_date": travel_date,
            "passenger_name": "Test User", "passenger_count": 1,
            "total_price": comp["platform_comparisons"][0]["grand_total"],
            "payment_method": method, "payment_account": upi, "details": {"bus": comp["bus"]},
        })
        return initiated["booking"]["booking_id"], seat, int(initiated["booking"]["total_price"]), bus["id"]

    def _admin_post(self, path: str, payload: dict, key: str = "test-admin-key") -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Admin-Key": key}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_upi_payment_is_confirmed_only_after_utr_and_admin_check(self) -> None:
        from unittest import mock
        import server as server_module
        booking_id, seat, total, bus_id = self._initiate_bus("2026-12-17", "PhonePe", "9876543210@ybl")

        # The old confirm endpoint is gone
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json("/api/payments/confirm", {"booking_id": booking_id})
        self.assertEqual(ctx.exception.code, 404)

        # Approve & Pay hands the request to the UPI app with the amount and payee prefilled
        _, sent = self._post_json("/api/payments/send", {"booking_id": booking_id})
        self.assertEqual(sent["booking"]["status"], "AWAITING_UPI_PAYMENT")
        self.assertIn("pa=", sent["upi_app"]["upi_uri"])
        self.assertIn(f"am={total:.2f}", sent["upi_app"]["upi_uri"])
        self.assertIn("package=com.phonepe.app", sent["upi_app"]["android_intent"])

        # The customer enters the UTR after paying: waiting for verification, still no ticket
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json("/api/payments/submit-utr", {"booking_id": booking_id, "utr": "12"})
        self.assertEqual(ctx.exception.code, 400)
        _, sub = self._post_json("/api/payments/submit-utr", {"booking_id": booking_id, "utr": "412345678901"})
        self.assertEqual(sub["booking"]["status"], "PAYMENT_SUBMITTED")
        self.assertEqual(sub["booking"]["pnr"], "")

        # Admin page: disabled without the key, rejects a wrong key, lists the payment
        with mock.patch.object(server_module, "ADMIN_KEY", "test-admin-key"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get_json("/api/admin/payments")
            self.assertEqual(ctx.exception.code, 401)
            req = urllib.request.Request(f"{self.base_url}/api/admin/payments", headers={"X-Admin-Key": "test-admin-key"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                listing = json.loads(resp.read().decode("utf-8"))
            self.assertEqual([x["booking_id"] for x in listing["payments"]], [booking_id])
            self.assertEqual(listing["payments"][0]["utr"], "412345678901")

            # Wrong amount is refused; the booking stays unconfirmed
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._admin_post("/api/admin/payments/verify", {"booking_id": booking_id, "amount_received": str(total + 1)})
            self.assertEqual(ctx.exception.code, 400)
            self.assertEqual(self._get_json(f"/api/bookings/status?booking_id={booking_id}")["booking"]["status"], "PAYMENT_SUBMITTED")

            # Correct amount: ticket confirmed, PNR, seat locked across sites
            _, ok = self._admin_post("/api/admin/payments/verify", {"booking_id": booking_id, "amount_received": f"{total:.2f}"})
            self.assertEqual(ok["booking"]["status"], "CONFIRMED")
            self.assertTrue(ok["booking"]["pnr"].startswith("BUS-"))
        seat_after = self._get_json(f"/api/buses/seats?bus_id={bus_id}&from=Bangalore&to=Chennai&date=2026-12-17")
        self.assertIn(seat, seat_after["seat_map"]["booked_seats"])
        self.assertEqual(self._get_json("/api/meta")["build"], "upi-manual-verify-v5")

    def test_declined_payment_never_books_and_has_no_timeout(self) -> None:
        bus = self._get_json("/api/buses/search?from=Bangalore&to=Chennai&date=2026-12-16&platform=All")["buses"][0]
        seat_data = self._get_json(f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date=2026-12-16")
        booked = set(seat_data["seat_map"]["booked_seats"])
        avail_seat = next(s for s in seat_data["seat_map"]["lower_seats"] if s not in booked)
        _, comp = self._post_json(
            "/api/buses/confirm",
            {
                "bus_id": bus["id"],
                "from_city": "Bangalore",
                "to_city": "Chennai",
                "travel_date": "2026-12-16",
                "selected_seats": [avail_seat],
            },
        )
        _, initiated = self._post_json(
            "/api/bookings/initiate",
            {
                "mode": "bus",
                "provider": comp["cheapest_platform"],
                "from_location": "Bangalore",
                "to_location": "Chennai",
                "travel_date": "2026-12-16",
                "passenger_name": "Test User",
                "passenger_count": 1,
                "total_price": comp["platform_comparisons"][0]["grand_total"],
                "payment_method": "GPay",
                "payment_account": "tester@okicici",
                "details": {"bus": comp["bus"]},
            },
        )
        booking_id = initiated["booking"]["booking_id"]
        self.assertIsNone(initiated["notification"]["timeout_seconds"])

        # Still waiting: repeated status checks never auto-confirm the payment
        for _ in range(3):
            res = self._get_json(f"/api/bookings/status?booking_id={booking_id}")
            self.assertEqual(res["booking"]["status"], "PENDING_PAYMENT")

        d_status, declined = self._post_json(
            "/api/payments/decline", {"booking_id": booking_id, "reason": "declined"}
        )
        self.assertEqual(d_status, 200)
        self.assertEqual(declined["booking"]["status"], "PAYMENT_DECLINED")
        self.assertEqual(declined["booking"]["pnr"], "")
        self.assertEqual(declined["booking"]["details"]["decline_reason"], "declined")

        # A declined request can never be confirmed afterwards, even by a signed SUCCESS notification
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_webhook({"ref": booking_id, "status": "SUCCESS", "amount": "1.00"})
        self.assertEqual(ctx.exception.code, 400)

        # The seat was never locked
        seat_after = self._get_json(f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date=2026-12-16")
        self.assertNotIn(avail_seat, seat_after["seat_map"]["booked_seats"])

    def test_http_endpoints_and_cross_site_booking_flow(self) -> None:
        bus_data = self._get_json("/api/buses/search?from=Bangalore&to=Chennai&date=2026-12-15&platform=All")
        bus = bus_data["buses"][0]
        seat_data = self._get_json(
            f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date=2026-12-15"
        )
        booked = set(seat_data["seat_map"]["booked_seats"])
        avail_seat = next(s for s in seat_data["seat_map"]["lower_seats"] if s not in booked)

        status, comp = self._post_json(
            "/api/buses/confirm",
            {
                "bus_id": bus["id"],
                "from_city": "Bangalore",
                "to_city": "Chennai",
                "travel_date": "2026-12-15",
                "selected_seats": [avail_seat],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(comp["platform_comparisons"]), 3)

        # Step 1: Initiate booking -> sends notification, stays PENDING_PAYMENT with NO PNR yet
        b_status, initiated = self._post_json(
            "/api/bookings/initiate",
            {
                "mode": "bus",
                "provider": comp["cheapest_platform"],
                "from_location": "Bangalore",
                "to_location": "Chennai",
                "travel_date": "2026-12-15",
                "passenger_name": "Test User",
                "passenger_count": 1,
                "total_price": comp["platform_comparisons"][0]["grand_total"],
                "payment_method": "PhonePe",
                "payment_account": "9876543210@ybl",
                "details": {"bus": comp["bus"]},
            },
        )
        self.assertEqual(b_status, 201)
        booking_id = initiated["booking"]["booking_id"]
        self.assertEqual(initiated["booking"]["status"], "PENDING_PAYMENT")
        self.assertEqual(initiated["booking"]["pnr"], "")
        self.assertEqual(initiated["notification"]["status_message"], "Wait for the payment confirmation")
        self.assertEqual(initiated["notification"]["entered_upi"], "9876543210@ybl")
        self.assertIn("pa=merchant%40okicici", initiated["notification"]["upi_collect_uri"])
        self.assertIsNone(initiated["notification"]["timeout_seconds"])
        self.assertTrue(initiated["notification"]["wait_until_confirmed"])

        # Seat is NOT locked while waiting for payment confirmation
        seat_pending = self._get_json(
            f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date=2026-12-15"
        )
        self.assertNotIn(avail_seat, seat_pending["seat_map"]["booked_seats"])

        # Polling status while unconfirmed remains PENDING_PAYMENT
        status_res = self._get_json(f"/api/bookings/status?booking_id={booking_id}")
        self.assertEqual(status_res["booking"]["status"], "PENDING_PAYMENT")

        # Step 2: Approve & Pay only hands the request to the UPI app
        _, sent = self._post_json("/api/payments/send", {"booking_id": booking_id})
        self.assertEqual(sent["booking"]["status"], "AWAITING_UPI_PAYMENT")
        self.assertEqual(sent["booking"]["pnr"], "")

        # Step 3: payment provider confirms SUCCESS with the exact amount -> PNR + seat locked across sites
        c_status, confirmed = self._post_webhook({
            "ref": booking_id,
            "status": "SUCCESS",
            "amount": f"{initiated['booking']['total_price']:.2f}",
            "gateway_txn_id": "GW123",
        })
        self.assertEqual(c_status, 200)
        self.assertEqual(confirmed["booking"]["status"], "CONFIRMED")
        self.assertTrue(confirmed["booking"]["pnr"].startswith("BUS-"))
        self.assertEqual(confirmed["booking"]["synced_sites"], ["RedBus", "AbhiBus", "Zingbus"])

        # Seat is now marked booked on /api/buses/seats across all sites
        seat_after = self._get_json(
            f"/api/buses/seats?bus_id={bus['id']}&from=Bangalore&to=Chennai&date=2026-12-15"
        )
        self.assertIn(avail_seat, seat_after["seat_map"]["booked_seats"])

    def test_qr_uses_standard_upi_uri_and_auth_otp_recovery(self) -> None:
        booking_id, _, total, _ = self._initiate_bus("2026-12-19", "GPay", "buyer@okaxis")
        qr = self._get_json(f"/api/payments/qr?ref={booking_id}")
        self.assertTrue(qr["png_data_uri"].startswith("data:image/png;base64,"))
        self.assertIn("<svg", qr["svg"])
        self.assertIn("upi://pay?", qr["upi_uri"])
        self.assertIn(f"am={total:.2f}", qr["upi_uri"])
        self.assertIn("cu=INR", qr["upi_uri"])
        self.assertIn("pn=INPAND%20Bus", qr["upi_uri"])
        self.assertTrue(qr["amount_prefilled_in_qr"])
        self.assertEqual(int(qr["amount"]), total)
        self.assertNotIn("+", qr["upi_uri"])
        self.assertNotIn("tr=", qr["upi_uri"])
        self.assertNotIn("mam=", qr["upi_uri"])
        self.assertFalse(qr["self_pay_warning"])

        # Register account, verify session, lookup email by phone, send OTP & reset password
        reg_status, reg = self._post_json("/api/auth/register", {
            "full_name": "Praveen Kumar",
            "phone": "9876543210",
            "email": "praveen@example.com",
            "password": "oldpass123",
        })
        self.assertEqual(reg_status, 201)
        self.assertTrue(reg["token"])

        req_me = urllib.request.Request(
            f"{self.base_url}/api/auth/me",
            headers={"Authorization": f"Bearer {reg['token']}"},
        )
        with urllib.request.urlopen(req_me, timeout=5) as resp:
            me = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(me["authenticated"])
        self.assertEqual(me["user"]["email"], "praveen@example.com")

        lookup = self._get_json("/api/auth/lookup-phone?phone=9876543210")
        self.assertTrue(lookup["found"])
        self.assertEqual(lookup["email"], "praveen@example.com")

        _, otp_res = self._post_json("/api/auth/forgot/send-otp", {"phone": "9876543210"})
        self.assertTrue(otp_res["sent"])
        self.assertEqual(otp_res["email"], "praveen@example.com")
        self.assertRegex(otp_res["demo_otp"], r"^\d{6}$")

        _, reset_res = self._post_json("/api/auth/forgot/reset-password", {
            "phone": "9876543210",
            "otp": otp_res["demo_otp"],
            "new_password": "newpass456",
        })
        self.assertTrue(reset_res["reset"])

        _, login_res = self._post_json("/api/auth/login", {
            "identifier": "9876543210",
            "password": "newpass456",
        })
        self.assertEqual(login_res["user"]["phone"], "9876543210")


class AccountRoleTests(unittest.TestCase):
    """Customer / staff / manager accounts, manager approval, and account & ticket e-mails."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        cfg = AppConfig(host="127.0.0.1", port=0, db_path=Path(self.tmp_dir.name) / "roles.db")
        self.httpd, self.db, self.service = create_server(cfg)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.date = "2026-12-18"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.tmp_dir.cleanup()

    def _call(self, method: str, path: str, payload: dict | None = None, token: str = "") -> tuple[int, dict, object]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8")), exc.headers

    def _register(self, name: str, phone: str, email: str, role: str) -> tuple[int, dict, object]:
        return self._call("POST", "/api/auth/register", {
            "full_name": name, "phone": phone, "email": email, "password": "secret123", "role": role,
        })

    def test_customer_account_is_active_logs_in_and_gets_account_email(self) -> None:
        status, res, headers = self._register("Asha Customer", "9000000010", "asha@example.com", "customer")
        self.assertEqual(status, 201)
        self.assertTrue(res["token"])
        self.assertIn("inpand_session=", headers.get("Set-Cookie", ""))
        self.assertEqual(res["user"]["role"], "customer")
        self.assertEqual(res["user"]["status"], "ACTIVE")
        mails = self.db.list_emails("asha@example.com")
        self.assertEqual(len(mails), 1)
        self.assertIn("Account created", mails[0]["subject"])
        self.assertIn("Account type", mails[0]["body"])
        self.assertIn("9000000010", mails[0]["body"])
        self.assertNotIn("secret123", mails[0]["body"])

    def test_role_is_required_to_be_customer_staff_or_manager(self) -> None:
        status, res, _ = self._register("Bad Role", "9000000011", "bad@example.com", "admin")
        self.assertEqual(status, 400)
        self.assertIn("Customer, Staff or Manager", res["error"])

    def test_first_manager_is_flagged_active_and_later_managers_are_not(self) -> None:
        _, info, _ = self._call("GET", "/api/auth/role-info")
        self.assertFalse(info["has_manager"])

        status, first, _ = self._register("Meena Manager", "9000000001", "meena@example.com", "manager")
        self.assertEqual(status, 201)
        self.assertTrue(first["is_first_manager"])
        self.assertEqual(first["user"]["status"], "ACTIVE")
        self.assertTrue(first["token"])
        self.assertIn("first manager", first["message"])

        _, second, _ = self._register("Ravi Manager", "9000000002", "ravi@example.com", "manager")
        self.assertFalse(second["is_first_manager"])
        self.assertEqual(second["user"]["status"], "ACTIVE")

        _, info, _ = self._call("GET", "/api/auth/role-info")
        self.assertTrue(info["has_manager"])

    def test_staff_account_needs_manager_approval_before_login(self) -> None:
        _, mgr, _ = self._register("Meena Manager", "9000000001", "meena@example.com", "manager")

        status, staff, headers = self._register("Suresh Staff", "9000000003", "suresh@example.com", "staff")
        self.assertEqual(status, 201)
        self.assertTrue(staff["pending_approval"])
        self.assertNotIn("token", staff)
        self.assertIsNone(headers.get("Set-Cookie"))
        self.assertEqual(staff["user"]["status"], "PENDING_APPROVAL")

        status, err, _ = self._call("POST", "/api/auth/login", {"identifier": "9000000003", "password": "secret123"})
        self.assertEqual(status, 400)
        self.assertIn("waiting for manager approval", err["error"])

        # The manager is emailed about the new staff account and sees it first in the panel.
        self.assertTrue(any("waiting for approval" in m["subject"] for m in self.db.list_emails("meena@example.com")))
        status, panel, _ = self._call("GET", "/api/manager/accounts", token=mgr["token"])
        self.assertEqual(status, 200)
        self.assertEqual(panel["pending_count"], 1)
        self.assertEqual(panel["accounts"][0]["user_id"], staff["user"]["user_id"])
        self.assertTrue(panel["accounts"][0]["status"] == "PENDING_APPROVAL")
        self.assertTrue(next(a for a in panel["accounts"] if a["role"] == "manager")["is_first_manager"])

        status, decided, _ = self._call(
            "POST", "/api/manager/accounts/decision",
            {"user_id": staff["user"]["user_id"], "decision": "approve"}, token=mgr["token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(decided["account"]["status"], "ACTIVE")
        self.assertIn("Meena Manager", decided["account"]["approved_by"])
        self.assertTrue(any("approved" in m["subject"] for m in self.db.list_emails("suresh@example.com")))

        status, login, _ = self._call("POST", "/api/auth/login", {"identifier": "suresh@example.com", "password": "secret123"})
        self.assertEqual(status, 200)
        self.assertEqual(login["user"]["role"], "staff")

        # Approving the same account again is refused.
        status, _, _ = self._call(
            "POST", "/api/manager/accounts/decision",
            {"user_id": staff["user"]["user_id"], "decision": "approve"}, token=mgr["token"],
        )
        self.assertEqual(status, 400)

    def test_rejected_staff_account_cannot_log_in(self) -> None:
        _, mgr, _ = self._register("Meena Manager", "9000000001", "meena@example.com", "manager")
        _, staff, _ = self._register("Kavi Staff", "9000000004", "kavi@example.com", "staff")
        status, decided, _ = self._call(
            "POST", "/api/manager/accounts/decision",
            {"user_id": staff["user"]["user_id"], "decision": "reject"}, token=mgr["token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(decided["account"]["status"], "REJECTED")
        status, err, _ = self._call("POST", "/api/auth/login", {"identifier": "9000000004", "password": "secret123"})
        self.assertEqual(status, 400)
        self.assertIn("not approved", err["error"])

    def test_only_managers_can_open_the_manager_panel_or_decide(self) -> None:
        status, _, _ = self._call("GET", "/api/manager/accounts")
        self.assertEqual(status, 401)

        _, cust, _ = self._register("Asha Customer", "9000000010", "asha@example.com", "customer")
        status, _, _ = self._call("GET", "/api/manager/accounts", token=cust["token"])
        self.assertEqual(status, 403)
        status, _, _ = self._call(
            "POST", "/api/manager/accounts/decision", {"user_id": "x", "decision": "approve"}, token=cust["token"],
        )
        self.assertEqual(status, 403)

    def test_confirmed_bus_booking_emails_ticket_to_account_and_contact(self) -> None:
        _, cust, _ = self._register("Asha Customer", "9000000010", "asha@example.com", "customer")
        bus = self.service.search_buses("Bangalore", "Chennai", self.date, "All")["buses"][0]
        seat_map = self.service.get_bus_seats(bus["id"], "Bangalore", "Chennai", self.date)["seat_map"]
        seat = next(s for s in seat_map["lower_seats"] if s not in seat_map["booked_seats"])
        comp = self.service.compare_bus_prices(bus["id"], "Bangalore", "Chennai", self.date, [seat])
        booking = self.service.create_validated_booking({
            "mode": "bus", "provider": comp["cheapest_platform"], "from_location": "Bangalore",
            "to_location": "Chennai", "travel_date": self.date, "passenger_name": "Asha Customer",
            "passenger_count": 1, "total_price": comp["platform_comparisons"][0]["grand_total"],
            "payment_method": "GPay", "payment_account": "asha@okicici",
            "details": {"bus": comp["bus"], "account_user_id": cust["user"]["user_id"], "contact": "family@example.com"},
        })
        self.assertEqual(booking["status"], "CONFIRMED")
        self.assertEqual(booking["details"]["ticket_email"]["to"], ["asha@example.com", "family@example.com"])

        for address in ("asha@example.com", "family@example.com"):
            mails = [m for m in self.db.list_emails(address) if booking["pnr"] in m["subject"]]
            self.assertEqual(len(mails), 1, address)
            body = mails[0]["body"]
            self.assertIn(booking["pnr"], body)
            self.assertIn(comp["bus"]["operator"], body)
            self.assertIn(seat, body)
            self.assertIn("Boarding point", body)
            self.assertIn(f"INR {booking['total_price']}", body)

    def test_booking_without_any_email_is_still_confirmed(self) -> None:
        bus = self.service.search_buses("Bangalore", "Chennai", self.date, "All")["buses"][0]
        seat_map = self.service.get_bus_seats(bus["id"], "Bangalore", "Chennai", self.date)["seat_map"]
        seat = next(s for s in seat_map["lower_seats"] if s not in seat_map["booked_seats"])
        comp = self.service.compare_bus_prices(bus["id"], "Bangalore", "Chennai", self.date, [seat])
        booking = self.service.create_validated_booking({
            "mode": "bus", "provider": comp["cheapest_platform"], "from_location": "Bangalore",
            "to_location": "Chennai", "travel_date": self.date, "passenger_name": "Guest",
            "passenger_count": 1, "total_price": comp["platform_comparisons"][0]["grand_total"],
            "payment_method": "GPay", "payment_account": "guest@okicici",
            "details": {"bus": comp["bus"], "contact": "9000000099"},
        })
        self.assertEqual(booking["status"], "CONFIRMED")
        self.assertEqual(booking["details"]["ticket_email"]["mode"], "skipped")



if __name__ == "__main__":
    unittest.main()

"""HTTP server and REST API for INPAND Bus & Travel Hub."""

from __future__ import annotations

import argparse
import errno
import json
import mimetypes
import os
import subprocess
import sys
_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)
import urllib.parse
import webbrowser
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from config import AppConfig, STATIC_DIR, load_config
from database import TravelDatabase
from providers.travel_service import MERCHANT_VPA, PAYMENT_SANDBOX_ENABLED, AuthError, TravelService

ADMIN_KEY = os.environ.get("TRAVEL_HUB_ADMIN_KEY", "")


def build_handler(service: TravelService, db: TravelDatabase, static_dir: Path = STATIC_DIR) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to the service and database instances."""
    resolved_static = static_dir.resolve()

    class TravelRequestHandler(BaseHTTPRequestHandler):
        server_version = "TravelHub/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep console logs concise and structured.
            print(f"[HTTP] {self.address_string()} - {format % args}")

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK, headers: list[tuple[str, str]] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _extract_session_token(self) -> str:
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                return auth[7:].strip()
            cookie_hdr = self.headers.get("Cookie", "")
            for part in cookie_hdr.split(";"):
                name, _, val = part.strip().partition("=")
                if name == "inpand_session":
                    return urllib.parse.unquote(val.strip())
            return ""

        def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
            self._send_json({"error": message}, status=status)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            self._raw_body = raw  # exact bytes, needed to verify webhook signatures
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            params = urllib.parse.parse_qs(parsed.query)

            def q(name: str, default: str = "") -> str:
                vals = params.get(name)
                return vals[0] if vals else default

            try:
                if path == "/api/health":
                    self._send_json({"status": "ok", "app": "inpand-bus", "pid": os.getpid()})
                    return
                if path == "/api/meta":
                    self._send_json(service.get_metadata())
                    return
                if path == "/api/auth/me":
                    user = service.get_current_user(self._extract_session_token())
                    self._send_json({"authenticated": user is not None, "user": user})
                    return
                if path == "/api/auth/lookup-phone":
                    self._send_json(service.lookup_registered_email_by_phone(q("phone")))
                    return
                if path == "/api/auth/role-info":
                    self._send_json(service.get_role_info())
                    return
                if path == "/api/manager/accounts":
                    self._send_json(service.list_accounts_for_manager(self._extract_session_token()))
                    return
                if path == "/api/buses/search":
                    from_city = q("from", "Bangalore")
                    to_city = q("to", "Chennai")
                    travel_date = q("date", date.today().isoformat())
                    platform = q("platform", "All")
                    self._send_json(service.search_buses(from_city, to_city, travel_date, platform))
                    return
                if path == "/api/buses/seats":
                    bus_id = q("bus_id")
                    from_city = q("from", "Bangalore")
                    to_city = q("to", "Chennai")
                    travel_date = q("date", date.today().isoformat())
                    self._send_json(service.get_bus_seats(bus_id, from_city, to_city, travel_date))
                    return
                if path == "/api/flights/search":
                    from_city = q("from", "Bangalore")
                    to_city = q("to", "Delhi")
                    travel_date = q("date", date.today().isoformat())
                    cabin = q("cabin", "Economy")
                    passengers = int(q("passengers", "1"))
                    nonstop = q("nonstop", "false").lower() in {"1", "true", "yes"}
                    airline = q("airline", "All")
                    portal = q("portal", "All")
                    self._send_json(
                        service.search_flights(from_city, to_city, travel_date, cabin, passengers, nonstop, airline, portal)
                    )
                    return
                if path == "/api/trains/search":
                    from_city = q("from", "Bangalore")
                    to_city = q("to", "Chennai")
                    travel_date = q("date", date.today().isoformat())
                    quota = q("quota", "GENERAL")
                    self._send_json(service.search_trains(from_city, to_city, travel_date, quota))
                    return
                if path == "/api/payments/inbox":
                    self._send_json(service.list_payment_notifications(q("upi").strip()))
                    return
                if path == "/api/admin/payments":
                    if not ADMIN_KEY:
                        self._send_error_json("Endpoint not found.", HTTPStatus.NOT_FOUND)
                        return
                    if self.headers.get("X-Admin-Key", "") != ADMIN_KEY:
                        self._send_error_json("Admin key required.", HTTPStatus.UNAUTHORIZED)
                        return
                    self._send_json(service.list_pending_verification())
                    return
                if path == "/api/payments/request":
                    self._send_json(service.get_payment_request(q("ref")))
                    return
                if path == "/api/payments/qr":
                    self._send_json(service.get_payment_qr(q("ref")))
                    return
                if path == "/api/bookings":
                    self._send_json({"bookings": db.list_bookings()})
                    return
                if path == "/api/bookings/status":
                    booking_id = q("booking_id")
                    self._send_json(service.get_booking_status(booking_id))
                    return

                self._serve_static(path)
            except AuthError as exc:
                self._send_error_json(str(exc), HTTPStatus(exc.status))
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except Exception as exc:  # pragma: no cover - defensive fallback
                self._send_error_json(f"Internal server error: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json_body()
                if path == "/api/buses/confirm":
                    result = service.compare_bus_prices(
                        bus_id=str(body.get("bus_id", "")),
                        from_city=str(body.get("from_city", "")),
                        to_city=str(body.get("to_city", "")),
                        travel_date=str(body.get("travel_date", date.today().isoformat())),
                        selected_seats=body.get("selected_seats") or ["L1"],
                        boarding_point=str(body.get("boarding_point", "")),
                        dropping_point=str(body.get("dropping_point", "")),
                    )
                    self._send_json(result)
                    return

                if path == "/api/auth/register":
                    res = service.register_user(
                        full_name=str(body.get("full_name", "")),
                        phone=str(body.get("phone", "")),
                        email=str(body.get("email", "")),
                        password=str(body.get("password", "")),
                        role=str(body.get("role", "customer")),
                    )
                    # Staff accounts get no session until a manager approves them.
                    headers = []
                    if res.get("token"):
                        cookie = f"inpand_session={res['token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=259200"
                        headers.append(("Set-Cookie", cookie))
                    self._send_json(res, status=HTTPStatus.CREATED, headers=headers)
                    return

                if path == "/api/manager/accounts/decision":
                    res = service.decide_staff_account(
                        self._extract_session_token(),
                        user_id=str(body.get("user_id", "")),
                        decision=str(body.get("decision", "")),
                    )
                    self._send_json(res, status=HTTPStatus.OK)
                    return

                if path == "/api/auth/login":
                    res = service.login_user(
                        identifier=str(body.get("identifier", "")),
                        password=str(body.get("password", "")),
                    )
                    cookie = f"inpand_session={res['token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=259200"
                    self._send_json(res, status=HTTPStatus.OK, headers=[("Set-Cookie", cookie)])
                    return

                if path == "/api/auth/logout":
                    service.logout_user(self._extract_session_token())
                    cookie = "inpand_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                    self._send_json({"ok": True}, status=HTTPStatus.OK, headers=[("Set-Cookie", cookie)])
                    return

                if path == "/api/auth/forgot/send-otp":
                    self._send_json(service.send_forgot_password_otp(str(body.get("phone", ""))))
                    return

                if path == "/api/auth/forgot/reset-password":
                    res = service.reset_password_with_otp(
                        phone=str(body.get("phone", "")),
                        otp=str(body.get("otp", "")),
                        new_password=str(body.get("new_password", "")),
                    )
                    cookie = f"inpand_session={res['token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=259200"
                    self._send_json(res, status=HTTPStatus.OK, headers=[("Set-Cookie", cookie)])
                    return

                if path == "/api/bookings/initiate":
                    user = service.get_current_user(self._extract_session_token())
                    if user:
                        details = body.get("details") if isinstance(body.get("details"), dict) else {}
                        details["account_user_id"] = user["user_id"]
                        body["details"] = details
                    result = service.initiate_booking(body)
                    self._send_json(result, status=HTTPStatus.CREATED)
                    return

                if path == "/api/payments/send":
                    # Approve & Pay: hands the request to the UPI app. Never confirms the booking.
                    result = service.send_payment_request(str(body.get("booking_id", "")))
                    self._send_json(result, status=HTTPStatus.OK)
                    return

                if path == "/api/payments/webhook":
                    # Payment provider notification, authenticated by HMAC-SHA256 of the raw body.
                    signature = self.headers.get("X-Payment-Signature", "")
                    if not TravelService.verify_webhook_signature(self._raw_body, signature):
                        self._send_error_json("Invalid webhook signature.", HTTPStatus.UNAUTHORIZED)
                        return
                    result = service.handle_payment_notification(
                        str(body.get("ref", "")),
                        str(body.get("status", "")),
                        str(body.get("amount", "")),
                        str(body.get("gateway_txn_id", "")),
                    )
                    self._send_json(result, status=HTTPStatus.OK)
                    return

                if path == "/api/payments/submit-utr":
                    self._send_json(service.submit_utr(str(body.get("booking_id", "")), str(body.get("utr", ""))))
                    return

                if path in ("/api/admin/payments/verify", "/api/admin/payments/reject"):
                    if not ADMIN_KEY:
                        self._send_error_json("Endpoint not found.", HTTPStatus.NOT_FOUND)
                        return
                    if self.headers.get("X-Admin-Key", "") != ADMIN_KEY:
                        self._send_error_json("Admin key required.", HTTPStatus.UNAUTHORIZED)
                        return
                    bid = str(body.get("booking_id", ""))
                    if path.endswith("/verify"):
                        result = service.admin_verify(bid, str(body.get("amount_received", "")))
                    else:
                        result = service.admin_reject(bid)
                    self._send_json(result)
                    return

                if path in ("/api/sandbox/upi/pay", "/api/sandbox/upi/decline"):
                    if not PAYMENT_SANDBOX_ENABLED:
                        self._send_error_json("Endpoint not found.", HTTPStatus.NOT_FOUND)
                        return
                    ref = str(body.get("ref", ""))
                    result = service.sandbox_pay(ref) if path.endswith("/pay") else service.sandbox_decline(ref)
                    self._send_json(result, status=HTTPStatus.OK)
                    return

                if path == "/api/payments/decline":
                    booking_id = str(body.get("booking_id", ""))
                    reason = str(body.get("reason", "declined"))
                    self._send_json(service.decline_booking_payment(booking_id, reason), status=HTTPStatus.OK)
                    return

                self._send_error_json("Endpoint not found.", HTTPStatus.NOT_FOUND)
            except AuthError as exc:
                self._send_error_json(str(exc), HTTPStatus(exc.status))
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except json.JSONDecodeError:
                self._send_error_json("Invalid JSON payload.", HTTPStatus.BAD_REQUEST)
            except Exception as exc:  # pragma: no cover - defensive fallback
                self._send_error_json(f"Internal server error: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

        def _serve_static(self, url_path: str) -> None:
            rel = "index.html" if url_path in {"/", ""} else url_path.lstrip("/")
            candidate = (resolved_static / rel).resolve()
            if not str(candidate).startswith(str(resolved_static)) or not candidate.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return

            content_type, _ = mimetypes.guess_type(str(candidate))
            if not content_type:
                content_type = "application/octet-stream"
            if content_type.startswith("text/") or content_type == "application/javascript":
                content_type += "; charset=utf-8"

            data = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return TravelRequestHandler


def create_server(cfg: AppConfig | None = None) -> tuple[ThreadingHTTPServer, TravelDatabase, TravelService]:
    """Instantiate the database, service, and HTTP server."""
    active_cfg = cfg or load_config()
    db = TravelDatabase(active_cfg.db_path)
    service = TravelService(db, active_cfg.external_api, active_cfg.smtp)
    handler_cls = build_handler(service, db)
    httpd = ThreadingHTTPServer((active_cfg.host, active_cfg.port), handler_cls)
    return httpd, db, service


def open_in_system_browser(url: str) -> None:
    """Open the URL in the OS default external browser (bypassing VS Code's BROWSER override)."""
    try:
        if sys.platform == "win32":
            os.startfile(url)  # type: ignore[attr-defined]
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        clean_env = {k: v for k, v in os.environ.items() if k.upper() != "BROWSER"}
        subprocess.Popen(["xdg-open", url], env=clean_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        try:
            webbrowser.open(url, new=2)
        except Exception:
            pass


def terminal_link(url: str) -> str:
    if not sys.stdout.isatty():
        return url
    return f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run INPAND Bus Web App")
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: 8080)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    cfg = load_config()
    if args.host:
        cfg.host = args.host
    if args.port is not None:
        cfg.port = args.port

    if MERCHANT_VPA == "yourname@upi":
        print("WARNING: set your receiving UPI ID: TRAVEL_HUB_MERCHANT_VPA=yourname@yourbank (payments go to this ID).", flush=True)
    if not ADMIN_KEY:
        print("NOTE: admin verification page is disabled. Set TRAVEL_HUB_ADMIN_KEY to enable /admin.html.", flush=True)

    httpd = None
    start_port = int(cfg.port)
    for offset in range(11):
        try:
            cfg.port = start_port + offset
            httpd, _, _ = create_server(cfg)
            break
        except OSError as exc:
            if exc.errno in {errno.EADDRINUSE, 10048, 98} and offset < 10:
                continue
            raise

    actual_host, actual_port = httpd.server_address[:2]
    click_host = "127.0.0.1" if actual_host == "0.0.0.0" else actual_host
    url = f"http://{click_host}:{actual_port}"
    print("", flush=True)
    print(f"INPAND Bus running at {url}", flush=True)
    print(f"Open in browser (Ctrl + Click): {terminal_link(url)}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    print("", flush=True)

    if not args.no_browser and os.environ.get("NO_BROWSER") != "1":
        open_in_system_browser(url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

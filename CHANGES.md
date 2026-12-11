# Changes: account types, manager approval, and booking emails

## What you asked for
1. **Account Type dropdown** on Create Account, placed right under "Registered Email Address": Customer / Staff / Manager.
2. **Customer**: normal account, active immediately. Account-creation email with the account details. Ticket details emailed on every booking.
3. **Staff**: created as `PENDING_APPROVAL`. No login session until a manager approves. Login shows "waiting for manager approval". Manager is emailed when a staff account is created; staff is emailed on approval or rejection.
4. **Manager**: a new role, active immediately. When no manager exists yet, the form shows "No manager exists yet... FIRST MANAGER" automatically when Manager is selected, and the first manager is flagged "First manager" in the Manager Panel.
5. **Manager Panel** (header button, shown only to managers): lists accounts, pending staff first, with Approve / Reject.
6. **Booking emails**: on confirmation, the full ticket details go to the account email and the booking contact email. The receipt shows "Ticket details emailed to ...".

## Files changed
- `database.py`: new `email_outbox` table; `first_manager_id()`, `list_users_by_role_status()`, `record_email()`, `list_emails()`.
- `providers/travel_service.py`:
  - Role and status constants and `AuthError` (401/403).
  - `register_user(..., role=)`: role validation, staff pending, manager first-flag, account email, manager notification.
  - `login_user`: blocks pending and rejected staff.
  - `get_current_user`: a non-active account's session stops working.
  - `get_role_info`, `list_accounts_for_manager`, `decide_staff_account`.
  - SMTP is shared by OTP and new mails through `_smtp_send`. OTP behaviour is unchanged.
  - `_send_ticket_email` runs from `_settle_success` (UPI verify, webhook, card OTP, sandbox) and `create_validated_booking`.
- `server.py`: `role` on `/api/auth/register`; no cookie for pending staff; `GET /api/auth/role-info`; `GET /api/manager/accounts`; `POST /api/manager/accounts/decision`; `AuthError` → 401/403.
- `static/index.html`: Account Type select and notice; Manager Panel button and modal; cache version `inpand-roles-v19`.
- `static/app.js`: role notice logic; pending-staff signup flow; Manager Panel; receipt email line.
- `static/styles.css`: notice, manager rows and status badges.
- `tests/test_app.py`: `AccountRoleTests` (8 tests).
- `README.md`: account types and emails sections.

## Test results
- 24 tests run: 23 pass. The one failure, `test_selected_date_updates_buses_trains_and_flights`, also fails on the original project. It depends on today's date and is not related to these changes.
- Browser check (headless Chromium): staff signup → login blocked with message; first-manager notice shows; manager logs in; Manager Panel approves staff; no page errors.

## Before going live
- Set `TRAVEL_HUB_ADMIN_KEY`, `TRAVEL_HUB_MERCHANT_VPA` and the SMTP settings (see README).
- Manager self-signup is open, as requested. Anyone can create a manager account and approve staff. Consider an invite key for manager signup before public launch.

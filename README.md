# INPAND Bus (Bus Ticket Booking, Flight & IRCTC Train Hub)

A RedBus-style web application (**INPAND Bus**) for searching and comparing **buses (RedBus, Zingbus, AbhiBus)**, **flights**, and **IRCTC trains**, with live seat selection and UPI checkout.

## Features

- **Bus search and price comparison**: filter buses across RedBus, Zingbus, and AbhiBus, pick seats on a live Lower/Upper deck seat map (each seat has its own fare), then compare RedBus, AbhiBus, and Zingbus prices.
- **Flight search**: flights between two cities with cabin, stops filter, baggage info and multi-passenger totals.
- **Train results (IRCTC format)**: train numbers, schedules, class-wise availability and fares, with a website view and a table view.
- **UPI payment with manual verification**: the customer pays the merchant UPI ID in their own UPI app and enters the transaction ID (UTR). The merchant confirms the payment on the admin page after checking the bank account. See below.
- **Zero external dependencies**: standard library Python (`http.server`, `sqlite3`, `json`) plus a zero-dependency Node.js launcher (`run.js`), so `npm install`, `npm start`, and `npm test` work directly from any terminal.

## Payment flow

1. The customer chooses GPay, PhonePe, Paytm, BHIM or another UPI app and enters their own UPI ID.
2. **Approve & Pay** opens that UPI app with the amount and the merchant UPI ID filled in. On Android this is an app intent. On desktop the pay page (`/upi-app.html`) opens with a link and a copy button.
3. The customer pays in the UPI app, then enters the 12-digit UTR in the booking window. The booking moves to `PAYMENT_SUBMITTED`. A UTR can be used for only one booking.
4. The merchant opens **`/admin.html`**, checks the UTR and the amount in the bank account or UPI app history, enters the amount received, and clicks **Verify & confirm ticket** (or **Reject** if the money did not arrive).
5. Only the verify step confirms a booking and generates a PNR. The amount must match exactly. Seats are marked sold for RedBus, AbhiBus and Zingbus together.

Nothing on the customer side can confirm a booking. The server never confirms a payment without the admin's verification.

**Debit and credit cards are not supported.** Card payments need a licensed payment gateway (PSP) merchant account, which this app does not include.

## Setup before taking real money

Set these environment variables before running `server.py`:

| Variable | Required | Purpose |
| --- | --- | --- |
| `TRAVEL_HUB_MERCHANT_VPA` | **Yes** | Your receiving UPI ID, for example `yourname@okicici`. The default `yourname@upi` is a placeholder. The server prints a warning until you replace it. |
| `TRAVEL_HUB_MERCHANT_NAME` | Recommended | Name shown on the payment page. |
| `TRAVEL_HUB_ADMIN_KEY` | **Yes** | Key for `/admin.html`. If it is not set, the admin page and its API are disabled. Use a long random value. |
| `TRAVEL_HUB_DB` | Optional | Path to the SQLite database. Default `data/travel_hub.db`. |
| `TRAVEL_HUB_WEBHOOK_SECRET` | Optional | HMAC secret for `/api/payments/webhook`. Change it from the default. |

Example (Command Prompt / Terminal):

```cmd
set TRAVEL_HUB_MERCHANT_VPA=yourname@okicici
set TRAVEL_HUB_ADMIN_KEY=a-long-random-secret
npm start
```

Or put those values in a `.env` file in the project folder and run `npm start`.

Open `http://127.0.0.1:8080/admin.html`, enter the admin key, and check the list of payments waiting for verification. The page refreshes every 5 seconds.

Notes:
- Payments reach your bank account directly. Keep the UPI ID linked to your own bank account.
- Check each UTR and amount in your bank statement before verifying. Verifying confirms the ticket and cannot be undone from the page.
- Seats are checked when the payment is verified, not when it is started. If two customers pay for the same seat, the second payment is declined with reason `inventory_unavailable_refund_required`, and you must refund it manually.
- Tickets are not refunded automatically. Refunds are done from your UPI app or bank.

## Account types and approval

The **Create Account** form has an **Account Type** dropdown (next to the email field):

| Type | Activation | Notes |
| --- | --- | --- |
| **Customer** | Active at once | Logs in and books straight away. |
| **Staff** | Waits for manager approval | Cannot log in until a manager approves it. The manager is emailed when it is created, and the staff member is emailed on approval or rejection. |
| **Manager** | Active at once | If no manager exists yet, the form says it will be the **first manager** of the site. Managers see the **Manager Panel** button in the header. |

In the **Manager Panel** a manager sees all accounts, with pending staff accounts first. **Approve** activates a staff account. **Reject** blocks it. Only managers can open the panel (`/api/manager/accounts`, `/api/manager/accounts/decision`).

## Emails

- **Account created**: every new account gets an email with its account ID, name, mobile, email, account type and status. The password is never included.
- **Ticket confirmed**: when a booking is confirmed (UPI verification, card OTP, or webhook), the ticket details are emailed to the logged-in customer's account email and to the contact email typed in the booking form. The email includes PNR, booking ID, operator, route, date, departure and arrival, seats, boarding and dropping points, amount, payment method and reference.
- Each mail is kept in the `email_outbox` table. With SMTP not configured, mails are printed to the server terminal (`[INPAND BUS MAIL]`) and kept in that table. Set the SMTP values in `config.json` or the `SMTP_*` environment variables to send them for real.
- OTP mails are not kept in the outbox, so codes are never stored there.

## Seats and fares

- Seat map: lower and upper decks (2+1 sleeper or 2+2 seater). Sold seats cannot be selected, and no seat is preselected. Up to 6 seats can be chosen.
- Each seat has its own fare. The sleeper lower berth costs `DECK_PREMIUM_PERCENT["lower"]` % more than the upper berth. This is a placeholder rule in `providers/travel_service.py`. Replace it with the operator's fare feed.
- The server recomputes the total from the chosen seats. A total that does not match is rejected ("fare changed"), so the browser cannot set its own price.

## Project structure

- `server.py`: HTTP server and API endpoints, including `/api/payments/send`, `/api/payments/submit-utr`, `/api/admin/payments` (list), `/api/admin/payments/verify`, `/api/admin/payments/reject`.
- `providers/travel_service.py`: search, fare calculation, UPI links, UTR validation and settlement.
- `database.py`: SQLite schema and booking persistence.
- `data/seed_data.py`: cities, airports, stations and the route catalogue.
- `static/index.html`, `static/app.js`, `static/styles.css`: customer UI.
- `static/upi-app.html`: payment page for the customer.
- `static/admin.html`: merchant verification page.
- `tests/test_app.py`: unit and HTTP tests.

## Running the app

```cmd
npm install
npm start
```

The app starts at `http://127.0.0.1:8080` and opens in your system's default browser. To pass options (such as `--port 9000` or `--no-browser`), run `npm start -- --port 9000 --no-browser`. You can also run `python server.py` directly.

## Running tests

```cmd
npm test
```

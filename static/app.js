(() => {
  const state = {
    activeMode: "bus",
    busPlatformFilter: "All",
    flightAirlineFilter: "All",
    flightPortalFilter: "All",
    flightSort: "cheapest",
    trainClassFilter: "All",
    selectedTrainClass: {},
    irctcView: "cards",
    seatPriceFilter: "ALL",
    lastBusSearch: null,
    selectedBus: null,
    selectedSeatMap: null,
    selectedSeats: [],
    lastComparison: null,
    lastTrains: [],
    pendingBooking: null,
    activeBookingId: null,
    pollTimerId: null,
    pollToken: 0,
    paymentMethod: "GPay",
    currentUser: null,
    authToken: localStorage.getItem("inpand_auth_token") || "",
    pendingAuthAction: null,
    hasManager: true,
  };

  const PAYMENT_PLACEHOLDERS = {
    GPay: { label: "Enter GPay UPI ID (payment request will be sent here)", placeholder: "e.g. yourname@okicici" },
    PhonePe: { label: "Enter PhonePe UPI ID (payment request will be sent here)", placeholder: "e.g. 9876543210@ybl" },
    Paytm: { label: "Enter Paytm UPI ID (payment request will be sent here)", placeholder: "e.g. 9876543210@paytm" },
    BHIM: { label: "Enter BHIM UPI ID (payment request will be sent here)", placeholder: "e.g. yourname@upi" },
    UPI: { label: "Enter UPI ID (payment request will be sent here)", placeholder: "e.g. yourname@bank" },
  };

  function todayISO() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function tomorrowISO() {
    const d = new Date(Date.now() + 86400000);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function formatINR(amount) {
    return "₹" + Number(amount || 0).toLocaleString("en-IN");
  }

  function escapeHTML(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function platformSlug(name) {
    return String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  }

  function authHeaders(extra = {}) {
    const headers = { ...extra };
    if (state.authToken) headers.Authorization = `Bearer ${state.authToken}`;
    return headers;
  }

  async function apiGet(url) {
    const res = await fetch(url, { cache: "no-store", headers: authHeaders() });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  async function apiPost(url, payload) {
    const res = await fetch(url, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  function openModal(id) {
    document.getElementById(id).classList.remove("hidden");
  }

  function closeModal(id) {
    if (id === "bookingModal") stopPaymentPolling();
    if (id === "seatModal") stopSeatRefresh();
    document.getElementById(id).classList.add("hidden");
  }

  function stopPaymentPolling() {
    state.pollToken += 1; // invalidates in-flight poll callbacks
    if (state.pollTimerId) {
      clearInterval(state.pollTimerId);
      state.pollTimerId = null;
    }
  }

  function syncAllDates(dateVal) {
    if (!dateVal) return;
    ["busDate", "flightDate", "trainDate", "seatModalDate"].forEach((id) => {
      const el = document.getElementById(id);
      if (el && el.value !== dateVal) {
        el.value = dateVal;
        if (id === "busDate") {
          const comp = document.getElementById("busComparisonPanel");
          if (comp) comp.classList.add("hidden");
        }
      }
    });
  }

  function switchMode(mode) {
    state.activeMode = mode;
    document.querySelectorAll(".mode-tab").forEach((btn) => {
      const isActive = btn.dataset.mode === mode;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
    document.querySelectorAll(".mode-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `${mode}Section`);
    });
    if (mode === "flight") searchFlights();
    if (mode === "train") searchTrains();
    if (mode === "bus") searchBuses(true);
  }

  // ==================== BUS FLOW ====================
  async function searchBuses(keepComparison = false, silent = false) {
    const from = document.getElementById("busFrom").value.trim();
    const to = document.getElementById("busTo").value.trim();
    const date = document.getElementById("busDate").value;
    const platform = state.busPlatformFilter;

    const resultsEl = document.getElementById("busResults");
    if (!silent) {
      resultsEl.innerHTML = `<div class="travel-card">Searching RedBus, Zingbus &amp; AbhiBus...</div>`;
    }
    if (!keepComparison) {
      document.getElementById("busComparisonPanel").classList.add("hidden");
    }

    try {
      const params = new URLSearchParams({ from, to, date, platform });
      const data = await apiGet(`/api/buses/search?${params.toString()}`);
      state.lastBusSearch = data;
      document.getElementById("busSummaryText").textContent =
        `${data.count} buses found (${data.from.city} → ${data.to.city} on ${formatTravelDate(data.travel_date)}) · Filter: ${platform}`;

      if (!data.buses.length) {
        resultsEl.innerHTML = `<div class="travel-card">No buses matched the selected platform filter.</div>`;
        return;
      }

      resultsEl.innerHTML = data.buses
        .map((bus) => {
          const tags = bus.listed_platforms
            .map((p) => `<span class="platform-tag tag-${platformSlug(p)}">${escapeHTML(p)}</span>`)
            .join("");
          const amenities = bus.amenities
            .map((a) => `<span class="amenity-chip">${escapeHTML(a)}</span>`)
            .join("");
          const quickPrices = ["RedBus", "AbhiBus", "Zingbus"]
            .map((p) => {
              const pr = bus.platform_prices?.[p];
              if (!pr) return "";
              if (pr.available === false) return `<span>${escapeHTML(p)}: <em>Sold out</em></span>`;
              return `<span>${escapeHTML(p)}: <strong>${formatINR(pr.final_price)}</strong> (${escapeHTML(bus.seats_available)} seats)</span>`;
            })
            .filter(Boolean)
            .join(" &bull; ");
          const deckNote = bus.has_upper_deck ? "Lower + Upper Deck" : "Lower Deck Seater";

          return `
            <article class="travel-card">
              <div class="bus-card-grid">
                <div>
                  <h3 class="op-title">${escapeHTML(bus.operator)}</h3>
                  <p class="op-sub">${escapeHTML(bus.bus_type)} &bull; <strong>${deckNote}</strong></p>
                  <div>${tags}</div>
                  <div class="amenities-row">${amenities}</div>
                </div>
                <div>
                  <div class="time-block">
                    <span class="time-val">${escapeHTML(bus.departure)}</span>
                    <span class="time-dur">${escapeHTML(bus.duration)}</span>
                    <span class="time-val">${escapeHTML(bus.arrival)}</span>
                  </div>
                  <p class="op-sub" style="margin-top:6px;">
                    <span class="rating-badge">&#9733; ${escapeHTML(bus.rating)}</span>
                    ${escapeHTML(bus.reviews)} reviews &bull; <strong>${escapeHTML(bus.seats_available)}</strong> seats left${bus.has_upper_deck ? ` (${escapeHTML(bus.lower_available_count)} Lower · ${escapeHTML(bus.upper_available_count)} Upper)` : ""} on ${escapeHTML(formatTravelDate(bus.travel_date))}
                  </p>
                </div>
                <div>
                  <div class="price-note">Listed starting fares:</div>
                  <div style="font-size:12px; margin-top:4px; color:#334155;">${quickPrices}</div>
                </div>
                <div class="price-col">
                  <div class="price-note">From (${escapeHTML(bus.best_platform)})</div>
                  <div class="price-big">${formatINR(bus.lowest_price)}</div>
                  <button class="btn btn-primary btn-sm select-bus-btn" data-bus-id="${escapeHTML(bus.id)}" type="button" style="margin-top:8px;">
                    Select Bus &amp; Seats
                  </button>
                </div>
              </div>
            </article>
          `;
        })
        .join("");

      resultsEl.querySelectorAll(".select-bus-btn").forEach((btn) => {
        btn.addEventListener("click", () => openSeatModal(btn.dataset.busId));
      });
    } catch (err) {
      resultsEl.innerHTML = `<div class="travel-card">${escapeHTML(err.message)}</div>`;
    }
  }

  // ==================== BUS SEAT MAP (live availability) ====================
  // The seat map is re-read every 10 s while it is open, so seats sold on RedBus / AbhiBus / Zingbus
  // (or by another customer here) show as Sold. A selected seat that was just sold is removed.
  const SEAT_REFRESH_MS = 4000;
  let seatRefreshId = null;

  function formatTravelDate(iso) {
    if (!iso) return "";
    const d = new Date(`${iso}T00:00:00`);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  }

  function seatBusParams(bus) {
    const date = document.getElementById("busDate").value;
    return new URLSearchParams({ bus_id: bus.id, from: bus.from_city, to: bus.to_city, date });
  }

  function seatTotals(seatMap) {
    const booked = new Set(seatMap.booked_seats || []);
    const held = new Set((seatMap.held_seats || []).filter((s) => !booked.has(s)));
    const ladies = new Set(seatMap.ladies_seats || []);
    const all = [...(seatMap.lower_seats || []), ...(seatMap.upper_seats || [])];
    const sold = all.filter((s) => booked.has(s)).length;
    const pending = all.filter((s) => held.has(s)).length;
    const female = all.filter((s) => !booked.has(s) && !held.has(s) && ladies.has(s)).length;
    return { total: all.length, sold, pending, female, available: all.length - sold, free: all.length - sold - pending - female };
  }

  function showSeatNotice(message) {
    const el = document.getElementById("seatNotice");
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function hideSeatNotice() {
    document.getElementById("seatNotice").classList.add("hidden");
  }

  function stopSeatRefresh() {
    if (seatRefreshId) {
      clearInterval(seatRefreshId);
      seatRefreshId = null;
    }
  }

  function startSeatRefresh() {
    stopSeatRefresh();
    seatRefreshId = setInterval(() => refreshSeatMap(true), SEAT_REFRESH_MS);
  }

  async function refreshSeatMap(silent) {
    const bus = state.selectedBus;
    if (!bus || document.getElementById("seatModal").classList.contains("hidden")) return;
    try {
      const data = await apiGet(`/api/buses/seats?${seatBusParams(bus).toString()}`);
      const map = data.seat_map;
      const sold = new Set([...(map.booked_seats || []), ...(map.held_seats || [])]);
      const lost = state.selectedSeats.filter((s) => sold.has(s));
      state.selectedSeatMap = map;
      if (lost.length) {
        state.selectedSeats = state.selectedSeats.filter((s) => !sold.has(s));
        showSeatNotice(`Seat ${lost.join(", ")} was just booked and removed from your selection. Please choose another seat.`);
      }
      renderBusDecks();
    } catch (err) {
      if (!silent) showSeatNotice(err.message);
    }
  }

  async function openSeatModal(busId) {
    const from = document.getElementById("busFrom").value.trim();
    const to = document.getElementById("busTo").value.trim();
    const date = document.getElementById("busDate").value;

    try {
      const params = new URLSearchParams({ bus_id: busId, from, to, date });
      const data = await apiGet(`/api/buses/seats?${params.toString()}`);
      const bus = data.bus;
      state.selectedBus = bus;
      state.selectedSeatMap = data.seat_map;
      state.selectedSeats = [];
      state.seatPriceFilter = "ALL";
      hideSeatNotice();

      const totals = seatTotals(data.seat_map);
      document.getElementById("seatModalTitle").textContent = `${bus.operator} — Select Seats (INPAND Bus)`;
      const modalDateEl = document.getElementById("seatModalDate");
      if (modalDateEl) {
        modalDateEl.min = todayISO();
        modalDateEl.value = date;
      }
      document.getElementById("seatModalSub").textContent =
        `${formatTravelDate(date)} | ${bus.from_city} → ${bus.to_city} | ${bus.departure} - ${bus.arrival} | ${bus.bus_type}`;

      document.getElementById("boardingSelect").innerHTML = bus.boarding_points
        .map((pt) => `<option value="${escapeHTML(pt)}">${escapeHTML(pt)}</option>`)
        .join("");
      document.getElementById("droppingSelect").innerHTML = bus.dropping_points
        .map((pt) => `<option value="${escapeHTML(pt)}">${escapeHTML(pt)}</option>`)
        .join("");

      document.getElementById("mobileConfirmBtn").onclick = confirmSelectedBus;
      renderBusDecks();
      openModal("seatModal");
      startSeatRefresh();
    } catch (err) {
      alert(err.message);
    }
  }

  const STEERING_WHEEL_SVG = `<svg class="wheel-svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.2"/><path d="M12 14.2V21"/><path d="M3.4 9.5L9.9 11.4"/><path d="M20.6 9.5L14.1 11.4"/></svg>`;

  function renderDeckRows(seats, layout, bookedSet, heldSet, ladiesSet, seatPrice) {
    const seatMap = state.selectedSeatMap;
    const isSleeper = layout === "sleeper_2_1";
    const seatCls = isSleeper ? "sleeper-berth" : "seater-chair";
    const makeBtn = (seat) => {
      const price = (seatMap.seat_fares || {})[seat] ?? seatPrice;
      const sold = bookedSet.has(seat);
      const held = !sold && heldSet.has(seat);
      const female = !sold && !held && ladiesSet.has(seat);
      const selected = state.selectedSeats.includes(seat);
      const kind = sold ? "booked" : held ? "held" : female ? "ladies" : "avail";
      const tag = sold ? "Sold" : held ? "Verifying payment" : selected ? "Selected" : female ? "Female only" : "Available";
      const femaleMark = female ? `<span class="seat-female-tag" aria-hidden="true">&#9792;</span>` : "";
      const sub = sold ? `<span class="seat-fare">Sold</span>` : held ? `<span class="seat-fare">Held</span>` : `<span class="seat-fare">${formatINR(price)}</span>`;
      const priceFilterActive = state.seatPriceFilter !== "ALL" && !sold && !held && Number(price) !== Number(state.seatPriceFilter);
      const shape = isSleeper
        ? `<span class="berth-pillow" aria-hidden="true"></span>`
        : `<span class="chair-back" aria-hidden="true"></span>`;
      return `<button type="button" class="seat-btn ${seatCls} ${kind}${selected ? " selected" : ""}${priceFilterActive ? " seat-dimmed" : ""}" data-seat="${escapeHTML(seat)}" ${sold || held ? "disabled" : ""} aria-pressed="${selected}" title="${escapeHTML(seat)} · ${tag}${sold || held ? "" : " · " + formatINR(price)}">${femaleMark}<span class="seat-code">${escapeHTML(seat)}</span>${sub}${shape}</button>`;
    };
    const empty = "<div></div>";
    const aisle = `<div class="aisle-gap" aria-hidden="true"></div>`;
    const rows = [];
    if (layout === "seater_2_2") {
      for (let i = 0; i < seats.length; i += 4) {
        rows.push(`<div class="deck-row-2-2">${[0, 1].map((k) => (seats[i + k] ? makeBtn(seats[i + k]) : empty)).join("")}${aisle}${[2, 3].map((k) => (seats[i + k] ? makeBtn(seats[i + k]) : empty)).join("")}</div>`);
      }
    } else {
      for (let i = 0; i < seats.length; i += 3) {
        const single = seats[i] ? makeBtn(seats[i]) : empty;
        const d1 = seats[i + 1] ? makeBtn(seats[i + 1]) : empty;
        const d2 = seats[i + 2] ? makeBtn(seats[i + 2]) : empty;
        rows.push(`<div class="deck-row-2-1">${single}${aisle}${d1}${d2}</div>`);
      }
    }
    return `<div class="deck-rows">${rows.join("")}</div>`;
  }

  function renderBusDecks() {
    const seatMap = state.selectedSeatMap;
    if (!seatMap) return;
    const bookedSet = new Set(seatMap.booked_seats || []);
    const heldSet = new Set(seatMap.held_seats || []);
    const ladiesSet = new Set(seatMap.ladies_seats || []);
    const seatPrice = seatMap.redbus_seat_price || state.selectedBus?.lowest_price || 500;
    const totals = seatTotals(seatMap);
    const freeOf = (seats) => seats.filter((s) => !bookedSet.has(s) && !heldSet.has(s)).length;
    const lowerAvail = freeOf(seatMap.lower_seats);
    const upperAvail = freeOf(seatMap.upper_seats);
    const selectedCount = state.selectedSeats.length;

    const userBookedCount = (seatMap.user_booked_seats || []).length;
    const syncNote = userBookedCount > 0 ? ` · ${userBookedCount} booked via RedBus/Zingbus/AbhiBus` : "";
    const activeSeatDate = seatMap.travel_date || document.getElementById("busDate").value;
    document.getElementById("seatSummary").innerHTML =
      `<strong>${totals.available}</strong> of ${totals.total} seats available on ${escapeHTML(formatTravelDate(activeSeatDate))}${escapeHTML(syncNote)}`;
    document.getElementById("seatLegend").innerHTML = `
      <span><i class="seat-dot avail"></i> Available (${totals.free})</span>
      <span><i class="seat-dot ladies"></i> Female (${totals.female})</span>
      <span><i class="seat-dot selected"></i> Selected (${selectedCount})</span>
      ${totals.pending > 0 ? `<span><i class="seat-dot held"></i> Verifying (${totals.pending})</span>` : ""}
      <span><i class="seat-dot booked"></i> Sold (${totals.sold})</span>`;

    const pfBar = document.getElementById("seatPriceFilterBar");
    const uniqueFares = seatMap.unique_fares || [];
    if (pfBar && uniqueFares.length > 0) {
      if (state.seatPriceFilter !== "ALL" && !uniqueFares.includes(Number(state.seatPriceFilter))) {
        state.seatPriceFilter = "ALL";
      }
      pfBar.innerHTML =
        `<span class="pf-label">Seat Price:</span>` +
        `<button type="button" class="price-filter-pill ${state.seatPriceFilter === "ALL" ? "active" : ""}" data-price="ALL">All (${totals.available})</button>` +
        uniqueFares
          .map((p) => {
            const cnt = [...seatMap.lower_seats, ...seatMap.upper_seats].filter(
              (s) => !bookedSet.has(s) && !heldSet.has(s) && Number((seatMap.seat_fares || {})[s] ?? seatPrice) === Number(p)
            ).length;
            return `<button type="button" class="price-filter-pill ${Number(state.seatPriceFilter) === Number(p) ? "active" : ""}" data-price="${p}">${formatINR(p)} (${cnt})</button>`;
          })
          .join("");
      pfBar.classList.remove("hidden");
      pfBar.querySelectorAll(".price-filter-pill").forEach((pill) => {
        pill.addEventListener("click", () => {
          state.seatPriceFilter = pill.dataset.price || "ALL";
          renderBusDecks();
        });
      });
    } else if (pfBar) {
      pfBar.classList.add("hidden");
    }

    const lowerHtml = `
      <div class="deck-box">
        <div class="deck-header">
          <div>
            <div class="deck-title">Lower Deck</div>
            <div class="deck-sub">${lowerAvail} of ${seatMap.lower_seats.length} available</div>
          </div>
          <span class="driver-wheel" title="Driver Cabin">${STEERING_WHEEL_SVG}</span>
        </div>
        ${renderDeckRows(seatMap.lower_seats, seatMap.lower_layout, bookedSet, heldSet, ladiesSet, seatPrice)}
      </div>`;

    const upperHtml = seatMap.has_upper_deck
      ? `
      <div class="deck-box">
        <div class="deck-header">
          <div>
            <div class="deck-title">Upper Deck</div>
            <div class="deck-sub">${upperAvail} of ${seatMap.upper_seats.length} available</div>
          </div>
          <span class="deck-tag">Sleeper</span>
        </div>
        ${renderDeckRows(seatMap.upper_seats, seatMap.upper_layout, bookedSet, heldSet, ladiesSet, seatPrice)}
      </div>`
      : "";

    const container = document.getElementById("busDecksContainer");
    container.innerHTML = lowerHtml + upperHtml;

    const fares = seatMap.seat_fares || {};
    const total = state.selectedSeats.reduce((sum, s) => sum + (fares[s] ?? seatPrice), 0);
    const labelEl = document.getElementById("selectedSeatsLabel");
    labelEl.textContent = selectedCount
      ? `${state.selectedSeats.map((s) => `${s} (${s.startsWith("U") ? "Upper" : "Lower"})`).join(", ")} · Total ${formatINR(total)}`
      : "None (select at least 1 seat)";

    const mobileCount = document.getElementById("mobileSeatCount");
    mobileCount.textContent = selectedCount ? `${selectedCount} seat${selectedCount > 1 ? "s" : ""} · ${formatINR(total)}` : "No seat selected";
    document.getElementById("mobileConfirmBtn").disabled = selectedCount === 0;

    container.querySelectorAll(".seat-btn:not([disabled])").forEach((btn) => {
      btn.addEventListener("click", () => {
        const s = btn.dataset.seat;
        hideSeatNotice();
        if (state.selectedSeats.includes(s)) {
          state.selectedSeats = state.selectedSeats.filter((x) => x !== s);
        } else if (state.selectedSeats.length < 6) {
          state.selectedSeats.push(s);
        } else {
          showSeatNotice("You can select up to 6 seats per booking.");
        }
        renderBusDecks();
      });
    });
  }

  async function confirmSelectedBus() {
    if (!state.selectedBus) return;
    if (!state.selectedSeats.length) {
      alert("Please select at least 1 available seat.");
      return;
    }
    const payload = {
      bus_id: state.selectedBus.id,
      from_city: state.selectedBus.from_city,
      to_city: state.selectedBus.to_city,
      travel_date: document.getElementById("busDate").value,
      selected_seats: state.selectedSeats,
      boarding_point: document.getElementById("boardingSelect").value,
      dropping_point: document.getElementById("droppingSelect").value,
    };

    try {
      const data = await apiPost("/api/buses/confirm", payload);
      state.lastComparison = data;
      closeModal("seatModal");
      renderComparisonPanel(data);
    } catch (err) {
      alert(err.message);
    }
  }

  function renderComparisonPanel(data) {
    const panel = document.getElementById("busComparisonPanel");
    const bus = data.bus;
    const seatDesc = (bus.selected_seat_labels || bus.selected_seats).join(", ");
    document.getElementById("confirmedBusTitle").textContent =
      `${bus.operator} — All Available Prices in RedBus, AbhiBus & Zingbus`;
    document.getElementById("confirmedBusMeta").textContent =
      `${bus.from_city} → ${bus.to_city} | ${bus.travel_date} | Seats: ${seatDesc} (${bus.seat_count} seat${bus.seat_count > 1 ? "s" : ""}) | Boarding: ${bus.boarding_point} | Best Savings: ${formatINR(data.max_savings)}`;

    const cardsEl = document.getElementById("busComparisonCards");
    cardsEl.innerHTML = data.platform_comparisons
      .map((c) => {
        const bestBadge = c.is_cheapest ? `<span class="best-badge">LOWEST PRICE</span>` : "";
        return `
          <div class="platform-compare-card ${c.is_cheapest ? "cheapest" : ""}">
            <div class="pcc-head ${platformSlug(c.platform)}">
              <span>${escapeHTML(c.platform)}</span>
              ${bestBadge}
            </div>
            <div class="pcc-body">
              <div>
                <div class="price-note">${bus.seat_count} seat${bus.seat_count > 1 ? "s" : ""} on ${escapeHTML(formatTravelDate(bus.travel_date))}</div>
                <div class="pcc-total">${formatINR(c.grand_total)}</div>
                <div class="price-note">${formatINR(c.per_seat_price)} per seat &bull; ${escapeHTML(state.selectedSeatMap?.seats_available ?? "")} seats available</div>
              </div>
              <div class="pcc-rows">
                <div class="pcc-row"><span>Base Fare (${bus.seat_count}x)</span><span>${formatINR(c.base_total)}</span></div>
                <div class="pcc-row"><span>Discount (${escapeHTML(c.coupon_code || "OFFER")})</span><span style="color:#15803d;">-${formatINR(c.discount_total)}</span></div>
                <div class="pcc-row"><span>GST &amp; Convenience Fee</span><span>+${formatINR(c.taxes_total)}</span></div>
              </div>
              <div class="pcc-perk">${escapeHTML(c.perk)}</div>
              <div class="price-note">${escapeHTML(c.cancellation_policy)}</div>
              <button type="button" class="btn btn-primary btn-sm book-bus-platform-btn" data-platform="${escapeHTML(c.platform)}" style="margin-top:auto;">
                Book on ${escapeHTML(c.platform)} (${formatINR(c.grand_total)})
              </button>
            </div>
          </div>
        `;
      })
      .join("");

    panel.classList.remove("hidden");
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });

    cardsEl.querySelectorAll(".book-bus-platform-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const plat = btn.dataset.platform;
        const comp = data.platform_comparisons.find((x) => x.platform === plat);
        requireAuthForBooking(() => openBookingModal({
          mode: "bus",
          provider: plat,
          from_location: bus.from_city,
          to_location: bus.to_city,
          travel_date: bus.travel_date,
          passenger_count: bus.seat_count,
          total_price: comp.grand_total,
          title: `Book ${bus.operator} via ${plat}`,
          subtitle: `${bus.from_city} → ${bus.to_city} | Seats: ${seatDesc}`,
          breakdownRows: [
            ["Platform", plat],
            ["Seats Selected", seatDesc],
            ["Boarding", bus.boarding_point],
            ["Dropping", bus.dropping_point],
            ["Base Fare", formatINR(comp.base_total)],
            ["Discount", `-${formatINR(comp.discount_total)}`],
            ["Taxes & Fees", formatINR(comp.taxes_total)],
            ["Total Payable", formatINR(comp.grand_total)],
          ],
          details: { bus, pricing: comp },
        }));
      });
    });
  }

  // ==================== FLIGHT FLOW ====================
  async function searchFlights(silent = false) {
    const from = document.getElementById("flightFrom").value.trim();
    const to = document.getElementById("flightTo").value.trim();
    const date = document.getElementById("flightDate").value;
    const cabin = document.getElementById("flightCabin").value;
    const passengers = document.getElementById("flightPax").value;
    const nonstop = document.getElementById("flightNonstop").checked;
    const airline = state.flightAirlineFilter || "All";
    const portal = state.flightPortalFilter || "All";

    const resultsEl = document.getElementById("flightResults");
    if (!silent) {
      resultsEl.innerHTML = `<div class="travel-card">Searching AirAsia, Air India, IndiGo &amp; all flight websites for ${escapeHTML(from)} to ${escapeHTML(to)}...</div>`;
    }

    try {
      const params = new URLSearchParams({ from, to, date, cabin, passengers, nonstop, airline, portal });
      const data = await apiGet(`/api/flights/search?${params.toString()}`);

      const stripEl = document.getElementById("flightDateStrip");
      if (stripEl && Array.isArray(data.calendar_strip)) {
        stripEl.innerHTML = data.calendar_strip
          .map((d) => `
            <button type="button" class="fare-cal-btn ${d.selected ? "active" : ""}" data-cal-date="${escapeHTML(d.date)}">
              <div class="cal-date">${escapeHTML(d.label)}</div>
              <div class="cal-price">${formatINR(d.lowest_fare)}</div>
            </button>
          `)
          .join("");
        stripEl.querySelectorAll(".fare-cal-btn").forEach((btn) => {
          btn.addEventListener("click", () => {
            syncAllDates(btn.dataset.calDate);
            searchFlights();
          });
        });
      }

      const durMins = (dur) => {
        const m = String(dur || "").match(/(\d+)h\s*(\d+)?m?/i);
        return m ? (Number(m[1]) * 60 + Number(m[2] || 0)) : 9999;
      };
      const flightsSorted = [...(data.flights || [])];
      if (state.flightSort === "fastest") {
        flightsSorted.sort((a, b) => durMins(a.duration) - durMins(b.duration));
      } else if (state.flightSort === "departure") {
        flightsSorted.sort((a, b) => String(a.departure).localeCompare(String(b.departure)));
      } else {
        flightsSorted.sort((a, b) => a.lowest_total_fare - b.lowest_total_fare);
      }

      document.getElementById("flightSummaryText").textContent =
        `${data.count} flights available (${data.from.airport_code} → ${data.to.airport_code} on ${formatTravelDate(data.travel_date)} · ${data.cabin} · ${data.passengers} Traveller${data.passengers > 1 ? "s" : ""})`;

      if (!flightsSorted.length) {
        resultsEl.innerHTML = `<div class="travel-card">No flights match your filter. Try selecting "All Airlines" or unchecking "Non-stop flights only".</div>`;
        return;
      }

      resultsEl.innerHTML = flightsSorted
        .map((f) => {
          const soldOut = f.seats_left < f.passengers;
          const offers = f.portal_prices || [];
          const bestOffer = offers.find((o) => o.portal === f.best_portal) || offers[0] || { portal: "Airline Direct", total_fare: f.total_fare };
          const codeSlug = platformSlug(f.airline_code || "6e");
          const portalTags = offers
            .map((o) => `<button type="button" class="portal-fare-chip ${o.is_cheapest ? "cheapest" : ""} book-flight-portal-btn" data-flight-id="${escapeHTML(f.id)}" data-portal="${escapeHTML(o.portal)}" title="Book via ${escapeHTML(o.portal)} · Coupon: ${escapeHTML(o.coupon_code)}" ${soldOut ? "disabled" : ""}>${escapeHTML(o.portal)}: <strong>${formatINR(o.total_fare)}</strong></button>`)
            .join("");

          return `
            <article class="travel-card">
              <div class="flight-card-grid">
                <div>
                  <div class="airline-head-row">
                    <span class="airline-badge code-${escapeHTML(codeSlug)}">${escapeHTML(f.airline_code || "FL")}</span>
                    <div>
                      <h3 class="op-title">${escapeHTML(f.airline)} <span class="muted">(${escapeHTML(f.flight_number)})</span></h3>
                      <p class="op-sub" style="margin:0;">${escapeHTML(f.aircraft)} &bull; ${escapeHTML(f.cabin)}</p>
                    </div>
                  </div>
                  <div class="amenities-row">
                    <span class="refundable-chip">${escapeHTML(f.refundable || "Partially Refundable")}</span>
                    <span class="amenity-chip">Cabin: ${escapeHTML(f.cabin_baggage)}</span>
                    <span class="amenity-chip">Check-in: ${escapeHTML(f.checkin_baggage)}</span>
                    <span class="amenity-chip">${escapeHTML(f.meal)}</span>
                  </div>
                </div>
                <div>
                  <div class="time-block">
                    <div>
                      <div class="time-val">${escapeHTML(f.departure)}</div>
                      <div class="price-note">${escapeHTML(f.from_code)}</div>
                    </div>
                    <div class="time-dur">${escapeHTML(f.duration)}<br /><small>${escapeHTML(f.stop_info)}</small></div>
                    <div>
                      <div class="time-val">${escapeHTML(f.arrival)}</div>
                      <div class="price-note">${escapeHTML(f.to_code)}</div>
                    </div>
                  </div>
                </div>
                <div>
                  <div class="price-note">Compare portals on ${escapeHTML(formatTravelDate(f.travel_date))} (click portal to book):</div>
                  <div class="portal-fares-wrap">${portalTags}</div>
                  <div class="price-note" style="margin-top:4px;">Seats available across portals: <strong>${escapeHTML(f.seats_left)}</strong></div>
                </div>
                <div class="price-col">
                  <div class="price-note">Best on ${escapeHTML(bestOffer.portal)}</div>
                  <div class="price-big">${formatINR(bestOffer.total_fare)}</div>
                  <button type="button" class="btn btn-primary btn-sm book-flight-btn" data-flight-id="${escapeHTML(f.id)}" data-portal="${escapeHTML(bestOffer.portal)}" style="margin-top:8px;" ${soldOut ? "disabled" : ""}>
                    ${soldOut ? "Sold Out" : `Book (${escapeHTML(bestOffer.portal)})`}
                  </button>
                </div>
              </div>
            </article>
          `;
        })
        .join("");

      const openFlightBooking = (btn) => {
        const flt = data.flights.find((x) => x.id === btn.dataset.flightId);
        const offers = flt.portal_prices || [];
        const offer = offers.find((o) => o.portal === btn.dataset.portal) || { portal: "Airline Direct", total_fare: flt.total_fare, convenience_fee: 0, discount: 0 };
        requireAuthForBooking(() => openBookingModal({
          mode: "flight",
          provider: `${flt.airline} (${flt.flight_number}) · ${offer.portal}`,
          from_location: `${flt.from_city} (${flt.from_code})`,
          to_location: `${flt.to_city} (${flt.to_code})`,
          travel_date: flt.travel_date,
          passenger_count: flt.passengers,
          total_price: offer.total_fare,
          title: `Confirm Flight: ${flt.airline} ${flt.flight_number}`,
          subtitle: `${flt.from_code} ${flt.departure} → ${flt.to_code} ${flt.arrival} (${flt.cabin}) via ${offer.portal}`,
          breakdownRows: [
            ["Website / Portal", offer.portal],
            ["Travel Date", formatTravelDate(flt.travel_date)],
            ["Route", `${flt.from_code} → ${flt.to_code} (${flt.stop_info})`],
            ["Cabin & Travellers", `${flt.cabin} × ${flt.passengers}`],
            ["Base Fare", formatINR(flt.base_fare_per_pax * flt.passengers)],
            ["Taxes & Airport Fees", formatINR(flt.taxes_per_pax * flt.passengers)],
            ["Portal Discount", `-${formatINR(offer.discount || 0)}`],
            ["Total Payable", formatINR(offer.total_fare)],
          ],
          details: { ...flt, selected_portal: offer.portal },
        }));
      };

      resultsEl.querySelectorAll(".book-flight-btn:not([disabled]), .book-flight-portal-btn:not([disabled])").forEach((btn) => {
        btn.addEventListener("click", () => openFlightBooking(btn));
      });
    } catch (err) {
      resultsEl.innerHTML = `<div class="travel-card">${escapeHTML(err.message)}</div>`;
    }
  }

  // ==================== TRAIN (IRCTC) FLOW ====================
  function statusCssClass(status) {
    if (status.startsWith("AVAILABLE")) return "status-avail";
    if (status.startsWith("RAC")) return "status-rac";
    return "status-wl";
  }

  async function searchTrains(silent = false) {
    const from = document.getElementById("trainFrom").value.trim();
    const to = document.getElementById("trainTo").value.trim();
    const date = document.getElementById("trainDate").value;
    const quota = document.getElementById("trainQuota").value;

    const resultsEl = document.getElementById("trainResults");
    const rawEl = document.getElementById("trainRawOutput");
    if (!silent) {
      resultsEl.innerHTML = `<div class="travel-card">Querying IRCTC train list &amp; fares...</div>`;
    }

    try {
      const params = new URLSearchParams({ from, to, date, quota });
      const data = await apiGet(`/api/trains/search?${params.toString()}`);
      state.lastTrains = data.trains;

      const paxCount = Math.max(1, Number(document.getElementById("trainPax")?.value || 1));
      const trainFareForPax = (cls) => (cls.total_fare - cls.irctc_convenience_fee) * paxCount + cls.irctc_convenience_fee;
      const classFilter = state.trainClassFilter || "All";
      const filteredTrains = classFilter === "All"
        ? data.trains
        : data.trains.filter((t) => t.classes.some((c) => c.code === classFilter));

      document.getElementById("trainSummaryText").textContent =
        `${filteredTrains.length} Results for ${data.from.station_code} → ${data.to.station_code} | ${formatTravelDate(data.travel_date)} | Quota: ${data.quota} · ${paxCount} Passenger${paxCount > 1 ? "s" : ""}`;
      rawEl.textContent = data.irctc_output_text;

      if (!filteredTrains.length) {
        resultsEl.innerHTML = `<div class="travel-card">No trains with class <strong>${escapeHTML(classFilter)}</strong> on this route. Select "All Classes".</div>`;
        toggleIrctcView(state.irctcView);
        return;
      }

      resultsEl.innerHTML = filteredTrains
        .map((trn, tIdx) => {
          const flags = trn.running_days_flags || trn.runs_on.map((d) => ({ day: d, runs: true }));
          const runsHtml = flags
            .map((f) => `<span class="day-chip ${f.runs ? "day-on" : "day-off"}" title="${f.runs ? "Runs" : "Does not run"}">${escapeHTML(f.day)}</span>`)
            .join("");
          const visibleClasses = classFilter === "All"
            ? trn.classes
            : trn.classes.filter((c) => c.code === classFilter);
          if (!state.selectedTrainClass[trn.train_number] || !visibleClasses.some((c) => c.code === state.selectedTrainClass[trn.train_number])) {
            state.selectedTrainClass[trn.train_number] = tIdx === 0 && visibleClasses.length ? visibleClasses[0].code : "";
          }
          const activeClassCode = state.selectedTrainClass[trn.train_number];
          const activeClassObj = visibleClasses.find((c) => c.code === activeClassCode) || null;

          const classesHtml = visibleClasses
            .map((cls) => `
              <button type="button" class="irctc-class-box ${cls.code === activeClassCode ? "active" : ""}" data-train="${escapeHTML(trn.train_number)}" data-class="${escapeHTML(cls.code)}">
                <div class="irctc-class-top">
                  <span>${escapeHTML(cls.name)} (${escapeHTML(cls.code)})</span>
                  <span>${formatINR(trainFareForPax(cls))}</span>
                </div>
                <div class="irctc-status ${statusCssClass(cls.status)}">${escapeHTML(cls.status)}</div>
                <div class="price-note" style="margin-top:4px;">${cls.code === activeClassCode ? "Showing 5-day availability below" : "Click for 5-day dates &amp; book"}</div>
              </button>
            `)
            .join("");

          const datesStripHtml = activeClassObj && Array.isArray(activeClassObj.next_dates)
            ? `
              <div class="irctc-dates-strip">
                ${activeClassObj.next_dates.map((nd) => `
                  <div class="irctc-date-box ${nd.date === trn.travel_date ? "selected-date" : ""}">
                    <div class="irctc-date-head">
                      <span>${escapeHTML(nd.label)}</span>
                      <span class="cnf-badge">${escapeHTML(nd.cnf_hint)}</span>
                    </div>
                    <div class="irctc-status ${statusCssClass(nd.status)}">${escapeHTML(nd.status)}</div>
                    <button type="button" class="btn btn-irctc btn-sm irctc-book-date-btn" data-train="${escapeHTML(trn.train_number)}" data-class="${escapeHTML(activeClassObj.code)}" data-book-date="${escapeHTML(nd.date)}" data-book-status="${escapeHTML(nd.status)}" style="height:30px; font-size:12px; margin-top:4px;">
                      Book Now · ${formatINR(trainFareForPax(activeClassObj))}
                    </button>
                  </div>
                `).join("")}
              </div>
            `
            : "";

          return `
            <article class="irctc-train-card">
              <div class="irctc-train-head">
                <div class="irctc-train-title">${escapeHTML(trn.train_name)} (${escapeHTML(trn.train_number)})</div>
                <div class="irctc-runs">${escapeHTML(formatTravelDate(trn.travel_date))} &bull; Runs On: ${runsHtml}</div>
                <button type="button" class="btn btn-outline btn-sm schedule-btn" data-train="${escapeHTML(trn.train_number)}" style="color:#1e3a8a; border-color:#93c5fd;">
                  Train Schedule
                </button>
              </div>
              <div class="irctc-train-body">
                <div class="irctc-route-row">
                  <div>
                    <span class="time-val">${escapeHTML(trn.departure)}</span>
                    <strong> | ${escapeHTML(trn.from_station)} (${escapeHTML(trn.from_code)})</strong>
                  </div>
                  <div class="time-dur">${escapeHTML(trn.duration)} &bull; ${escapeHTML(trn.distance_km)} km</div>
                  <div>
                    <span class="time-val">${escapeHTML(trn.arrival)}</span>
                    <strong> | ${escapeHTML(trn.to_station)} (${escapeHTML(trn.to_code)})</strong>
                  </div>
                </div>
                <div class="irctc-classes-row">${classesHtml}</div>
                ${datesStripHtml}
              </div>
            </article>
          `;
        })
        .join("");

      resultsEl.querySelectorAll(".schedule-btn").forEach((btn) => {
        btn.addEventListener("click", () => openScheduleModal(btn.dataset.train));
      });

      const openTrainBooking = (trainNum, classCode, targetDate, statusText) => {
        const trn = state.lastTrains.find((t) => t.train_number === trainNum);
        const cls = trn?.classes.find((c) => c.code === classCode);
        if (!trn || !cls) return;
        const chosenDate = targetDate || trn.travel_date;
        const chosenStatus = statusText || cls.status;
        const totalTrainFare = trainFareForPax(cls);
        if (chosenDate !== trn.travel_date) {
          syncAllDates(chosenDate);
        }
        requireAuthForBooking(() => openBookingModal({
          mode: "train",
          provider: `IRCTC (${trn.train_number} ${trn.train_name})`,
          from_location: `${trn.from_station} (${trn.from_code})`,
          to_location: `${trn.to_station} (${trn.to_code})`,
          travel_date: chosenDate,
          passenger_count: paxCount,
          total_price: totalTrainFare,
          title: `IRCTC e-Ticket: ${trn.train_number} ${trn.train_name}`,
          subtitle: `${formatTravelDate(chosenDate)} | Class: ${cls.name} (${cls.code}) | Quota: ${trn.quota} | Status: ${chosenStatus}`,
          breakdownRows: [
            ["Journey Date", formatTravelDate(chosenDate)],
            ["Passengers", `${paxCount} Adult${paxCount > 1 ? "s" : ""}`],
            ["Ticket Fare (Base)", formatINR(cls.base_fare * paxCount)],
            ["Reservation Charge", formatINR(cls.reservation_charge * paxCount)],
            ["Superfast Charge", formatINR(cls.superfast_charge * paxCount)],
            ["Tatkal Charge", formatINR(cls.tatkal_charge * paxCount)],
            ["GST (5% AC)", formatINR(cls.gst * paxCount)],
            ["IRCTC Convenience Fee", formatINR(cls.irctc_convenience_fee)],
            ["Total IRCTC Fare", formatINR(totalTrainFare)],
          ],
          details: { train_number: trn.train_number, train_name: trn.train_name, class: cls, quota: trn.quota },
        }));
      };

      resultsEl.querySelectorAll(".irctc-class-box").forEach((btn) => {
        btn.addEventListener("click", () => {
          const trainNum = btn.dataset.train;
          const clsCode = btn.dataset.class;
          state.selectedTrainClass[trainNum] = clsCode;
          searchTrains(true);
        });
      });

      resultsEl.querySelectorAll(".irctc-book-date-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          openTrainBooking(btn.dataset.train, btn.dataset.class, btn.dataset.bookDate, btn.dataset.bookStatus);
        });
      });

      toggleIrctcView(state.irctcView);
    } catch (err) {
      resultsEl.innerHTML = `<div class="travel-card">${escapeHTML(err.message)}</div>`;
    }
  }

  function openScheduleModal(trainNumber) {
    const trn = state.lastTrains.find((t) => t.train_number === trainNumber);
    if (!trn) return;
    document.getElementById("scheduleTitle").textContent = `${trn.train_number} — ${trn.train_name}`;
    document.getElementById("scheduleSub").textContent = `${trn.from_code} → ${trn.to_code} | Distance: ${trn.distance_km} km`;
    document.getElementById("scheduleTableBody").innerHTML = trn.schedule
      .map((s) => `
        <tr>
          <td>${escapeHTML(s.stn)}</td>
          <td>${escapeHTML(s.arr)}</td>
          <td>${escapeHTML(s.dep)}</td>
          <td>${escapeHTML(s.halt)}</td>
          <td>Day ${escapeHTML(s.day)}</td>
          <td>${escapeHTML(s.km)} km</td>
        </tr>
      `)
      .join("");
    openModal("scheduleModal");
  }

  function toggleIrctcView(view) {
    state.irctcView = view;
    document.querySelectorAll("[data-irctc-view]").forEach((b) => {
      b.classList.toggle("active", b.dataset.irctcView === view);
    });
    document.getElementById("trainResults").classList.toggle("hidden", view !== "cards");
    document.getElementById("trainRawOutput").classList.toggle("hidden", view !== "raw");
  }

  // ==================== PAYMENT & BOOKING MODAL ====================
  // Flow (UPI only, no payment gateway):
  //  1. Initiate -> PENDING_PAYMENT booking (no PNR, no seats locked) and the payment popup.
  //  2. Approve & Pay -> /api/payments/send -> AWAITING_UPI_PAYMENT. The customer's UPI app opens with
  //     the amount and the merchant UPI ID filled in (Android app intent; elsewhere the UPI link).
  //  3. The customer pays in the UPI app and enters the UPI transaction ID (UTR) -> PAYMENT_SUBMITTED.
  //  4. The merchant checks the bank account on /admin.html and verifies the amount -> CONFIRMED.
  //     Nothing on this page can confirm a booking.
  const PAYMENT_POLL_MS = 1500;
  const PAY_BADGE = {
    GPay: { cls: "pay-gpay", text: "G" },
    PhonePe: { cls: "pay-phonepe", text: "Pe" },
    Paytm: { cls: "pay-paytm", text: "Pt" },
    BHIM: { cls: "pay-bhim", text: "BH" },
    UPI: { cls: "pay-upi", text: "UPI" },
  };

  function isAndroid() {
    return /Android/i.test(navigator.userAgent || "");
  }

  function formatElapsed(ms) {
    const total = Math.floor(ms / 1000);
    const m = Math.floor(total / 60);
    const s = String(total % 60).padStart(2, "0");
    return m > 0 ? `${m}m ${s}s` : `${total}s`;
  }

  function paymentInfoFrom(booking, n) {
    const d = booking.details || {};
    return {
      app: n?.payment_app || booking.payment_method || "UPI",
      upi: n?.entered_upi || d.entered_upi || "",
      merchant: n?.site_portal || booking.provider || "",
      reqId: n?.payment_request_id || d.payment_request_id || "",
      amount: booking.total_price,
      route: `${booking.from_location || ""} → ${booking.to_location || ""} (${booking.travel_date || ""})`,
    };
  }

  function selectPaymentMethod(method) {
    state.paymentMethod = method;
    document.querySelectorAll("#paymentMethodGrid .pay-opt").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.pay === method);
    });
    const upiGroup = document.getElementById("upiInputGroup");
    upiGroup.classList.remove("hidden");
    const meta = PAYMENT_PLACEHOLDERS[method] || PAYMENT_PLACEHOLDERS.UPI;
    document.getElementById("upiInputLabel").textContent = meta.label;
    document.getElementById("upiIdInput").placeholder = meta.placeholder;
  }

  function openBookingModal(ctx) {
    stopPaymentPolling();
    state.pendingBooking = ctx;
    state.activeBookingId = null;
    if (state.currentUser) {
      const nameEl = document.getElementById("passengerName");
      const contactEl = document.getElementById("passengerContact");
      if (nameEl) nameEl.value = state.currentUser.full_name || nameEl.value;
      if (contactEl) contactEl.value = state.currentUser.email || state.currentUser.phone || contactEl.value;
    }
    document.getElementById("bookingModalTitle").textContent = ctx.title;
    document.getElementById("bookingModalSub").textContent = ctx.subtitle;
    document.getElementById("bookingFareBreakdown").innerHTML = ctx.breakdownRows
      .map(([k, v], i) => {
        const bold = i === ctx.breakdownRows.length - 1
          ? "font-weight:800; font-size:15px; border-top:1px solid #cbd5e1; padding-top:6px; margin-top:4px;"
          : "";
        return `<div class="pcc-row" style="${bold}"><span>${escapeHTML(k)}</span><span>${escapeHTML(v)}</span></div>`;
      })
      .join("");
    document.getElementById("bookingErrorBox").classList.add("hidden");
    document.getElementById("paymentPendingBox").classList.add("hidden");
    document.getElementById("bookingReceipt").classList.add("hidden");
    document.getElementById("bookingConfirmForm").classList.remove("hidden");
    document.getElementById("completeBookingBtn").textContent =
      `Send Payment Request (${formatINR(ctx.total_price)}) & Book`;
    selectPaymentMethod(state.paymentMethod || "GPay");
    openModal("bookingModal");
  }

  function ticketEmailLine(b) {
    const mail = b.details?.ticket_email;
    if (!mail || !mail.to || !mail.to.length) return "";
    if (mail.mode === "failed") {
      return `<div><strong>Email:</strong> We could not email your ticket. Keep your PNR: ${escapeHTML(b.pnr)}</div>`;
    }
    return `<div><strong>Ticket details emailed to:</strong> ${escapeHTML(mail.to.join(", "))}</div>`;
  }

  async function renderConfirmedReceipt(b) {
    stopPaymentPolling();
    closeModal("upiRequestSheet");
    document.getElementById("bookingConfirmForm").classList.add("hidden");
    document.getElementById("paymentPendingBox").classList.add("hidden");
    const synced = (b.synced_sites || []).join(", ");
    const paidFrom = b.details?.entered_upi || "";
    const receipt = document.getElementById("bookingReceipt");
    receipt.innerHTML = `
      <h4 style="margin:0 0 8px; color:#15803d;">Payment Verified — Ticket Confirmed &amp; PNR Generated!</h4>
      <div><strong>PNR / Ticket ID:</strong> ${escapeHTML(b.pnr)}</div>
      <div><strong>Booked On:</strong> ${escapeHTML(b.provider)} (${escapeHTML(b.mode.toUpperCase())})</div>
      <div><strong>Route:</strong> ${escapeHTML(b.from_location)} → ${escapeHTML(b.to_location)} (${escapeHTML(b.travel_date)})</div>
      <div><strong>Passenger:</strong> ${escapeHTML(b.passenger_name)} (Count: ${escapeHTML(b.passenger_count)})</div>
      <div><strong>Paid via:</strong> ${escapeHTML(b.payment_method)}${paidFrom ? ` (${escapeHTML(paidFrom)})` : ""} &bull; <strong>UPI Ref (UTR):</strong> ${escapeHTML(b.details?.utr || b.payment_ref)}</div>
      <div><strong>Amount Paid:</strong> ${formatINR(b.total_price)}</div>
      ${ticketEmailLine(b)}
      <div class="sync-banner">
        &#10004; Cross-Site Sync: Ticket locked &amp; marked booked across <strong>${escapeHTML(synced)}</strong>.
      </div>
    `;
    receipt.classList.remove("hidden");
    await refreshBookingsCount();

    if (b.mode === "bus") {
      document.getElementById("busComparisonPanel").classList.add("hidden");
      await searchBuses(false);
    } else if (b.mode === "flight") {
      await searchFlights();
    } else if (b.mode === "train") {
      await searchTrains();
    }
  }

  // Payment popup. "Approve & Pay" sends the request to the customer's UPI app.
  function openUpiRequestSheet(booking, notification) {
    const info = paymentInfoFrom(booking, notification);
    state.activeBookingId = booking.booking_id;

    const badge = document.getElementById("upiSheetBadge");
    const meta = PAY_BADGE[info.app] || PAY_BADGE.UPI;
    badge.className = `pay-badge ${meta.cls}`;
    badge.textContent = meta.text;
    document.getElementById("upiSheetApp").textContent = `${info.app} · UPI payment`;
    document.getElementById("upiSheetAmount").textContent = formatINR(info.amount);
    document.getElementById("upiSheetMerchant").textContent = info.merchant;
    document.getElementById("upiSheetPayerLabel").textContent = "Your UPI ID";
    document.getElementById("upiSheetPayer").textContent = info.upi || "—";
    document.getElementById("upiSheetReqId").textContent = info.reqId || "—";
    document.getElementById("upiSheetRoute").textContent = info.route;

    const err = document.getElementById("upiSheetError");
    err.textContent = "";
    err.classList.add("hidden");

    const approve = document.getElementById("upiApproveBtn");
    approve.disabled = false;
    approve.textContent = `Approve & Pay ${formatINR(info.amount)}`;
    document.getElementById("upiDeclineBtn").disabled = false;
    loadSheetQr(booking.booking_id);
    openModal("upiRequestSheet");
  }

  function renderQrPayload(hostEl, res) {
    if (!hostEl) return false;
    if (res.png_data_uri) {
      hostEl.innerHTML = "";
      const img = document.createElement("img");
      img.src = res.png_data_uri;
      img.alt = "Scan UPI QR";
      hostEl.appendChild(img);
      return true;
    }
    if (res.svg) {
      hostEl.innerHTML = res.svg;
      return true;
    }
    return false;
  }

  async function loadSheetQr(bookingId) {
    const box = document.getElementById("upiSheetQrBox");
    const qrHost = document.getElementById("upiSheetQr");
    const vpaEl = document.getElementById("upiSheetQrVpa");
    const warnEl = document.getElementById("upiSheetSelfPayNote");
    if (!box || !qrHost) return;
    box.classList.add("hidden");
    qrHost.innerHTML = "";
    if (warnEl) {
      warnEl.textContent = "";
      warnEl.classList.add("hidden");
    }
    try {
      const res = await apiGet(`/api/payments/qr?ref=${encodeURIComponent(bookingId)}`);
      if (renderQrPayload(qrHost, res)) {
        if (vpaEl && res.merchant_vpa) {
          vpaEl.textContent = res.amount_prefilled_in_qr
            ? res.merchant_vpa
            : `${res.merchant_vpa} (Amount: ${formatINR(res.amount)})`;
        }
        if (warnEl && res.self_pay_warning) {
          warnEl.textContent =
            `Note: You entered ${res.payer_upi}, which is the same as the receiving UPI ID (${res.merchant_vpa}). UPI apps block paying yourself — scan from another UPI account or change TRAVEL_HUB_MERCHANT_VPA.`;
          warnEl.classList.remove("hidden");
        }
        box.classList.remove("hidden");
      }
    } catch {
      // QR optional fallback if unavailable
    }
  }

  // On Android the UPI app opens directly; elsewhere the payment details page opens in a new window.
  function openPaymentRequestApp(links, popup) {
    if (isAndroid() && links.android_intent) {
      if (popup) popup.close();
      window.location.href = links.android_intent;
      return;
    }
    if (popup && !popup.closed) {
      popup.location.href = links.sandbox_url;
    } else {
      window.open(links.sandbox_url, "_blank");
    }
  }

  async function sendPaymentRequest(bookingId) {
    const popup = isAndroid() ? null : window.open("about:blank", "_blank");
    try {
      const res = await apiPost("/api/payments/send", { booking_id: bookingId });
      openPaymentRequestApp(res.upi_app, popup);
      return res;
    } catch (e) {
      if (popup) popup.close();
      throw e;
    }
  }

  async function approveUpiRequest(bookingId) {
    if (!bookingId) return;
    const approve = document.getElementById("upiApproveBtn");
    const decline = document.getElementById("upiDeclineBtn");
    const err = document.getElementById("upiSheetError");
    const label = approve.textContent;
    approve.disabled = true;
    decline.disabled = true;
    approve.textContent = "Opening your UPI app…";
    err.classList.add("hidden");
    try {
      const res = await sendPaymentRequest(bookingId);
      closeModal("upiRequestSheet");
      showAwaitingUI(res.booking, res.upi_app);
      startPaymentPolling(bookingId);
    } catch (e) {
      approve.disabled = false;
      decline.disabled = false;
      approve.textContent = label;
      err.textContent = e.message;
      err.classList.remove("hidden");
    }
  }

  async function declineUpiRequest(bookingId, reason) {
    if (!bookingId) return;
    if (reason === "cancelled" && !window.confirm("Cancel this payment? No ticket will be booked.")) return;
    try {
      await apiPost("/api/payments/decline", { booking_id: bookingId, reason });
    } catch (e) {
      const err = document.getElementById("upiSheetError");
      err.textContent = e.message;
      err.classList.remove("hidden");
      return;
    }
    stopPaymentPolling();
    closeModal("upiRequestSheet");
    showPaymentStoppedUI(reason);
    await refreshBookingsCount();
  }

  function showPaymentStoppedUI(reason) {
    const box = document.getElementById("paymentPendingBox");
    const msg = {
      cancelled: "You cancelled this payment.",
      payment_not_received: "We could not find this payment in our bank account, so the booking was not confirmed. If you paid, contact support with your UPI transaction ID.",
    }[reason] || "The payment was declined or not completed.";
    box.innerHTML = `
      <strong style="font-size:15px; color:#b91c1c;">Payment not completed</strong>
      <div class="price-note" style="margin-top:6px;">${escapeHTML(msg)} No ticket was booked and no seats were locked.</div>
      <div class="pending-actions">
        ${state.pendingBooking ? `<button id="retryBookingBtn" type="button" class="btn btn-primary btn-sm">Try again</button>` : ""}
      </div>
    `;
    box.classList.remove("hidden");
    document.getElementById("bookingConfirmForm").classList.add("hidden");
    document.getElementById("bookingReceipt").classList.add("hidden");
    const retry = document.getElementById("retryBookingBtn");
    if (retry) retry.addEventListener("click", () => openBookingModal(state.pendingBooking));
  }

  // Checkout QR code carries a universal scannable UPI link.
  async function loadPaymentQr(bookingId) {
    const box = document.getElementById("upiQrBox");
    const qrHost = document.getElementById("upiQr");
    if (!box || !qrHost) return;
    try {
      const res = await apiGet(`/api/payments/qr?ref=${encodeURIComponent(bookingId)}`);
      if (renderQrPayload(qrHost, res)) {
        const warnEl = document.getElementById("upiQrSelfWarn");
        if (warnEl) {
          if (res.self_pay_warning) {
            warnEl.textContent =
              `Tip: Paying from ${res.payer_upi} to the same ID (${res.merchant_vpa}) may be blocked by GPay — pay from another UPI account or set a different TRAVEL_HUB_MERCHANT_VPA.`;
            warnEl.classList.remove("hidden");
          } else {
            warnEl.classList.add("hidden");
          }
        }
        box.classList.remove("hidden");
      }
    } catch {
      // The Open link still works on a phone; keep the screen usable.
    }
  }

  // Shown after Approve & Pay: the customer pays in their UPI app, then enters the UTR.
  function showAwaitingUI(booking, links) {
    const box = document.getElementById("paymentPendingBox");
    const openHref = isAndroid() && links.android_intent ? links.android_intent : links.upi_uri;
    box.innerHTML = `
      <div class="pending-head">
        <div class="pending-spinner"></div>
        <div>
          <strong style="font-size:15px; color:#1e3a8a;">Pay ${formatINR(booking.total_price)} in ${escapeHTML(links.app)}</strong>
          <div class="price-note">Pay to UPI ID <strong>${escapeHTML(links.merchant_vpa)}</strong> for ${escapeHTML(links.merchant)}</div>
        </div>
      </div>
      <div class="pending-actions">
        <a id="openOrScanUpiBtn" class="btn btn-primary btn-sm" href="${escapeHTML(openHref)}" style="text-decoration:none;">Open or Scan in UPI app to pay (${escapeHTML(links.app)})</a>
        <button id="cancelPaymentBtn" type="button" class="btn btn-outline btn-sm" style="color:#1e40af; border-color:#93c5fd;">CANCEL</button>
      </div>
      <div id="upiQrBox" class="upi-qr-box hidden">
        <div id="upiQr" class="upi-qr"></div>
        <div class="price-note" style="margin-top:8px;">Open or Scan in UPI app (${escapeHTML(links.app)} / GPay / PhonePe / Paytm / BHIM) on your phone. It has the exact UPI ID and amount.</div>
        <div id="upiQrSelfWarn" class="auth-context-banner hidden" style="margin-top:8px; font-size:12px;"></div>
      </div>
      <div class="utr-box">
        <label for="utrInput">After paying, enter the UPI transaction ID (UTR) shown in ${escapeHTML(links.app)}</label>
        <div class="utr-row">
          <input id="utrInput" type="text" inputmode="text" autocomplete="off" placeholder="e.g. 412345678901" maxlength="22" />
          <button id="submitUtrBtn" type="button" class="btn btn-primary btn-sm">Submit</button>
        </div>
        <div id="utrError" class="error-box hidden"></div>
      </div>
      <div id="pendingTimerText" class="pending-timer" style="font-size:13px; color:#78350f;">Waiting for your payment…</div>
      <div class="price-note">Your ticket is confirmed after we verify the payment. There is no time limit.</div>
    `;
    box.classList.remove("hidden");
    document.getElementById("cancelPaymentBtn").addEventListener("click", () => declineUpiRequest(booking.booking_id, "cancelled"));
    document.getElementById("submitUtrBtn").addEventListener("click", () => submitUtr(booking.booking_id));
    loadPaymentQr(booking.booking_id);
    document.getElementById("utrInput").addEventListener("keydown", (e) => { if (e.key === "Enter") submitUtr(booking.booking_id); });
  }

  async function submitUtr(bookingId) {
    const input = document.getElementById("utrInput");
    const err = document.getElementById("utrError");
    const btn = document.getElementById("submitUtrBtn");
    const utr = (input?.value || "").replace(/\s+/g, "").toUpperCase();
    err.classList.add("hidden");
    if (!/^[A-Z0-9]{10,22}$/.test(utr)) {
      err.textContent = "Enter the UPI transaction ID (UTR) from your UPI app, usually 12 digits.";
      err.classList.remove("hidden");
      return;
    }
    btn.disabled = true;
    try {
      const res = await apiPost("/api/payments/submit-utr", { booking_id: bookingId, utr });
      showSubmittedUI(res.booking, utr);
    } catch (e) {
      btn.disabled = false;
      err.textContent = e.message;
      err.classList.remove("hidden");
    }
  }

  function showSubmittedUI(booking, utr) {
    const box = document.getElementById("paymentPendingBox");
    box.innerHTML = `
      <div class="pending-head">
        <div class="pending-spinner"></div>
        <div>
          <strong style="font-size:15px; color:#92400e;">Payment reference received</strong>
          <div class="price-note">UTR <strong>${escapeHTML(utr)}</strong> for ${formatINR(booking.total_price)} is waiting for verification.</div>
        </div>
      </div>
      <div id="pendingTimerText" class="pending-timer" style="font-size:13px; color:#78350f;">Waiting for verification…</div>
      <div class="price-note">
        We check the payment in our bank account and then confirm your ticket. This page updates automatically. There is no time limit.
      </div>
    `;
    box.classList.remove("hidden");
    startPaymentPolling(booking.booking_id);
  }

  function showPaymentPendingUI(booking, notification) {
    stopPaymentPolling();
    state.activeBookingId = booking.booking_id;
    const info = paymentInfoFrom(booking, notification);
    document.getElementById("bookingConfirmForm").classList.add("hidden");
    document.getElementById("bookingReceipt").classList.add("hidden");

    const pendingBox = document.getElementById("paymentPendingBox");
    pendingBox.innerHTML = `
      <div class="pending-head">
        <div class="pending-spinner"></div>
        <div>
          <strong style="font-size:15px; color:#92400e;">Approve the payment to continue</strong>
          <div class="price-note">
            ${formatINR(info.amount)} via <strong>${escapeHTML(info.app)}</strong>${info.reqId ? ` · ${escapeHTML(info.reqId)}` : ""}
          </div>
        </div>
      </div>
      <div class="price-note">
        Tap <strong>Approve &amp; Pay</strong> to open your UPI app with the amount filled in. Your ticket is confirmed only after the payment is verified.
      </div>
      <div class="pending-actions">
        <button id="reopenRequestBtn" type="button" class="btn btn-primary btn-sm">Open payment</button>
        <button id="cancelPaymentBtn" type="button" class="btn btn-outline btn-sm" style="color:#b91c1c; border-color:#ef4444;">CANCEL</button>
      </div>
    `;
    pendingBox.classList.remove("hidden");
    document.getElementById("reopenRequestBtn").addEventListener("click", () => openUpiRequestSheet(booking, notification));
    document.getElementById("cancelPaymentBtn").addEventListener("click", () => declineUpiRequest(booking.booking_id, "cancelled"));
    openUpiRequestSheet(booking, notification);
    startPaymentPolling(booking.booking_id);
  }

  // Waits until CONFIRMED or PAYMENT_DECLINED. There is deliberately no time cap.
  function startPaymentPolling(bookingId) {
    stopPaymentPolling();
    const token = state.pollToken;
    const startedAt = Date.now();
    let busy = false;

    const updateTimer = () => {
      const t = document.getElementById("pendingTimerText");
      if (t) t.textContent = `${t.dataset.label || t.textContent.split(" · ")[0].replace(/\s*\d+m? ?\d*s? elapsed$/, "")} · ${formatElapsed(Date.now() - startedAt)} elapsed`;
    };
    updateTimer();

    state.pollTimerId = setInterval(async () => {
      if (token !== state.pollToken || busy) return;
      busy = true;
      try {
        const res = await apiGet(`/api/bookings/status?booking_id=${encodeURIComponent(bookingId)}`);
        if (token !== state.pollToken) return;
        const b = res.booking;
        if (b && b.status === "CONFIRMED") {
          await renderConfirmedReceipt(b);
          return;
        }
        if (b && b.status === "PAYMENT_DECLINED") {
          stopPaymentPolling();
          closeModal("upiRequestSheet");
          showPaymentStoppedUI(b.details?.decline_reason || "declined");
          return;
        }
      } catch {
        // Transient network error: keep waiting.
      } finally {
        busy = false;
      }
      if (token === state.pollToken) updateTimer();
    }, PAYMENT_POLL_MS);
  }

  async function submitBooking(e) {
    e.preventDefault();
    if (!state.pendingBooking) return;
    const ctx = state.pendingBooking;
    const passengerName = document.getElementById("passengerName").value.trim() || "Traveller";
    const contact = document.getElementById("passengerContact").value.trim();
    const errBox = document.getElementById("bookingErrorBox");
    errBox.classList.add("hidden");

    const method = state.paymentMethod;
    const upiId = document.getElementById("upiIdInput").value.trim();
    if (!/^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$/.test(upiId)) {
      errBox.textContent = `Please enter a valid ${method} UPI ID (e.g. yourname@okicici).`;
      errBox.classList.remove("hidden");
      return;
    }

    const submitBtn = document.getElementById("completeBookingBtn");
    const submitLabel = submitBtn.textContent;
    submitBtn.disabled = true;
    submitBtn.textContent = "Creating payment…";
    try {
      const res = await apiPost("/api/bookings/initiate", {
        mode: ctx.mode,
        provider: ctx.provider,
        from_location: ctx.from_location,
        to_location: ctx.to_location,
        travel_date: ctx.travel_date,
        passenger_name: passengerName,
        passenger_count: ctx.passenger_count,
        total_price: ctx.total_price,
        payment_method: method,
        payment_account: upiId,
        details: { ...ctx.details, contact },
      });
      submitBtn.disabled = false;
      submitBtn.textContent = submitLabel;
      await refreshBookingsCount();
      showPaymentPendingUI(res.booking, res.notification);
    } catch (err) {
      submitBtn.disabled = false;
      submitBtn.textContent = submitLabel;
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  }

  async function refreshBookingsCount() {
    try {
      const data = await apiGet("/api/bookings");
      document.getElementById("bookingsCount").textContent = String(data.bookings.length);
      return data.bookings;
    } catch {
      return [];
    }
  }

  async function openMyBookings() {
    const bookings = await refreshBookingsCount();
    const listEl = document.getElementById("bookingsHistoryList");
    if (!bookings.length) {
      listEl.innerHTML = `<p class="muted">No bookings yet. Search and book a Bus, Flight, or IRCTC Train ticket to see it here.</p>`;
    } else {
      listEl.innerHTML = bookings
        .map((b) => {
          const isPending = ["PENDING_PAYMENT", "AWAITING_UPI_PAYMENT", "PAYMENT_SUBMITTED"].includes(b.status);
          const isDeclined = b.status === "PAYMENT_DECLINED";
          const synced = (b.synced_sites || []).join(", ");
          const statusBadge = isPending
            ? `<span class="badge badge-pending">WAIT FOR PAYMENT CONFIRMATION</span>`
            : isDeclined
              ? `<span class="badge" style="background:#fee2e2; color:#b91c1c;">PAYMENT DECLINED</span>`
              : `<span class="badge badge-success">CONFIRMED</span>`;
          const pnrText = isPending ? "PNR: Pending Payment" : isDeclined ? "No ticket (payment not completed)" : b.pnr;
          return `
            <div class="history-item">
              <div>
                <strong>${escapeHTML(pnrText)}</strong> &bull; <span class="badge badge-info">${escapeHTML(b.mode.toUpperCase())}</span> ${statusBadge}
                <div style="font-size:13px; margin-top:2px;">${escapeHTML(b.provider)} &mdash; ${escapeHTML(b.from_location)} → ${escapeHTML(b.to_location)}</div>
                <div class="price-note">Date: ${escapeHTML(b.travel_date)} | Passenger: ${escapeHTML(b.passenger_name)} | Method: ${escapeHTML(b.payment_method || "UPI")} (${escapeHTML(b.details?.entered_upi || b.details?.payment_account_masked || "")}) ${b.payment_ref ? `| ${escapeHTML(b.payment_ref)}` : ""}</div>
                ${b.status === "CONFIRMED" && synced ? `<div class="price-note" style="color:#1e40af;">Synced across: ${escapeHTML(synced)}</div>` : ""}
              </div>
              <div style="text-align:right;">
                <div class="price-big" style="font-size:18px;">${formatINR(b.total_price)}</div>
                ${isPending ? `<button type="button" class="btn btn-primary btn-sm resume-pay-btn" data-booking-id="${escapeHTML(b.booking_id)}" style="margin-top:6px;">Open Payment Request</button>` : ""}
              </div>
            </div>
          `;
        })
        .join("");

      listEl.querySelectorAll(".resume-pay-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const bk = bookings.find((x) => x.booking_id === btn.dataset.bookingId);
          if (!bk) return;
          closeModal("myBookingsModal");
          document.getElementById("bookingModalTitle").textContent = `Pending Payment: ${bk.provider}`;
          document.getElementById("bookingModalSub").textContent = `${bk.from_location} → ${bk.to_location} (${bk.travel_date})`;
          document.getElementById("bookingFareBreakdown").innerHTML =
            `<div class="pcc-row"><span>Total Payable</span><span><strong>${formatINR(bk.total_price)}</strong></span></div>`;
          document.getElementById("bookingErrorBox").classList.add("hidden");
          openModal("bookingModal");
          showPaymentPendingUI(bk, {
            payment_app: bk.payment_method,
            entered_upi: bk.details?.entered_upi || "",
            account_display: bk.details?.entered_upi || bk.details?.payment_account_masked || "",
            upi_collect_uri: bk.details?.upi_collect_uri || "",
            payment_request_id: bk.details?.payment_request_id || "",
            site_portal: bk.provider,
          });
        });
      });
    }
    openModal("myBookingsModal");
  }

  // ==================== AUTH (LOGIN, CREATE ACCOUNT, FORGOT PASSWORD OTP) ====================
  function updateAuthUI() {
    const greeting = document.getElementById("userGreetingPill");
    const loginBtn = document.getElementById("openLoginBtn");
    const logoutBtn = document.getElementById("logoutBtn");
    const managerBtn = document.getElementById("openManagerBtn");
    if (managerBtn) managerBtn.classList.toggle("hidden", !(state.currentUser && state.currentUser.role === "manager"));
    if (!greeting || !loginBtn || !logoutBtn) return;
    if (state.currentUser) {
      const roleTag = state.currentUser.role && state.currentUser.role !== "customer"
        ? ` [${state.currentUser.role}]` : "";
      greeting.textContent = `${state.currentUser.full_name} (${state.currentUser.phone})${roleTag}`;
      greeting.classList.remove("hidden");
      loginBtn.classList.add("hidden");
      logoutBtn.classList.remove("hidden");
    } else {
      greeting.classList.add("hidden");
      loginBtn.classList.remove("hidden");
      logoutBtn.classList.add("hidden");
    }
  }

  function setAuthSession(user, token) {
    state.currentUser = user || null;
    state.authToken = token || "";
    if (state.authToken) {
      localStorage.setItem("inpand_auth_token", state.authToken);
    } else {
      localStorage.removeItem("inpand_auth_token");
    }
    updateAuthUI();
  }

  async function refreshAuthSession() {
    try {
      const data = await apiGet("/api/auth/me");
      if (data.authenticated && data.user) {
        state.currentUser = data.user;
      } else {
        setAuthSession(null, "");
      }
    } catch {
      state.currentUser = null;
    }
    updateAuthUI();
  }

  function clearAuthFeedback() {
    const err = document.getElementById("authErrorBox");
    const ok = document.getElementById("authSuccessBox");
    if (err) { err.textContent = ""; err.classList.add("hidden"); }
    if (ok) { ok.textContent = ""; ok.classList.add("hidden"); }
  }

  function showAuthError(msg) {
    const err = document.getElementById("authErrorBox");
    const ok = document.getElementById("authSuccessBox");
    if (ok) ok.classList.add("hidden");
    if (err) { err.textContent = msg; err.classList.remove("hidden"); }
  }

  function showAuthSuccess(msg) {
    const err = document.getElementById("authErrorBox");
    const ok = document.getElementById("authSuccessBox");
    if (err) err.classList.add("hidden");
    if (ok) { ok.textContent = msg; ok.classList.remove("hidden"); }
  }

  function switchAuthView(view, contextMsg = "") {
    clearAuthFeedback();
    const titleEl = document.getElementById("authModalTitle");
    const subEl = document.getElementById("authModalSub");
    const ctxEl = document.getElementById("authContextBanner");
    document.getElementById("authLoginView").classList.toggle("hidden", view !== "login");
    document.getElementById("authRegisterView").classList.toggle("hidden", view !== "register");
    document.getElementById("authForgotView").classList.toggle("hidden", view !== "forgot");

    if (contextMsg) {
      ctxEl.textContent = contextMsg;
      ctxEl.classList.remove("hidden");
    } else {
      ctxEl.classList.add("hidden");
    }

    if (view === "login") {
      titleEl.textContent = "Login to Book Ticket";
      subEl.textContent = "Sign in to continue booking buses, flights, or IRCTC trains";
    } else if (view === "register") {
      titleEl.textContent = "Create Account";
      subEl.textContent = "Register with your mobile number & email to book tickets";
      updateRoleNotice();
      loadRoleInfo();
    } else if (view === "forgot") {
      titleEl.textContent = "Forgot Password";
      subEl.textContent = "Enter your registered phone number to view your email & get an OTP";
      document.getElementById("forgotOtpSection").classList.add("hidden");
    }
  }

  // Account type dropdown: tells the person what the chosen type means before they submit.
  async function loadRoleInfo() {
    try {
      const info = await apiGet("/api/auth/role-info");
      state.hasManager = !!info.has_manager;
    } catch {
      state.hasManager = true; // unknown: do not claim this is the first manager
    }
    const mgrOpt = document.querySelector('#regRole option[value="manager"]');
    if (mgrOpt) mgrOpt.textContent = state.hasManager ? "Manager" : "Manager (first manager of INPAND Bus)";
    updateRoleNotice();
  }

  function updateRoleNotice() {
    const el = document.getElementById("regRoleNotice");
    const select = document.getElementById("regRole");
    if (!el || !select) return;
    const role = select.value;
    let text;
    if (role === "manager" && !state.hasManager) {
      text = "No manager exists yet. This account will be created as the FIRST MANAGER of INPAND Bus. It is active immediately and can approve staff accounts.";
    } else if (role === "manager") {
      text = "Manager account: active immediately. Managers approve staff accounts from the Manager Panel.";
    } else if (role === "staff") {
      text = "Staff account: a manager must approve it before you can log in. You will get an email when it is approved.";
    } else {
      text = "Customer account: active immediately. Ticket details are emailed to you after every booking.";
    }
    el.textContent = text;
    el.classList.toggle("role-notice-first", role === "manager" && !state.hasManager);
  }

  function openAuthModal(view = "login", contextMsg = "") {
    switchAuthView(view, contextMsg);
    openModal("authModal");
  }

  function requireAuthForBooking(onAuthenticated) {
    if (state.currentUser) {
      onAuthenticated();
      return;
    }
    state.pendingAuthAction = onAuthenticated;
    openAuthModal("login", "Please login to book your ticket. New here? Click Create Account below.");
  }

  let forgotLookupSeq = 0;
  let forgotLookupTimer = null;

  async function lookupRegisteredEmailForPhone(rawPhone) {
    const seq = ++forgotLookupSeq;
    const statusEl = document.getElementById("forgotLookupStatus");
    const emailEl = document.getElementById("forgotEmailDisplay");
    const sendBtn = document.getElementById("sendForgotOtpBtn");
    const digits = String(rawPhone || "").replace(/\D/g, "");
    const cleanPhone = digits.length === 12 && digits.startsWith("91") ? digits.slice(2)
      : digits.length === 11 && digits.startsWith("0") ? digits.slice(1)
      : digits;

    if (cleanPhone.length < 10) {
      emailEl.value = "";
      sendBtn.disabled = true;
      statusEl.textContent = cleanPhone.length ? "Enter all 10 digits of your registered phone number." : "";
      statusEl.style.color = "";
      return;
    }

    statusEl.textContent = "Looking up registered email...";
    statusEl.style.color = "#475569";
    try {
      const res = await apiGet(`/api/auth/lookup-phone?phone=${encodeURIComponent(cleanPhone)}`);
      if (seq !== forgotLookupSeq) return;
      if (res.found && res.email) {
        emailEl.value = res.email;
        sendBtn.disabled = false;
        statusEl.textContent = `Account found for ${res.full_name} — OTP will be sent to ${res.email}`;
        statusEl.style.color = "#15803d";
      } else {
        emailEl.value = "";
        sendBtn.disabled = true;
        statusEl.textContent = "No account registered for this phone number. Use Create Account first.";
        statusEl.style.color = "#b91c1c";
      }
    } catch (err) {
      if (seq !== forgotLookupSeq) return;
      emailEl.value = "";
      sendBtn.disabled = true;
      statusEl.textContent = err.message;
      statusEl.style.color = "#b91c1c";
    }
  }

  function finishAuthAndResume() {
    const nextAction = state.pendingAuthAction;
    state.pendingAuthAction = null;
    closeModal("authModal");
    if (typeof nextAction === "function") {
      nextAction();
    }
  }

  function bindAuthEvents() {
    document.getElementById("openLoginBtn")?.addEventListener("click", () => {
      state.pendingAuthAction = null;
      openAuthModal("login");
    });

    document.getElementById("logoutBtn")?.addEventListener("click", async () => {
      try { await apiPost("/api/auth/logout", {}); } catch {}
      setAuthSession(null, "");
    });

    document.getElementById("showRegisterBtn")?.addEventListener("click", () => switchAuthView("register"));
    document.getElementById("regRole")?.addEventListener("change", updateRoleNotice);
    document.getElementById("openManagerBtn")?.addEventListener("click", openManagerPanel);
    document.getElementById("showForgotBtn")?.addEventListener("click", () => {
      switchAuthView("forgot");
      const curPhone = document.getElementById("forgotPhone").value;
      if (curPhone) lookupRegisteredEmailForPhone(curPhone);
    });
    document.querySelectorAll(".auth-back-login-btn").forEach((b) => {
      b.addEventListener("click", () => switchAuthView("login"));
    });

    document.getElementById("authLoginForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearAuthFeedback();
      const identifier = document.getElementById("loginIdentifier").value.trim();
      const password = document.getElementById("loginPassword").value;
      const btn = document.getElementById("loginSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiPost("/api/auth/login", { identifier, password });
        setAuthSession(res.user, res.token);
        finishAuthAndResume();
      } catch (err) {
        showAuthError(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("authRegisterForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearAuthFeedback();
      const full_name = document.getElementById("regName").value.trim();
      const phone = document.getElementById("regPhone").value.trim();
      const email = document.getElementById("regEmail").value.trim();
      const password = document.getElementById("regPassword").value;
      const confirm = document.getElementById("regConfirmPassword").value;
      if (password !== confirm) {
        showAuthError("Password and Confirm Password do not match.");
        return;
      }
      const role = document.getElementById("regRole").value;
      const btn = document.getElementById("registerSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiPost("/api/auth/register", { full_name, phone, email, password, role });
        if (res.pending_approval) {
          // Staff: no session yet. Show the message on the login screen until a manager approves.
          document.getElementById("authRegisterForm").reset();
          switchAuthView("login");
          showAuthSuccess(res.message);
          return;
        }
        setAuthSession(res.user, res.token);
        finishAuthAndResume();
      } catch (err) {
        showAuthError(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    const forgotPhoneEl = document.getElementById("forgotPhone");
    if (forgotPhoneEl) {
      const triggerLookup = () => {
        clearTimeout(forgotLookupTimer);
        forgotLookupTimer = setTimeout(() => lookupRegisteredEmailForPhone(forgotPhoneEl.value), 180);
      };
      forgotPhoneEl.addEventListener("input", triggerLookup);
      forgotPhoneEl.addEventListener("change", () => lookupRegisteredEmailForPhone(forgotPhoneEl.value));
    }

    document.getElementById("sendForgotOtpBtn")?.addEventListener("click", async () => {
      clearAuthFeedback();
      const phone = document.getElementById("forgotPhone").value.trim();
      const btn = document.getElementById("sendForgotOtpBtn");
      btn.disabled = true;
      const origText = btn.textContent;
      btn.textContent = "Sending OTP...";
      try {
        const res = await apiPost("/api/auth/forgot/send-otp", { phone });
        const otpSec = document.getElementById("forgotOtpSection");
        const otpInfo = document.getElementById("forgotOtpInfo");
        otpSec.classList.remove("hidden");
        if (res.demo_otp) {
          otpInfo.innerHTML = `${escapeHTML(res.message)}<br><strong>OTP: ${escapeHTML(res.demo_otp)}</strong>`;
        } else {
          otpInfo.textContent = res.message;
        }
        showAuthSuccess(`OTP sent to ${res.email}`);
        document.getElementById("forgotOtp").focus();
      } catch (err) {
        showAuthError(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = origText;
      }
    });

    document.getElementById("authForgotForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearAuthFeedback();
      const phone = document.getElementById("forgotPhone").value.trim();
      const otp = document.getElementById("forgotOtp").value.trim();
      const new_password = document.getElementById("forgotNewPassword").value;
      const confirm = document.getElementById("forgotConfirmPassword").value;
      if (new_password !== confirm) {
        showAuthError("New Password and Confirm Password do not match.");
        return;
      }
      const btn = document.getElementById("resetPasswordSubmitBtn");
      btn.disabled = true;
      try {
        const res = await apiPost("/api/auth/forgot/reset-password", { phone, otp, new_password });
        setAuthSession(res.user, res.token);
        finishAuthAndResume();
      } catch (err) {
        showAuthError(err.message);
      } finally {
        btn.disabled = false;
      }
    });
  }

  // ==================== MANAGER PANEL (STAFF APPROVALS) ====================
  async function openManagerPanel() {
    openModal("managerModal");
    await loadManagerAccounts("");
  }

  function setManagerMessage(msg) {
    const msgEl = document.getElementById("managerMsg");
    msgEl.textContent = msg || "";
    msgEl.classList.toggle("hidden", !msg);
  }

  async function loadManagerAccounts(msg = "") {
    const listEl = document.getElementById("managerAccountsList");
    setManagerMessage(msg);
    listEl.innerHTML = '<p class="muted">Loading accounts…</p>';
    try {
      const data = await apiGet("/api/manager/accounts");
      document.getElementById("managerPendingCount").textContent = data.pending_count;
      renderManagerAccounts(data.accounts);
    } catch (err) {
      listEl.innerHTML = `<p class="muted">${escapeHTML(err.message)}</p>`;
    }
  }

  function renderManagerAccounts(accounts) {
    const listEl = document.getElementById("managerAccountsList");
    if (!accounts.length) {
      listEl.innerHTML = '<p class="muted">No accounts yet.</p>';
      return;
    }
    const statusLabel = {
      PENDING_APPROVAL: ["Waiting for approval", "manager-status-pending"],
      ACTIVE: ["Active", "manager-status-active"],
      REJECTED: ["Rejected", "manager-status-rejected"],
    };
    listEl.innerHTML = accounts.map((a) => {
      const [label, cls] = statusLabel[a.status] || [a.status, ""];
      const isPendingStaff = a.role === "staff" && a.status === "PENDING_APPROVAL";
      const firstTag = a.is_first_manager ? ' <span class="badge badge-info">First manager</span>' : "";
      const actions = isPendingStaff
        ? `<div class="manager-actions">
             <button class="btn btn-primary btn-sm" type="button" data-decision="approve" data-user="${escapeHTML(a.user_id)}">Approve</button>
             <button class="btn btn-outline btn-sm" type="button" data-decision="reject" data-user="${escapeHTML(a.user_id)}">Reject</button>
           </div>`
        : "";
      return `
        <div class="manager-row">
          <div>
            <strong>${escapeHTML(a.full_name)}</strong>${firstTag}
            <div class="muted">${escapeHTML(a.phone)} &bull; ${escapeHTML(a.email)}</div>
            <div class="muted">${escapeHTML(a.role.toUpperCase())} &bull; ${escapeHTML(a.user_id)}${a.approved_by ? ` &bull; approved by ${escapeHTML(a.approved_by)}` : ""}</div>
            <span class="manager-status ${cls}">${escapeHTML(label)}</span>
          </div>
          ${actions}
        </div>`;
    }).join("");
    listEl.querySelectorAll("[data-decision]").forEach((btn) => {
      btn.addEventListener("click", () => decideStaffAccount(btn.dataset.user, btn.dataset.decision));
    });
  }

  async function decideStaffAccount(userId, decision) {
    try {
      const res = await apiPost("/api/manager/accounts/decision", { user_id: userId, decision });
      const verb = decision === "approve" ? "approved" : "rejected";
      await loadManagerAccounts(`${res.account.full_name} ${verb}. An email was sent to ${res.account.email}.`);
    } catch (err) {
      await loadManagerAccounts(err.message);
    }
  }

  // ==================== INIT ====================
  async function init() {
    bindAuthEvents();
    await refreshAuthSession();
    const minDate = todayISO();
    const defaultDate = tomorrowISO();
    ["busDate", "flightDate", "trainDate"].forEach((id) => {
      const el = document.getElementById(id);
      el.min = minDate;
      el.value = defaultDate;
    });

    try {
      const meta = await apiGet("/api/meta");
      const datalist = document.getElementById("cityOptions");
      datalist.innerHTML = meta.cities
        .map((c) => `<option value="${escapeHTML(c.city)}">${escapeHTML(c.city)} (${escapeHTML(c.airport_code)} / ${escapeHTML(c.station_code)})</option>`)
        .join("");
      document.getElementById("dataModeBadge").textContent =
        meta.external_api_enabled ? "Partner API + Local Fallback" : "Local Curated Dataset";
    } catch {
      // Non-fatal
    }

    document.querySelectorAll(".mode-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchMode(btn.dataset.mode);
      });
    });

    document.querySelectorAll(".swap-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [a, b] = btn.dataset.swap.split(",");
        const elA = document.getElementById(a);
        const elB = document.getElementById(b);
        const tmp = elA.value;
        elA.value = elB.value;
        elB.value = tmp;
      });
    });

    document.querySelectorAll(".chip-route").forEach((chip) => {
      chip.addEventListener("click", () => {
        const mode = chip.dataset.mode;
        if (mode === "bus") {
          document.getElementById("busFrom").value = chip.dataset.from;
          document.getElementById("busTo").value = chip.dataset.to;
          searchBuses();
        } else if (mode === "flight") {
          document.getElementById("flightFrom").value = chip.dataset.from;
          document.getElementById("flightTo").value = chip.dataset.to;
          searchFlights();
        } else if (mode === "train") {
          document.getElementById("trainFrom").value = chip.dataset.from;
          document.getElementById("trainTo").value = chip.dataset.to;
          searchTrains();
        }
      });
    });

    document.getElementById("busPlatformPills").querySelectorAll(".pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        state.busPlatformFilter = pill.dataset.platform;
        document.getElementById("busPlatform").value = pill.dataset.platform;
        document.getElementById("busPlatformPills").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        searchBuses();
      });
    });

    document.getElementById("busPlatform").addEventListener("change", (e) => {
      state.busPlatformFilter = e.target.value;
      document.getElementById("busPlatformPills").querySelectorAll(".pill").forEach((p) => {
        p.classList.toggle("active", p.dataset.platform === state.busPlatformFilter);
      });
      searchBuses();
    });

    document.getElementById("flightAirlinePills").querySelectorAll(".pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        state.flightAirlineFilter = pill.dataset.airline || "All";
        document.getElementById("flightAirlinePills").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        searchFlights();
      });
    });

    document.getElementById("flightPortalFilter").addEventListener("change", (e) => {
      state.flightPortalFilter = e.target.value || "All";
      searchFlights();
    });

    document.getElementById("flightSortSelect")?.addEventListener("change", (e) => {
      state.flightSort = e.target.value || "cheapest";
      searchFlights(true);
    });

    document.getElementById("trainClassPills")?.querySelectorAll(".pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        state.trainClassFilter = pill.dataset.class || "All";
        document.getElementById("trainClassPills").querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        searchTrains(true);
      });
    });

    document.getElementById("trainPax")?.addEventListener("change", () => searchTrains(true));

    document.getElementById("flightNonstop").addEventListener("change", () => searchFlights());

    document.getElementById("busDate").addEventListener("change", (e) => {
      syncAllDates(e.target.value);
      searchBuses();
    });
    const seatModalDateEl = document.getElementById("seatModalDate");
    if (seatModalDateEl) {
      seatModalDateEl.addEventListener("change", async () => {
        if (!seatModalDateEl.value || !state.selectedBus) return;
        syncAllDates(seatModalDateEl.value);
        state.selectedSeats = [];
        hideSeatNotice();
        document.getElementById("seatModalSub").textContent =
          `${formatTravelDate(seatModalDateEl.value)} | ${state.selectedBus.from_city} → ${state.selectedBus.to_city} | ${state.selectedBus.departure} - ${state.selectedBus.arrival} | ${state.selectedBus.bus_type}`;
        await refreshSeatMap(false);
        searchBuses(true, true);
      });
    }
    document.getElementById("flightDate").addEventListener("change", (e) => {
      syncAllDates(e.target.value);
      searchFlights();
    });
    document.getElementById("flightCabin").addEventListener("change", () => searchFlights());
    document.getElementById("flightPax").addEventListener("change", () => searchFlights());
    document.getElementById("trainDate").addEventListener("change", (e) => {
      syncAllDates(e.target.value);
      searchTrains();
    });
    document.getElementById("trainQuota").addEventListener("change", () => searchTrains());

    document.getElementById("busSearchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      searchBuses();
    });
    document.getElementById("flightSearchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      searchFlights();
    });
    document.getElementById("trainSearchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      searchTrains();
    });

    document.getElementById("confirmBusBtn").addEventListener("click", confirmSelectedBus);
    document.getElementById("closeComparisonBtn").addEventListener("click", () => {
      document.getElementById("busComparisonPanel").classList.add("hidden");
    });

    document.querySelectorAll("[data-irctc-view]").forEach((btn) => {
      btn.addEventListener("click", () => toggleIrctcView(btn.dataset.irctcView));
    });

    document.querySelectorAll("#paymentMethodGrid .pay-opt").forEach((btn) => {
      btn.addEventListener("click", () => selectPaymentMethod(btn.dataset.pay));
    });

    document.getElementById("bookingConfirmForm").addEventListener("submit", submitBooking);
    document.getElementById("upiApproveBtn").addEventListener("click", () => approveUpiRequest(state.activeBookingId));
    document.getElementById("upiDeclineBtn").addEventListener("click", () => declineUpiRequest(state.activeBookingId, "declined"));
    document.getElementById("openBookingsBtn").addEventListener("click", openMyBookings);

    document.querySelectorAll("[data-close-modal]").forEach((el) => {
      el.addEventListener("click", () => closeModal(el.dataset.closeModal));
    });

    await refreshBookingsCount();
    await searchBuses();

    const refreshLiveTravel = () => {
      if (document.hidden) return;
      const anyModalOpen = Array.from(document.querySelectorAll(".modal")).some((m) => !m.classList.contains("hidden"));
      if (anyModalOpen) return;
      if (state.activeMode === "bus") {
        const compOpen = !document.getElementById("busComparisonPanel").classList.contains("hidden");
        if (!compOpen) searchBuses(true, true);
      } else if (state.activeMode === "flight") {
        searchFlights(true);
      } else if (state.activeMode === "train") {
        searchTrains(true);
      }
    };
    document.addEventListener("visibilitychange", refreshLiveTravel);
    setInterval(refreshLiveTravel, 15000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();

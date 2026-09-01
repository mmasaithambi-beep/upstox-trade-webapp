// ---- Backend URL config ----
const DEFAULT_BACKEND = "https://your-backend.example.com/";
let backendUrl = localStorage.getItem("backendUrl") || DEFAULT_BACKEND;

const settingsBtn = document.getElementById("settingsBtn");
const settingsPanel = document.getElementById("settingsPanel");
const backendUrlInput = document.getElementById("backendUrlInput");
const saveUrlBtn = document.getElementById("saveUrlBtn");

backendUrlInput.value = backendUrl;

settingsBtn.addEventListener("click", () => {
  settingsPanel.style.display = settingsPanel.style.display === "none" ? "block" : "none";
});

saveUrlBtn.addEventListener("click", () => {
  let url = backendUrlInput.value.trim();
  if (!url.endsWith("/")) url += "/";
  backendUrl = url;
  localStorage.setItem("backendUrl", backendUrl);
  settingsPanel.style.display = "none";
  refreshTrades();
});

// ---- Tab navigation ----
const navEntry = document.getElementById("navEntry");
const navList = document.getElementById("navList");
const entryTab = document.getElementById("entryTab");
const listTab = document.getElementById("listTab");

navEntry.addEventListener("click", () => switchTab("entry"));
navList.addEventListener("click", () => switchTab("list"));

function switchTab(tab) {
  const isEntry = tab === "entry";
  entryTab.classList.toggle("active", isEntry);
  listTab.classList.toggle("active", !isEntry);
  navEntry.classList.toggle("active", isEntry);
  navList.classList.toggle("active", !isEntry);
  if (!isEntry) refreshTrades();
}

// ---- Chip selection ----
function setupChips(containerId) {
  const container = document.getElementById(containerId);
  container.addEventListener("click", (e) => {
    if (!e.target.classList.contains("chip")) return;
    [...container.children].forEach((c) => c.classList.remove("selected"));
    e.target.classList.add("selected");
  });
}
setupChips("exchangeChips");
setupChips("segmentChips");
setupChips("txnChips");

function getSelectedChip(containerId) {
  return document.querySelector(`#${containerId} .chip.selected`).dataset.value;
}

// ---- Symbol autocomplete ----
const symbolInput = document.getElementById("symbol");
const suggestionsEl = document.getElementById("symbolSuggestions");
let searchDebounceTimer = null;
let lastSearchQuery = "";

symbolInput.addEventListener("input", () => {
  const query = symbolInput.value.trim();
  clearTimeout(searchDebounceTimer);

  if (query.length < 2) {
    closeSuggestions();
    return;
  }

  searchDebounceTimer = setTimeout(() => runSymbolSearch(query), 300);
});

symbolInput.addEventListener("blur", () => {
  // Delay so a tap on a suggestion registers before the list closes
  setTimeout(closeSuggestions, 150);
});

async function runSymbolSearch(query) {
  lastSearchQuery = query;
  const exchange = getSelectedChip("exchangeChips");
  const segment = getSelectedChip("segmentChips");

  try {
    const res = await fetch(
      `${backendUrl}instruments/search?q=${encodeURIComponent(query)}&exchange=${exchange}&segment=${segment}`
    );
    if (!res.ok) { closeSuggestions(); return; }
    const data = await res.json();

    // Ignore stale responses if the user kept typing
    if (query !== lastSearchQuery) return;

    renderSuggestions(data.results || []);
  } catch (err) {
    closeSuggestions();
  }
}

function renderSuggestions(results) {
  if (results.length === 0) {
    suggestionsEl.innerHTML = `<div class="suggestion-empty">No matches found</div>`;
    suggestionsEl.classList.add("open");
    return;
  }

  suggestionsEl.innerHTML = "";
  results.forEach((r) => {
    const item = document.createElement("div");
    item.className = "suggestion-item";
    item.innerHTML = `
      <div class="suggestion-symbol">${r.symbol || ""}</div>
      ${r.name ? `<div class="suggestion-name">${r.name}</div>` : ""}
    `;
    item.addEventListener("mousedown", (e) => e.preventDefault()); // keep focus so blur doesn't fire first
    item.addEventListener("click", () => {
      symbolInput.value = r.symbol || "";
      closeSuggestions();
    });
    suggestionsEl.appendChild(item);
  });
  suggestionsEl.classList.add("open");
}

function closeSuggestions() {
  suggestionsEl.classList.remove("open");
  suggestionsEl.innerHTML = "";
}

// Re-run search if exchange/segment changes while a query is active (results depend on both)
document.getElementById("exchangeChips").addEventListener("click", () => {
  if (symbolInput.value.trim().length >= 2) runSymbolSearch(symbolInput.value.trim());
});
document.getElementById("segmentChips").addEventListener("click", () => {
  if (symbolInput.value.trim().length >= 2) runSymbolSearch(symbolInput.value.trim());
});

// ---- Form submit ----
const submitBtn = document.getElementById("submitBtn");
const errorMsg = document.getElementById("errorMsg");
const successNote = document.getElementById("successNote");

submitBtn.addEventListener("click", async () => {
  errorMsg.textContent = "";
  successNote.style.display = "none";

  const symbol = document.getElementById("symbol").value.trim().toUpperCase();
  const quantity = parseInt(document.getElementById("quantity").value, 10);
  const entryPrice = parseFloat(document.getElementById("entryPrice").value);
  const stopLoss = parseFloat(document.getElementById("stopLoss").value);
  const target = parseFloat(document.getElementById("target").value);

  if (!symbol || !quantity || isNaN(entryPrice) || isNaN(stopLoss) || isNaN(target)) {
    errorMsg.textContent = "Please fill in all fields.";
    return;
  }

  const payload = {
    symbol,
    exchange: getSelectedChip("exchangeChips"),
    segment: getSelectedChip("segmentChips"),
    transactionType: getSelectedChip("txnChips"),
    quantity,
    entryPrice,
    stopLoss,
    target,
  };

  submitBtn.disabled = true;
  submitBtn.textContent = "Submitting...";

  try {
    const res = await fetch(backendUrl + "trades", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`Backend rejected trade (${res.status})`);

    successNote.style.display = "block";
    document.getElementById("symbol").value = "";
    document.getElementById("quantity").value = "";
    document.getElementById("entryPrice").value = "";
    document.getElementById("stopLoss").value = "";
    document.getElementById("target").value = "";
  } catch (err) {
    errorMsg.textContent = "Could not reach backend: " + err.message;
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Submit Trade";
  }
});

// ---- Trade list + polling ----
const tradeListEl = document.getElementById("tradeList");
const emptyNote = document.getElementById("emptyNote");

async function refreshTrades() {
  try {
    const res = await fetch(backendUrl + "trades");
    if (!res.ok) return;
    const trades = await res.json();
    renderTrades(trades);
  } catch (err) {
    // Silent fail on poll — backend may be briefly unreachable
  }
}

function statusBadgeClass(status) {
  switch (status) {
    case "ENTERED": return "entered";
    case "TARGET_HIT": return "target";
    case "SL_HIT": return "sl";
    case "CANCELLED": return "cancelled";
    default: return "";
  }
}

function statusLabel(status) {
  const map = {
    WAITING_ENTRY: "Waiting entry",
    ENTERED: "In position",
    TARGET_HIT: "Target hit",
    SL_HIT: "SL hit",
    CANCELLED: "Cancelled",
  };
  return map[status] || status;
}

function renderTrades(trades) {
  tradeListEl.innerHTML = "";
  emptyNote.style.display = trades.length === 0 ? "block" : "none";

  trades.forEach((t) => {
    const card = document.createElement("div");
    card.className = "trade-card";
    card.innerHTML = `
      <div class="row">
        <h3>${t.symbol} (${t.transactionType})</h3>
        <span class="badge ${statusBadgeClass(t.status)}">${statusLabel(t.status)}</span>
      </div>
      <p>Qty: ${t.quantity} • Entry: ${t.entryPrice}</p>
      <p>SL: ${t.stopLoss} • Target: ${t.target}</p>
      ${
        t.status === "WAITING_ENTRY" || t.status === "ENTERED"
          ? `<button class="cancel-btn" data-id="${t.id}">Cancel</button>`
          : ""
      }
    `;
    tradeListEl.appendChild(card);
  });

  document.querySelectorAll(".cancel-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await fetch(backendUrl + "trades/" + btn.dataset.id, { method: "DELETE" });
        refreshTrades();
      } catch (err) {
        alert("Could not cancel: " + err.message);
      }
    });
  });
}

// Poll every 5s while list tab is open
setInterval(() => {
  if (listTab.classList.contains("active")) refreshTrades();
}, 5000);

// Register service worker for installability (PWA)
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("service-worker.js").catch(() => {});
  });
}

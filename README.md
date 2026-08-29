# Upstox Trade Trigger — Web App (Browser / PWA)

A phone-friendly web app for submitting a trade (symbol, entry, stop-loss,
target) and tracking its status — installable to your home screen so it
feels like a native app, with **no computer or app-store submission
needed**.

Like the Android version, **this app does not talk to Upstox directly**.
It calls a backend service you run, which holds your Upstox access token
and does the real work (watching the live price, placing the entry order,
then placing the SL/target GTT order). That backend is the piece still to
be built next.

## Files
- `index.html` — the app screen (form + trade list)
- `app.js` — all logic: form handling, polling, settings
- `manifest.json` + `icons/` — makes it installable as a home-screen app
- `service-worker.js` — lets the app shell load instantly / offline

## How to host it (from your phone, no computer needed)
Any static-file host works. Easiest free options you can set up entirely
from a phone browser:

1. **GitHub Pages**
   - Create a free GitHub account (github.com) in your phone browser.
   - Create a new repository, upload all files in this folder (there's an
     "Upload files" button on the repo page — drag-and-drop works on
     mobile browsers too).
   - Go to repo Settings → Pages → set source to the main branch.
   - GitHub gives you a URL like `https://yourname.github.io/repo-name/`.

2. **Netlify Drop** (netlify.com/drop) — even simpler: drag the whole
   folder onto the page, get an instant live URL. No account required for
   a quick test, though a free account makes it a stable URL that doesn't expire.

Either way, once it's live at a URL, open that URL in Chrome on your
phone, tap the **⋮ menu → "Add to Home Screen"** — it'll behave like an
installed app from then on.

## Setting your backend URL
Open the app, tap the **⚙ gear icon** top-right, and enter your backend's
URL (e.g. `https://your-backend.example.com/`). It's saved on your phone
(localStorage) so you only set it once.

## Backend API contract (unchanged from the Android version — still needed)
```
POST   /trades          -> create a trade
GET    /trades          -> list all trades
DELETE /trades/{id}     -> cancel a trade
```

Request body:
```json
{
  "symbol": "RELIANCE",
  "exchange": "NSE",
  "segment": "EQ",
  "transactionType": "BUY",
  "quantity": 10,
  "entryPrice": 2900.5,
  "stopLoss": 2870.0,
  "target": 2960.0
}
```

Response adds `id`, `status` (`WAITING_ENTRY` | `ENTERED` | `TARGET_HIT` |
`SL_HIT` | `CANCELLED`), and `createdAt`.

**Important:** your backend must also accept requests from a browser
(enable CORS for your hosted app's domain), unlike the native app which
didn't need that.

## Not included yet (next steps)
- The backend service itself — this is the part that actually talks to
  Upstox, watches prices, and places orders. Can be hosted for free/cheap
  on Render, Railway, or PythonAnywhere, all settable from a phone browser.
- No login/API-key protection on the app yet — add one before making the
  backend URL public, so a stranger can't submit trades to your account.

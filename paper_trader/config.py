"""Single source of truth for the operating rules. validate() refuses to start on a conflict."""
MODE = "paper"                    # the only supported value; there is no order-placing code

STARTING_CAPITAL = 100_000.0      # INR, simulated
MIN_SCORE = 70                    # a trade needs a score strictly ABOVE this
MIN_CONFLUENCE = 3                # independent categories that must each reach CONFLUENCE_FRAC
CONFLUENCE_FRAC = 0.6

MAX_POSITIONS = 1
MAX_STOP_PCT = 0.05               # hard ceiling, slippage included
MIN_STOP_PCT = 0.01               # tighter stops are eaten by costs
STOP_ATR_MULT = 2.0               # x 1-hour ATR
TARGET_R = 2.5
MIN_NET_RR = 1.5                  # reward:risk after costs
MAX_HOLD_DAYS = 5

RISK_PER_TRADE = 0.01             # of current equity
MAX_ALLOCATION = 0.50             # of current equity
DAILY_LOSS_LIMIT = 0.02           # no new entries for the rest of the IST day
MAX_DRAWDOWN = 0.10               # no new entries until a person resets the account
MAX_CONSECUTIVE_LOSSES = 3        # no new entries for the rest of the IST day

MAX_DATA_AGE_S = 300              # older prices cannot open a position
MAX_VIX = 25.0
MIN_ADX = 18.0                    # below this the market is directionless: stay out
NO_ENTRY_BEFORE_CLOSE_S = 45 * 60
MIN_TURNOVER = 10_000_000         # INR/day, 20-day median; applies to LINK only
CYCLE_S = 300

# Points available per category. Missing data earns 0 and is never rescaled away.
WEIGHTS = {"trend": 25, "momentum": 20, "volume": 15, "structure": 20, "options": 15, "order_book": 5}

# Index positions are simulated directly at index prices, in fractional units. An index cannot be bought in the
# real spot market, so these results are theoretical.
# Costs are assumptions per side: pct covers taxes/fees, flat is brokerage in INR.
INDEX_COST = {"pct": 0.0002, "flat": 20.0, "slip": 0.0005}
ASSETS = {
    "NIFTY 50": {"index": "NSE_INDEX|Nifty 50", "und": "NIFTY", "file": "NSE",
                 "trade_name": "NIFTY 50 index", "exch": "NSE", "cost": INDEX_COST},
    "SENSEX": {"index": "BSE_INDEX|SENSEX", "und": "SENSEX", "file": "BSE",
               "trade_name": "SENSEX index", "exch": "BSE", "cost": INDEX_COST},
    "BANK NIFTY": {"index": "NSE_INDEX|Nifty Bank", "und": "BANKNIFTY", "file": "NSE",
                   "trade_name": "BANK NIFTY index", "exch": "NSE", "cost": INDEX_COST},
    "LINK": {"yahoo": "LINK-INR", "trade_name": "LINK-INR", "exch": None,
             "cost": {"pct": 0.003, "flat": 0.0, "slip": 0.001}},
}


def validate():
    errs = []
    if MODE != "paper":
        errs.append("MODE must be 'paper'")
    if MAX_POSITIONS != 1:
        errs.append("exactly one position is allowed")
    if not 0 < MIN_STOP_PCT < MAX_STOP_PCT <= 0.05:
        errs.append("stop range must sit inside 0-5%")
    if MIN_SCORE < 70:
        errs.append("score threshold cannot be below 70")
    if sum(WEIGHTS.values()) != 100:
        errs.append("score weights must total 100")
    if not 0 < MAX_ALLOCATION <= 1:
        errs.append("allocation above 100% would be leverage, not spot")
    if RISK_PER_TRADE > DAILY_LOSS_LIMIT or DAILY_LOSS_LIMIT > MAX_DRAWDOWN:
        errs.append("need risk per trade <= daily limit <= max drawdown")
    if TARGET_R <= MIN_NET_RR:
        errs.append("target can never satisfy the net reward:risk rule")
    if errs:
        raise ValueError("; ".join(errs))

"""Read-only client for NSE's official MCP data service (https://www.nseindia.in/nse-mcp). No account or key is needed."""
import json, time, urllib.error, urllib.request

BHAVCOPY = "https://mcp.nseindia.in/bhavcopy/cm/mcp"


class Client:
    def __init__(self, url=BHAVCOPY):
        self.url, self.session, self.n = url, None, 0

    def _rpc(self, method, params=None, note=False):
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method} | ({"params": params} if params is not None else {}) | ({} if note else {"id": self.n})
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "Mozilla/5.0"}
        if self.session:
            head["Mcp-Session-Id"] = self.session
        with urllib.request.urlopen(urllib.request.Request(self.url, json.dumps(body).encode(), head), timeout=40) as r:
            self.session = r.headers.get("Mcp-Session-Id") or self.session
            text = r.read().decode()
        if note:
            return None
        if not text.lstrip().startswith("{"):             # server-sent events
            text = [x[5:] for x in text.splitlines() if x.startswith("data:")][-1]
        d = json.loads(text)
        if "error" in d:
            raise OSError(f"NSE MCP: {d['error']}")
        return d["result"]

    def call(self, tool, **args):
        for k in range(3):
            try:
                if not self.session:
                    self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "mcp-client", "version": "1.0"}})
                    self._rpc("notifications/initialized", note=True)
                r = self._rpc("tools/call", {"name": tool, "arguments": args})
                text = "".join(c.get("text", "") for c in r["content"])
                if r.get("isError"):
                    raise OSError(f"NSE MCP {tool}: {text[:200]}")
                return json.loads(text)
            except (OSError, ValueError):
                self.session = None
                if k == 2:
                    raise
                time.sleep(1 + k)

    def factor(self, symbol, start, end):
        """Combined split/bonus factor with an ex-date in start..end (dates inclusive); 1.0 when NSE lists none."""
        f = 1.0
        d = self.call("get_corporate_actions", symbol=symbol, fromDate=str(start), toDate=str(end))
        if d.get("symbol") != symbol or "actions" not in d:
            raise OSError(f"unexpected NSE MCP answer for {symbol}")
        for a in d["actions"]:
            if a["actionType"] in ("BONUS", "SPLIT") and str(start) <= a["exDate"] <= str(end):
                f *= a["adjustmentFactor"]
        return f

    def closes(self, symbols):
        out = {}
        for i in range(0, len(symbols), 50):
            for q in self.call("get_bulk_quote", symbols=symbols[i:i + 50])["quotes"]:
                if q.get("close"):
                    out[q["symbol"]] = (q["date"], q["close"])
        return out

"""Turn the facts into one self-contained web page. It loads nothing from the internet."""

from __future__ import annotations

import json
import math
from html import escape

from ..core.config import PAPER
from .facts import change

STYLE = """
:root{color-scheme:light;--page:#fff;--ink:#191919;--soft:#666;--line:#e4e4e4;--wash:#f6f6f6;
--series:#257de0;--bad:#dc3c3d}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#191919;--ink:#efefef;--soft:#9c9c9c;
--line:#383838;--wash:#232323;--series:#338ced}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:32px 20px 64px}
h1{font-size:28px;line-height:1.2;margin:0}h2{font-size:19px;margin:44px 0 8px}
p{margin:8px 0;max-width:68ch}.soft{color:var(--soft)}small{font-size:14px;color:var(--soft)}
.notice{border:1px solid var(--line);border-radius:8px;padding:12px 16px;margin:20px 0;background:var(--wash)}
.notice ul{margin:4px 0 0;padding-left:20px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:20px;margin:28px 0 8px}
.tiles b{display:block;font-size:26px;font-weight:600;line-height:1.3}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:15px}
th,td{text-align:left;padding:8px 14px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;font-size:14px;color:var(--soft)}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
summary{cursor:pointer;color:var(--soft);margin:12px 0}summary:focus-visible,svg:focus-visible{outline:2px solid var(--series);outline-offset:2px}
svg{display:block;width:100%;height:auto}svg text{fill:var(--soft);font-size:13px}
.plot{position:relative;min-width:620px}#tip{position:absolute;top:0;pointer-events:none;background:var(--page);border:1px solid var(--line);
border-radius:6px;padding:6px 10px;font-size:14px;white-space:nowrap}#tip b{display:block}
.bar{display:block;min-width:180px;width:200px}code{font-size:13px;word-break:break-all}
"""

SCRIPT = """
const d=JSON.parse(document.getElementById('points').textContent),s=document.getElementById('chart'),
tip=document.getElementById('tip'),hair=document.getElementById('hair'),dot=document.getElementById('dot');let at=d.length-1;
function show(i){at=Math.max(0,Math.min(d.length-1,i));const p=d[at],k=s.clientWidth/820;
hair.setAttribute('x1',p.x);hair.setAttribute('x2',p.x);dot.setAttribute('cx',p.x);dot.setAttribute('cy',p.y);
hair.style.display=dot.style.display='';tip.hidden=false;tip.querySelector('b').textContent=p.v;
tip.querySelector('span').textContent=p.d;const w=tip.offsetWidth;
tip.style.left=Math.max(0,Math.min(s.clientWidth-w,p.x*k+(p.x>410?-w-12:12)))+'px'}
function hide(){hair.style.display=dot.style.display='none';tip.hidden=true}
s.addEventListener('pointermove',e=>{const x=(e.clientX-s.getBoundingClientRect().left)*820/s.clientWidth;
let b=0;d.forEach((p,i)=>{if(Math.abs(p.x-x)<Math.abs(d[b].x-x))b=i});show(b)});
s.addEventListener('pointerleave',hide);s.addEventListener('blur',hide);s.addEventListener('focus',()=>show(at));
s.addEventListener('keydown',e=>{const m={ArrowLeft:-1,ArrowRight:1}[e.key];if(m){e.preventDefault();show(at+m)}});
"""


def rupees(x: float, sign: bool = False) -> str:
    """Rs 5,00,000: Indian digit grouping."""
    digits = f"{abs(x):.0f}"
    head, tail = digits[:-3], digits[-3:]
    while head:
        tail, head = f"{head[-2:]},{tail}", head[:-2]
    mark = "-" if x < 0 and digits != "0" else "+" if sign and digits != "0" else ""
    return f"{mark}Rs {tail}"


def _table(heads: list[str], rows: list[list[str]], numeric: set[int] = frozenset()) -> str:
    """Cells must already be escaped."""
    def cells(tag: str, row: list[str]) -> str:
        return "".join(f"<{tag}{' class=n' if i in numeric else ''}>{c}</{tag}>" for i, c in enumerate(row))

    return (f"<div class=scroll><table><thead><tr>{cells('th', heads)}</tr></thead><tbody>"
            + "".join(f"<tr>{cells('td', r)}</tr>" for r in rows) + "</tbody></table></div>")


def _step(span: float) -> float:
    """A round distance between about four axis labels."""
    raw = max(span, 4) / 4
    size = 10 ** math.floor(math.log10(raw))
    return next(m * size for m in (1, 2, 5, 10) if m * size >= raw)


def _chart(series: list[dict]) -> str:
    left, right, top, bottom = 10, 745, 12, 230
    closes = [p["close"] for p in series]
    step = _step(max(closes) - min(closes))
    low, high = math.floor(min(closes) / step) * step, math.ceil(max(closes) / step) * step
    high = high if high > low else low + step
    points = [{"x": round(left + (right - left) * i / (len(series) - 1), 1),
               "y": round(bottom - (bottom - top) * (p["close"] - low) / (high - low), 1),
               "v": f"{p['close']:,.2f}", "d": f"{p['day']:%a %d %b %Y}"} for i, p in enumerate(series)]
    grid = ""
    for i in range(round((high - low) / step) + 1):
        y = bottom - (bottom - top) * i * step / (high - low)
        grid += (f"<line x1={left} x2={right} y1={y:.1f} y2={y:.1f} stroke='var(--line)'/>"
                 f"<text x={right + 10} y={y + 4:.1f}>{low + i * step:,.0f}</text>")
    for i, anchor in ((0, "start"), (len(series) // 2, "middle"), (len(series) - 1, "end")):
        grid += f"<text x={points[i]['x']} y=254 text-anchor={anchor}>{series[i]['day']:%d %b}</text>"
    path = " ".join(f"{p['x']},{p['y']}" for p in points)
    end = points[-1]
    ring = "r=5 fill='var(--series)' stroke='var(--page)' stroke-width=2"
    return (f"<div class=scroll><div class=plot><svg id=chart viewBox='0 0 820 262' tabindex=0 role=img aria-label='NIFTY 50 "
            f"closing level, {len(series)} sessions, last {end['v']}. Arrow keys move through the days.'>{grid}"
            f"<polyline points='{path}' fill=none stroke='var(--series)' stroke-width=2 "
            f"stroke-linejoin=round stroke-linecap=round /><circle cx={end['x']} cy={end['y']} {ring} />"
            f"<line id=hair y1={top} y2={bottom} stroke='var(--soft)' style='display:none'/>"
            f"<circle id=dot {ring} style='display:none'/></svg><div id=tip hidden><b></b><span></span></div></div></div>"
            f"<script type='application/json' id=points>{json.dumps(points)}</script>"
            "<details><summary>Show as a table</summary>"
            + _table(["Session", "Close"], [[p["d"], p["v"]] for p in reversed(points)], {1}) + "</details>")


def _bar(score: float, limit: float) -> str:
    """Distance from usual, with dashed marks where it counts as unusual."""
    reach, middle = 2 * limit, 100
    length = 96 * min(abs(score), reach) / reach
    x = middle if score > 0 else middle - length
    marks = "".join(f"<line x1={m} x2={m} y1=0 y2=20 stroke='var(--soft)' stroke-width=1.5 stroke-dasharray='6 4'/>"
                    for m in (middle - 48, middle + 48))
    return (f"<svg class=bar viewBox='0 0 200 20' aria-hidden=true><rect x={x:.1f} y=5 width={length:.1f} height=10 "
            f"rx=2 fill='var(--series)'/>{marks}<line x1={middle} x2={middle} y1=0 y2=20 stroke='var(--soft)'/></svg>")


def _tile(label: str, value: str, note: str) -> str:
    return f"<div><span class=soft>{label}</span><b>{value}</b><small>{note}</small></div>"


def _move(series: list[dict]) -> str:
    move = change(series)
    return "" if move is None else f"{move:+.2f}% on the session before"


def _legs(t: dict) -> str:
    return "<br>".join(f"{'Buy' if s > 0 else 'Sell'} {t['quantity']} x {k:g} {escape(kind)} at {p:g}"
                       for s, kind, k, p in t["legs"])


def render(f: dict, threshold: float) -> str:
    """The whole page."""
    e, news, paper = escape, f["news"], f["paper"]
    tone = news.get("driver_tone")
    flagged = [u for u in f["unusual"] if u["flagged"]]
    out = [f"<h1>NIFTY research report</h1><p class=soft>Session of {f['day']:%A %d %B %Y}. "
           f"Written {f['written']:%d %b %Y, %H:%M} IST.</p>"]
    if f["attention"]:
        out.append("<div class=notice><strong>&#9888; Needs attention</strong><ul>"
                   + "".join(f"<li>{e(a)}</li>" for a in f["attention"]) + "</ul></div>")
    out.append("<div class=tiles>"
               + (_tile("NIFTY 50", f"{f['nifty'][-1]['close']:,.2f}", _move(f["nifty"])) if f["nifty"] else "")
               + (_tile("India VIX", f"{f['vix'][-1]['close']:.2f}", _move(f["vix"])) if f["vix"] else "")
               + _tile("Unusual measures", f"{len(flagged)} of {len(f['unusual'])}", "beyond the usual range")
               + _tile("News tone", f"{tone:+.2f}" if tone is not None else "Unknown",
                       "&minus;1 bad for NIFTY, +1 good") + "</div>")

    if len(f["nifty"]) > 1:
        out.append(f"<h2>NIFTY 50 close, last {len(f['nifty'])} sessions</h2>{_chart(f['nifty'])}")

    out.append("<h2>Unusual activity</h2>")
    if f["unusual"]:
        out.append(f"<p>Each score is the distance from that measure's own recent normal. Beyond "
                   f"&plusmn;{threshold:g}, the dashed marks, counts as unusual. In tests before 2025, "
                   "unusual days did not reliably predict what NIFTY did next.</p>")
        out.append(_table(["Measure", "", "Score", "Value", "Usual"], [
            [e(u["meaning"]) + (" <strong>&#9873; unusual</strong>" if u["flagged"] else ""),
             _bar(u["score"], threshold), f"{u['score']:+.1f}", f"{u['value']:.2f}", f"{u['usual']:.2f}"]
            for u in f["unusual"]], {2, 3, 4}))
    else:
        out.append("<p>Not scored for this session.</p>")

    out.append(f"<h2>News</h2><p>{news.get('headlines', 0)} distinct headlines were first seen in the 24 hours "
               f"before this report; {news.get('driver_count', 0)} concern things that can move NIFTY. A word list "
               "scores them. It has no tested link to returns.</p>")
    if f["headlines"]:
        out.append(_table(["Tone", "Headline"], [[f"{h['tone']:+.1f}", e(h["title"])] for h in f["headlines"]], {0}))

    out.append("<h2>Paper trading</h2><p>Pretend money at real quotes. No order is ever sent.</p>")
    if paper["decisions"]:
        out.append(_table(["Strategy", "What happened this session"],
                          [[f"<code>{e(s)}</code>", e(r)] for s, r in paper["decisions"]]))
    for title, trades in (("Open", paper["open"]), ("Closed, latest 20", paper["closed"][::-1][:20])):
        if trades:
            out.append(f"<h3>{title}</h3>" + _table(
                ["Trade", "Legs", "Expiry", "Result"],
                [[f"<code>{e(t['id'])}</code><br><small>{e(t['label'])}</small>", _legs(t), e(t["expiry"]),
                  "open" if t["net"] is None else rupees(t["net"], True)] for t in trades], {3}))
    out.append(f"<p>{len(paper['open'])} open and {len(paper['closed'])} closed so far. "
               f"Closed trades after costs: {rupees(paper['net'], True)}.</p>")

    risk = f["risk"]
    if risk:
        out.append(f"<h2>Risk desk</h2><p>New trades are <strong>{'STOPPED' if risk['halted'] else 'allowed'}"
                   f"</strong>. Paper account: {rupees(risk['equity'])}.</p>"
                   + _table(["Limit", "Amount"], [[n, rupees(x * PAPER.capital)] for n, x in risk["limits"]], {1}))

    st = f["strategies"]
    out.append("<h2>Which strategies are proven</h2>")
    if st:
        out.append(f"<p><strong>{len(st['proven']) or 'None'}</strong> of {st['tried']} tried. "
                   f"{st['passed_first'] or 'None'} passed the first test, on data before 2025.</p>")
        out.append("<details><summary>Show every strategy and why it failed</summary>" + _table(
            ["Strategy", "Idea", "First test"],
            [[f"<code>{e(r['strategy_id'])}</code>",
              e(f"{r['idea']}: {(r['template'] or '').replace('_', ' ')}") if r["idea"] else "",
              e("; ".join(r["reasons"])) or "passed"] for r in st["rows"]]) + "</details>")
    else:
        out.append("<p>No strategy has been judged on this computer. Run <code>generate</code>, "
                   "<code>backtest</code> and <code>validate</code>.</p>")

    out.append("<h2>Real bid-ask gaps</h2>")
    if f["gaps"]:
        out.append("<p>Half the gap between bid and ask, in points: what one trade in one option loses to it. "
                   "Options within 3% of NIFTY, live quotes from the last 30 days.</p>")
        out.append(_table(["Option price", "Real, typical", "Backtest assumes", "Quotes", "Days"],
                          [[e(g["premium"]), f"{g['real']:.2f}", f"{g['assumed']:.2f}", f"{g['quotes']:,}",
                            str(g["days"])] for g in f["gaps"]], {1, 2, 3, 4}))
    else:
        out.append("<p>No live quotes have been saved yet.</p>")

    out.append(f"<h2>Where the numbers come from</h2><p>{f['quotes']} sets of live quotes were saved this session. "
               f"Record fingerprint: <code>{f['fingerprint']}</code>.</p>"
               "<details><summary>Show the NSE files behind this report</summary>"
               + _table(["File", "SHA-256"], [[f"<code>{e(x['url'])}</code>", f"<code>{e(x['sha256'])}</code>"]
                                              for x in f["files"]]) + "</details>"
               "<p class=soft>Research only. Nothing here is advice to trade.</p>")
    script = f"<script>{SCRIPT}</script>" if len(f["nifty"]) > 1 else ""
    return ("<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport "
            "content='width=device-width,initial-scale=1'><meta http-equiv=Content-Security-Policy "
            "content=\"default-src 'none';style-src 'unsafe-inline';script-src 'unsafe-inline'\">"
            f"<title>NIFTY report {f['day']}</title><style>{STYLE}</style></head><body><main>"
            + "".join(out) + f"</main>{script}</body></html>")

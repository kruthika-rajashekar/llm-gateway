"""A live dashboard page, built with Python only (HTML + CSS, no JavaScript).

It refreshes itself every 5 seconds and shows today's traffic, providers,
fallbacks, masked personal data, cost, users' limits and recent requests.
"""

from datetime import datetime, timedelta, timezone
from html import escape


def _pill(status: str) -> str:
    return {"ok": "ok", "pending": "warn"}.get(status, "bad")


def _bar(value: float, maximum: float) -> str:
    width = 0 if maximum <= 0 else min(100, round(value / maximum * 100))
    return f'<div class="bar"><span style="width:{width}%"></span></div>'


def _local_time(value, offset_minutes: int) -> str:
    """Show a stored UTC time in local time (IST by default)."""
    if isinstance(value, str):
        value = datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(minutes=offset_minutes))).strftime("%d %b %H:%M:%S")


def render_dashboard(stats: dict, health: dict, offset_minutes: int = 330) -> str:
    success = f"{stats['ok'] / stats['total'] * 100:.0f}%" if stats["total"] else "-"
    cards = [
        ("Requests today", str(stats["total"])),
        ("Success rate", success),
        ("Saved by fallback", str(stats["fallbacks"])),
        ("Personal values masked", str(stats["masked"])),
        ("Blocked by limits", str(stats["rejected"])),
        ("Estimated cost", f"${stats['cost_usd']:.4f}"),
    ]
    card_html = "".join(f'<div class="card"><div class="num">{escape(v)}</div><div class="lbl">{escape(k)}</div></div>'
                        for k, v in cards)

    provider_rows = []
    for name, info in health["providers"].items():
        p = next((x for x in stats["providers"] if x["provider"] == name), None)
        status = "ready" if info["configured"] else "no API key"
        if info["circuit"] != "closed":
            status = "paused " + info["circuit"].replace("open ", "")
        css = "ok" if status == "ready" else ("warn" if status == "no API key" else "bad")
        provider_rows.append(
            f"<tr><td><b>{escape(name)}</b><br><span class='muted'>{escape(str(info['model']))}</span></td>"
            f"<td><span class='pill {css}'>{escape(status)}</span></td>"
            f"<td>{p['requests'] if p else 0}</td><td>{p['avg_latency_ms'] if p else '-'} ms</td>"
            f"<td>{p['tokens'] if p else 0}</td><td>${(p['cost_usd'] if p else 0):.4f}</td></tr>")

    user_rows = "".join(
        f"<tr><td>{escape(u['name'])}</td><td>{u['requests']} / {u['limit']}{_bar(u['requests'], u['limit'])}</td>"
        f"<td>${u['cost_usd']:.4f}</td></tr>" for u in stats["users"]) or "<tr><td colspan=3>No users yet</td></tr>"

    recent_rows = "".join(
        f"<tr><td>{escape(_local_time(r['time'], offset_minutes))}</td><td>{escape(str(r['user']))}</td>"
        f"<td>{escape(str(r['provider'] or '-'))}</td>"
        f"<td><span class='pill {_pill(r['status'])}'>{r['http_status'] or ''} {escape(r['status'])}</span></td>"
        f"<td>{r['latency_ms']} ms</td><td>{r['masked']}</td><td>{'yes' if r['fallback'] else ''}</td>"
        f"<td>${r['cost_usd']:.5f}</td></tr>" for r in stats["recent"]
    ) or "<tr><td colspan=8>No requests yet. Run: python scripts/demo.py</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,"><title>LLM Gateway dashboard</title>
<style>
body{{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#f5f7fa;color:#17202a}}
header{{background:#14324f;color:#fff;padding:22px 32px}} header h1{{margin:0;font-size:22px}}
header p{{margin:4px 0 0;opacity:.8;font-size:14px}} main{{padding:24px 32px;max-width:1150px}}
.cards{{display:grid;grid-template-columns:repeat(6,1fr);gap:12px}} @media(max-width:900px){{.cards{{grid-template-columns:repeat(2,1fr)}}}}
.card{{background:#fff;border:1px solid #e1e6ec;border-radius:10px;padding:14px}}
.num{{font-size:26px;font-weight:700}} .lbl{{color:#5b6672;font-size:13px}}
h2{{font-size:16px;margin:26px 0 10px}} table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e1e6ec;border-radius:10px;overflow:hidden;font-size:14px}}
th,td{{padding:9px 12px;border-bottom:1px solid #eef1f4;text-align:left;vertical-align:top}} th{{background:#f0f3f7;font-size:12px;text-transform:uppercase;color:#5b6672}}
.muted{{color:#7a8590;font-size:12px}} .pill{{padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600}}
.ok{{background:#e3f5e8;color:#1a7f37}} .warn{{background:#fef3dc;color:#a15c07}} .bad{{background:#fde8e6;color:#b42318}}
.bar{{height:6px;background:#eceff3;border-radius:9px;margin-top:5px;width:140px}} .bar span{{display:block;height:100%;background:#1f6fb2;border-radius:9px}}
footer{{color:#7a8590;font-size:12px;padding:0 32px 30px}}
</style></head><body>
<header><h1>LLM Gateway</h1><p>Privacy shield · automatic fallback · usage limits · database: {escape(health['database'])} · refreshes every 5 s</p></header>
<main>
<div class="cards">{card_html}</div>
<h2>Providers (tried in this order)</h2>
<table><tr><th>Provider</th><th>Status</th><th>Answered today</th><th>Avg latency</th><th>Tokens</th><th>Cost</th></tr>{''.join(provider_rows)}</table>
<h2>Users and daily limits</h2>
<table><tr><th>User</th><th>Requests today</th><th>Cost today</th></tr>{user_rows}</table>
<h2>Recent requests <span class="muted">(prompts and replies are never stored)</span></h2>
<table><tr><th>Time</th><th>User</th><th>Provider</th><th>Result</th><th>Latency</th><th>Masked</th><th>Fallback</th><th>Cost</th></tr>{recent_rows}</table>
</main><footer>Costs are estimates from token counts and the prices in your .env file.</footer>
</body></html>"""

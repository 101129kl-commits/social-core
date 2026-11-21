"""Usage-header parsing: X-App-Usage, X-Business-Use-Case-Usage.

Meta's best practice: once limited, STOP calling; continuing increases the
call count and delays recovery. The BUC header carries
estimated_time_to_regain_access (minutes) - trust it over a guess.
"""

import json


def _parse(headers, name):
    raw = None
    for k, v in (headers or {}).items():
        if k.lower() == name.lower():
            raw = v
            break
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def app_usage(headers):
    """{"call_count": pct, "total_time": pct, "total_cputime": pct} or None."""
    return _parse(headers, "X-App-Usage")


def buc_usage(headers):
    """{page_id: {call_count, total_time, estimated_time_to_regain_access}}."""
    return _parse(headers, "X-Business-Use-Case-Usage")


def cooldown_from_headers(headers, default_s):
    """Seconds to back off, honoring estimated_time_to_regain_access."""
    buc = buc_usage(headers)
    if isinstance(buc, dict):
        mins = [v.get("estimated_time_to_regain_access", 0)
                for v in buc.values() if isinstance(v, dict)]
        mins = [m for m in mins if isinstance(m, (int, float)) and m > 0]
        if mins:
            return int(min(mins) * 60)
    app = app_usage(headers)
    if isinstance(app, dict):
        pct = app.get("call_count", 0)
        if isinstance(pct, (int, float)) and pct >= 100:
            return max(default_s, 900)
    return default_s

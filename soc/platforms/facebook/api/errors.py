"""Graph API error -> drain-runner action mapping (research §4A/§7).

Documented codes: 4 app limit, 17 user limit, 32 page-with-user-token limit,
329 progressive backoff, 368 deemed abusive, 459 checkpointed session,
506 duplicate post, 613 custom limit (sub 1996 = inconsistent volume),
80001/80006 BUC throttles, 283 missing permission, 190 invalid token.
"""

from dataclasses import dataclass

RETRY = "retry_backoff"
COOLDOWN = "cooldown"        # identity-level: stop calling until ts
NEEDS_HUMAN = "needs_human"
PERMANENT = "permanent"
REWRITE = "rewrite"          # duplicate content: human/AI must rewrite text


@dataclass
class Decision:
    action: str
    cooldown_s: int
    message: str
    needs_human: bool = False
    rewrite: bool = False


def classify(err) -> Decision:
    """err: object with .code, .subcode, .message (GraphError-shaped)."""
    code = err.code or 0
    sub = err.subcode

    if code == 4:
        return Decision(COOLDOWN, 900, "app-level rate limit (4): stop calling")
    if code in (17, 32):
        return Decision(COOLDOWN, 1800, f"user/page rate limit ({code})")
    if code == 329:
        return Decision(RETRY, 120, "progressive backoff (329)")
    if code == 613:
        if sub == 1996:
            return Decision(COOLDOWN, 1800,
                            "custom limit 613/1996: inconsistent API request "
                            "volume - stabilize your request pattern")
        return Decision(COOLDOWN, 1800, "custom limit (613)")
    if code == 368:
        return Decision(COOLDOWN, 3600,
                        "action deemed abusive (368): drop rate immediately")
    if code == 459:
        return Decision(NEEDS_HUMAN, 0,
                        "session checkpointed (459): resolve checkpoint in a "
                        "browser before continuing", needs_human=True)
    if code == 506:
        return Decision(NEEDS_HUMAN, 0,
                        "duplicate post (506): rewrite the content and retry",
                        needs_human=True, rewrite=True)
    if code == 283:
        return Decision(NEEDS_HUMAN, 0,
                        "missing permission (283): grant pages_read_engagement"
                        "/PPCA or switch track", needs_human=True)
    if code in (190, 102):
        return Decision(NEEDS_HUMAN, 0,
                        "invalid/expired token (190/102): refresh token",
                        needs_human=True)
    if 80000 <= code <= 80999:
        return Decision(COOLDOWN, 1800,
                        f"BUC throttle ({code}): stop calling, read usage "
                        f"headers, batch")
    if code in (100, 104, 200, 230, 2311, 2312):
        return Decision(PERMANENT, 0, f"bad request ({code}): {err.message}")
    return Decision(RETRY, 300, f"unclassified Graph error {code}: "
                                f"{err.message}")

# Checkpoint / block decoder (research §7)

Read the *type* of block as a diagnostic. Enforcement is a score crossing a
moving threshold, and it is retroactive — a wave of the same symptom across
accounts means the network layer, not you.

| Symptom | Layer that fired | Response |
|---|---|---|
| Photo-ID verification request | Identity clustering (duplicate/fake) | Usually terminal for that account; submitting the same ID across accounts permanently links them |
| SMS/email confirmation prompt | Login anomaly (new device/location/IP) | Recoverable; if it fires on an unchanged environment, suspect proxy instability |
| "Confirm your identity" + friend-photo quiz | Soft authenticity check | New accounts often can't pass — argues for slow warm-up |
| Temporary block on commenting/messaging/posting (UI: "You're moving too fast") | Behavioral velocity | Slow down, wait it out, resume at a lower rate |
| Ad account disabled, profile alive | Payment / Business Manager association | Look at shared cards, pixels, Pages |
| Immediate ban of a brand-new account | Registration screening | Pre-flagged: IP range, phone history, email domain, known fingerprint |
| Comments "seen less" / hidden / ranked low | Coordinated-fake-engagement or spam classifier | Reduce volume, add specificity, stop boilerplate |
| Reach/monetization silently gone | 2025 spam crackdown | Cut hashtag walls, unrelated captions, duplicate media |
| API `368` "deemed abusive" | Anti-abuse rate | Drop rate immediately (daemon: 1 h cooldown) |
| API `459` session invalid / checkpointed | Checkpoint | needs_human: resolve checkpoint before continuing |
| API `506` duplicate post | Duplicate content | needs_human: rewrite text, never re-send as-is |
| API `613` sub `1996` | Inconsistent request volume | Stabilize request pattern (daemon: 30 min cooldown) |
| API `80001`/`80006`/`613`/`4`/`17`/`32` | Throttled | Stop calling; read usage headers; batch |
| API `283` missing permission | App permission | needs_human: grant permission / PPCA |
| API `190` invalid token | Token expiry | needs_human: refresh token |

## Warm-up schedule (research §5, Meta concentrates detection near registration)

| Period | Do | Don't |
|---|---|---|
| Days 1–3 | log in, browse, scroll; two short sessions/day | profile edits, friend requests, groups, posts |
| Days 4–7 | complete profile gradually; a handful of friends; a few reactions | commercial activity |
| Week 2 | join 2–3 groups; comment occasionally; maybe one post | bulk anything |
| Week 3+ | begin the real purpose, ramping slowly | — |

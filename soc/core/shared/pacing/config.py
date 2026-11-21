"""Shared limits dataclass used by both projects' config loaders.

Two things were added for the multi-platform build (docs/PLAN-v3.md ①②), both
because a single number cannot describe two platforms:

  * `send_caps`  — a per-action-kind daily cap. PTT needs
    `push 20 / post 3 / mail 5` and a station-wide `total 30`; one
    `daily_comment_cap` cannot say that, and pretending "comment" means
    everything is how a cap silently stops meaning anything. The table is
    written in TOML as `[limits.send_caps]`, and the key `total` inside it
    overrides the platform-wide daily total.
  * `out_of_window_action` — what the pacer does outside the send window:
    `wait` (Facebook: postpone to the next opening, which is what fb2 has
    always done) or `require_human` (PTT quiet hours: the decision belongs to
    a person, not to a clock). PTT's own contract says quiet hours escalate;
    fb2's says waiting must not burn a retry. Both are kept, per platform.

`daily_comment_cap` keeps its legacy name — it is the shipped knob operators
already know, and renaming it would break every existing config.toml for the
sake of tidiness. Its meaning is "the daily total across kinds";
`send_caps.total` wins when both are set, and `Budget` says which one stopped
an action so a reader of `status`/`trace` can tell the two apart.
"""

from dataclasses import dataclass, field, fields
import re

_HOURS_RE = re.compile(r"^\d{1,2}:\d{2}-\d{1,2}:\d{2}$")
WINDOW_ACTIONS = ("wait", "require_human")


@dataclass
class Limits:
    daily_comment_cap: int = 60
    hourly_soft_cap: int = 12
    median_gap_s: float = 900.0
    gap_sigma: float = 0.8
    gap_floor_s: float = 60.0
    active_hours: str = "09:00-23:00"
    weekend_rest: bool = False
    react_mix_rate: float = 0.15  # fraction of actions that are reactions
    # per-action-kind daily caps: {kind: n}; "total" inside it overrides
    # daily_comment_cap for the platform as a whole. Empty = one shared cap.
    send_caps: dict = field(default_factory=dict)
    # wait | require_human: what happens to work that falls outside
    # `active_hours`. Platform semantics, not a style preference.
    out_of_window_action: str = "wait"
    # read-side budget (fb_army scout): reads are actions too - Meta's EDM
    # team watches request volume, and a browser that scrapes 500 posts in
    # 5 minutes looks nothing like a human browsing their groups.
    daily_read_cap: int = 120
    read_median_gap_s: float = 900.0
    read_gap_sigma: float = 0.7
    read_gap_floor_s: float = 45.0

    def total_daily_cap(self):
        """The platform-wide daily total, however it was spelled."""
        t = (self.send_caps or {}).get("total")
        return int(t) if t else int(self.daily_comment_cap)

    @classmethod
    def from_mapping(cls, m):
        names = {f.name for f in fields(cls)}
        unknown = set(m) - names
        if unknown:
            raise ValueError(f"unknown limits keys: {sorted(unknown)}")
        obj = cls(**{k: v for k, v in m.items() if k in names})
        obj.send_caps = _clean_caps(obj.send_caps)
        ah = str(obj.active_hours or "").strip()
        if ah and not _HOURS_RE.match(ah):
            # better to die at load than at the first drain: a typo here used
            # to surface only when the pacer tried to build its window
            raise ValueError(
                f"active_hours wants HH:MM-HH:MM (it may wrap past midnight, "
                f"e.g. '22:00-02:00'), got {obj.active_hours!r}")
        if str(obj.out_of_window_action or "").strip().lower() \
                not in WINDOW_ACTIONS:
            raise ValueError(
                f"out_of_window_action must be one of "
                f"{'|'.join(WINDOW_ACTIONS)}, got "
                f"{obj.out_of_window_action!r} — 'wait' postpones to the next "
                f"opening (what fb2 does), 'require_human' asks a person "
                f"(what PTT quiet hours do)")
        return obj


def _clean_caps(caps):
    """Validate the per-kind cap table. The core has no idea which kinds
    exist (packs declare them), so it checks shape, not names."""
    if caps is None:
        return {}
    if not isinstance(caps, dict):
        raise ValueError(
            f"send_caps must be a table of kind = count, got "
            f"{type(caps).__name__} — write it as [limits.send_caps] in the "
            f"config file, or `config set limits.send_caps post=3,mail=5`")
    out = {}
    for key, value in caps.items():
        kind = str(key).strip()
        if not kind or "." in kind or " " in kind:
            raise ValueError(
                f"send_caps key {key!r} is not an action kind: no spaces, "
                f"no dots (kinds are the words the pack publishes, like "
                f"'comment', 'post', 'push')")
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError(
                f"send_caps.{kind} wants a whole number of sends per day, "
                f"got {value!r}")
        if n <= 0:
            raise ValueError(
                f"send_caps.{kind} = {n}: a cap of 0 means 'never do that "
                f"kind', which is what an unbound [write] purpose is for; "
                f"a cap here must be at least 1 or the queue can only wait "
                f"for a morning that never spends it")
        out[kind] = n
    return out

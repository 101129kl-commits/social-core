"""Shared limits dataclass used by both projects' config loaders."""

from dataclasses import dataclass, field, fields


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
    # read-side budget (fb_army scout): reads are actions too - Meta's EDM
    # team watches request volume, and a browser that scrapes 500 posts in
    # 5 minutes looks nothing like a human browsing their groups.
    daily_read_cap: int = 120
    read_median_gap_s: float = 900.0
    read_gap_sigma: float = 0.7
    read_gap_floor_s: float = 45.0

    @classmethod
    def from_mapping(cls, m):
        names = {f.name for f in fields(cls)}
        unknown = set(m) - names
        if unknown:
            raise ValueError(f"unknown limits keys: {sorted(unknown)}")
        return cls(**{k: v for k, v in m.items() if k in names})

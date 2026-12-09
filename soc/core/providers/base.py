"""Provider contracts (read side and write side) + the canonical row.

A provider is a plain Python class registered in an entry-point group
(`soc.core.readers` / `soc.core.writers` / `facebook.notifiers`); built-ins are shipped
in this distribution. Nothing in the core knows what a Playwright page or
a Graph id is — every provider must hand over, and accept, this module's
neutral shapes:

  read  : read_feed / read_comments / read_replies / read_profile
          -> list[dict] canonical rows (see canonical())
  write : send(Action) -> SendResult; MUST NOT sleep or look at the
          clock: pacing belongs to the core pacer (research: a provider
          that schedules its own sends creates a second behavioural tempo)

Failures travel as typed exceptions, never as return codes:
  readers    ReadBudgetExhausted / ReadUnavailable / SelectorDrift
  writers    RetryLater / Blocked / NeedsHuman / Permanent
             (imported from the shared queue's status machine)
"""

from dataclasses import dataclass, field
from time import time as _now

from ..shared.queue.runner import (Blocked, NeedsHuman, Permanent,  # noqa: F401
                                   RetryLater)

PURPOSES_READ = ("feed", "comments", "replies", "profile")
KINDS_WRITE = ("page_comment", "group_comment", "reply_comment",
               "group_post", "page_post", "react")
# kind -> which [write] binding it follows
WRITE_PURPOSE = {
    "page_comment": "comment", "group_comment": "comment",
    "reply_comment": "reply", "group_post": "post", "page_post": "post",
    "react": "react",
}
ROW_KINDS = ("post", "comment", "reply_to_self", "notification", "person")


class ProviderError(Exception):
    """Provider is misconfigured / unusable: a risk finding, not a crash."""


class ReadBudgetExhausted(ProviderError):
    """Today's read quota is gone (old exit code 5). Stop reading, do not
    retry: read volume is itself a detection signal."""


class ReadUnavailable(ProviderError):
    """Session down / network / page gone for this one fetch."""


class SelectorDrift(ProviderError):
    """The provider's own locators match nothing: needs facebook doctor/x-probe."""


class WriteUnsupported(ProviderError):
    """This writer cannot do that action kind (capabilities() said no)."""


@dataclass
class Ctx:
    """Everything a provider may need, resolved by the core. Providers get
    this instead of the Config object: they must not reach into app config,
    and secrets arrive pre-resolved from the environment."""
    identity: str
    kind: str = ""                       # "read"/"write" (informational)
    name: str = ""                       # provider name
    opts: dict = field(default_factory=dict)
    secrets: dict = field(default_factory=dict)
    paths: object = None
    limits: object = None
    kv: object = None                    # state.kv_get/kv_set for counters
    tz: str = "Asia/Taipei"
    headless: bool | None = None
    now_fn: object = _now

    def resolve(self, p):
        """Repo-relative path resolution (a provider never depends on cwd)."""
        from pathlib import Path
        q = Path(str(p))
        if q.is_absolute():
            return q
        repo = getattr(self.paths, "repo", None) or \
            getattr(self.paths, "state", ".")
        return (Path(repo) / q).resolve()


@dataclass
class Target:
    """What to read/write. url and external_id are BOTH carried so any
    provider can use whichever it understands (that is precisely what the
    old if route.route == "api": ... else: ... branching needed)."""
    url: str = ""
    external_id: str = ""
    container: str = ""                  # container_key() of the container
    name: str = ""                       # display name (person lookups)
    marker: str = ""                     # text locating a specific comment

    @property
    def ok(self):
        return bool(self.url or self.external_id)


@dataclass
class SendResult:
    status: str = "ok"                   # ok | unverified
    ref: str = ""                        # provider-side id / permalink
    note: str = ""


@dataclass
class Action:
    """What the core asks a writer to do (already text-pipeline-checked)."""
    id: int = 0
    kind: str = "page_comment"
    text: str = ""
    target: Target = None
    identity: str = ""
    reaction: str = "LIKE"

    def payload(self):
        return {"kind": self.kind, "text": self.text, "url": self.target.url,
                "external_id": self.target.external_id,
                "container": self.target.container, "marker":
                    self.target.marker, "reaction": self.reaction,
                "identity": self.identity}


# ------------------------------------------------------------- canonical rows
def canonical(kind, author="", text="", url="", external_id="", container="",
              person_url="", ts=0.0, time_label="", marker="",
              respond_to="", raw=None):
    """The one row shape every read provider must emit.

    kind: post | comment | reply_to_self | notification | person
    url:  permalink / target URL of the thing observed (writer uses it)
    person_url: the author's profile URL (notables research)
    external_id: Graph-style id when the source has one
    respond_to: "comment" -> a reply to this row goes under the comment
    """
    return {
        "kind": kind, "author": author or "", "text": text or "",
        "url": url or "", "external_id": external_id or "",
        "container": container or "", "person_url": person_url or "",
        "ts": float(ts or 0), "time_label": time_label or "",
        "marker": marker or "", "respond_to": respond_to or "",
        "raw": raw if isinstance(raw, dict) else {},
    }


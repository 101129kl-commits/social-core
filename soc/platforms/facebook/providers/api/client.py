"""Minimal Graph API client with appsecret_proof and dry-run mode.

Route A of the research doc: we are an allowed bot; optimize for rate limits
and quality, not stealth. Meta's best practice: stop calling once limited.
"""

import hashlib
import hmac
import time

import requests

BASE = "https://graph.facebook.com"


class GraphError(Exception):
    """A Graph API error payload, with the HTTP headers kept for usage data."""

    def __init__(self, payload, headers=None, status=None):
        err = payload.get("error", {})
        self.payload = payload
        self.headers = headers or {}
        self.status = status
        self.code = err.get("code")
        self.subcode = err.get("error_subcode")
        self.type = err.get("type")
        self.message = err.get("message", str(payload)[:200])
        self.fbtrace = err.get("fbtrace_id")
        super().__init__(f"[{self.code}/{self.subcode}] {self.message} "
                         f"(fbtrace={self.fbtrace})")


class GraphAPI:
    def __init__(self, token, app_id=None, app_secret=None,
                 version="v23.0", session=None, dry_run=False):
        self.token = token
        self.app_id = app_id
        self.app_secret = app_secret
        self.version = version
        self.dry_run = dry_run
        self._s = session or requests.Session()

    def appsecret_proof(self):
        """HMAC-SHA256(app_secret, access_token), hex. Required when the app
        has 'secure requests' enabled; harmless otherwise."""
        if not self.app_secret:
            return None
        return hmac.new(self.app_secret.encode(), self.token.encode(),
                        hashlib.sha256).hexdigest()

    def _params(self, params=None):
        p = dict(params or {})
        p["access_token"] = self.token
        proof = self.appsecret_proof()
        if proof:
            p["appsecret_proof"] = proof
        if self.app_id:
            p.setdefault("app_id", self.app_id)
        return p

    def request(self, method, path, params=None):
        url = f"{BASE}/{self.version}/{path.lstrip('/')}"
        p = self._params(params)
        if self.dry_run:
            return {"dry_run": True, "method": method.upper(), "url": url,
                    "params": {k: ("<token>" if k in
                                   ("access_token", "appsecret_proof") else v)
                               for k, v in p.items()}}, {}
        resp = self._s.request(method.upper(), url, params=p, timeout=30)
        try:
            body = resp.json()
        except ValueError:
            raise GraphError({"error": {"message": resp.text[:300]}},
                             dict(resp.headers), resp.status_code)
        if isinstance(body, dict) and "error" in body:
            raise GraphError(body, dict(resp.headers), resp.status_code)
        return body, dict(resp.headers)

    # ---- read side ---------------------------------------------------------
    def get(self, path, params=None):
        return self.request("GET", path, params)

    def comments(self, object_id, limit=25, after=None):
        p = {"limit": limit}
        if after:
            p["after"] = after
        body, _ = self.get(f"{object_id}/comments", p)
        return body

    def posts(self, object_id, fields, limit=25, after=None):
        """A Page/user's own wall posts (/{id}/posts)."""
        p = {"limit": limit, "fields": fields}
        if after:
            p["after"] = after
        body, _ = self.get(f"{object_id}/posts", p)
        return body

    def my_feed(self, fields, limit=25, after=None, filter="all"):
        """Own timeline in user mode (/{me}/feed); filter=all includes
        friends' posts we engaged with. Reading own activity is allowed
        without PPCA; commenting on *others'* content is what needs 283."""
        p = {"limit": limit, "fields": fields, "filter": filter}
        if after:
            p["after"] = after
        body, _ = self.get("me/feed", p)
        return body

    # ---- write side ----------------------------------------------------------
    def post_feed(self, target, message):
        body, _ = self.request("POST", f"{target}/feed", {"message": message})
        return body

    def comment(self, object_id, message):
        body, _ = self.request("POST", f"{object_id}/comments",
                               {"message": message})
        return body

    def reply_comment(self, comment_id, message):
        body, _ = self.request("POST", f"{comment_id}/comments",
                               {"message": message})
        return body

    def react(self, object_id, reaction="LIKE"):
        body, _ = self.request("POST", f"{object_id}/reactions",
                               {"type": reaction})
        return body

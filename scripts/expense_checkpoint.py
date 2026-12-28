"""One hosted batch, one opaque reservation on the existing state branch."""
import base64
import hashlib
import math
import os
import re
import secrets

BRANCH = "automation-state"
FILE = ".state/reconcile-gate-v1"
ENTRY = "/contents/" + FILE


def require(ok):
    if not ok:
        raise RuntimeError("reconciliation_hold")


def identity(text):
    require(isinstance(text, str) and re.fullmatch(
        r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})", text))
    return text.lower().replace("-", "")


def confirmed(change, reply):
    require(type(reply) is dict and reply.get("ok") is True and
            reply.get("found") is True and reply.get("updated") is True and
            reply.get("target_date") == change["date"])
    page = identity(reply.get("page_id"))
    require(change["page_id"] is None or identity(change["page_id"]) == page)
    ids = reply.get("expenses_page_ids")
    require(type(ids) is list and type(reply.get("expenses_count")) is int and
            reply["expenses_count"] == len(ids) and type(change["after_relation"]) is list)
    keys = sorted(map(identity, ids))
    require(len(keys) == len(set(keys)) and keys == sorted(map(identity, change["after_relation"])))
    amount, expected = reply.get("expenses_total"), change["after_total"]
    require(all(type(x) in (int, float) and math.isfinite(x) for x in (amount, expected)))
    require(abs(amount - expected) < 1e-7)


def blob(raw):
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


class Batch:
    def __init__(self):
        self.opened = self.pending = False
        self.seen = set()

    def _read(self):
        r = self.http.get(self.url, params={"ref": BRANCH}, **self.options)
        require(r.status_code == 200)
        obj = r.json()
        require(obj["type"] == "file" and obj["path"] == FILE and obj["encoding"] == "base64")
        raw = base64.b64decode(obj["content"].replace("\n", ""), validate=True)
        require(re.fullmatch(rb"v1 (ready|held) [0-9a-f]{32}\n", raw) and obj["sha"] == blob(raw))
        return raw

    def _replace(self, previous, mode):
        # A new random generation prevents a stale ready->held CAS after a complete cycle.
        raw = ("v1 " + mode + " " + secrets.token_hex(16) + "\n").encode("ascii")
        body = {"message": "chore(state): rotate batch gate", "branch": BRANCH,
                "sha": blob(previous), "content": base64.b64encode(raw).decode("ascii")}
        r = self.http.put(self.url, json=body, **self.options)
        require(r.status_code == 200 and r.json()["content"]["sha"] == blob(raw))
        require(self._read() == raw)
        return raw

    def start(self, apply):
        if not apply:
            return
        require(not self.opened)
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        require(os.environ.get("GITHUB_ACTIONS") == "true" and
                os.environ.get("GITHUB_REF") == "refs/heads/main" and
                os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch") and
                os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and
                re.fullmatch(r"[a-zA-Z0-9-]+/notion-diary-automation", repo))
        token = os.environ.pop("RECONCILE_GATE_TOKEN", "")
        require(token)
        import requests
        self.http = requests.Session()
        self.http.trust_env = False
        self.options = dict(timeout=12, allow_redirects=False,
                            headers={"Authorization": "Bearer " + token, "Cache-Control": "no-cache"})
        self.url = "https://api.github.com/repos/" + repo + ENTRY
        old = self._read()
        require(old.startswith(b"v1 ready "))
        self.lease = self._replace(old, "held")
        self.opened = True

    def submit(self, change, rebuild):
        require(self.opened and not self.pending)
        day = change["date"]
        require(day not in self.seen)
        self.seen.add(day)
        self.pending = True
        try:
            result = rebuild(day)
            confirmed(change, result)
        except Exception:
            # Do not enter the ordinary failure loop after a potentially committed write.
            raise SystemExit("reconciliation_hold") from None
        self.pending = False
        return result

    def close(self):
        if self.opened and not self.pending:
            self.opened = False
            self._replace(self.lease, "ready")
        if hasattr(self, "http"):
            self.http.close()

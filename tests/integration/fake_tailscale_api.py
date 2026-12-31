"""A fake of Tailscale's API as roles/tailscale_policy calls it, over HTTPS on loopback, answering from a state file a
test can change between runs, as an admin saving in the console would.

Written from what the real API answered on 2026-12-30 (roles/tailscale_policy/README.md, "What was seen on the real
tailnet") and Tailscale's API documentation:

- POST /api/v2/oauth/token, form-encoded client_id, client_secret and grant_type client_credentials, answers a bearer
  token valid for an hour, its scope the one asked for (policy_file or policy_file:read), or the client's own
  (policy_file with the two companions the console adds) when none is asked for. A wrong client is 401.
- GET /api/v2/tailnet/-/acl answers the policy as HuJSON, the text as it was saved, with Accept: application/hujson,
  and as JSON otherwise, exactly the HuJSON parsed; both with the same ETag, the SHA-256 of the HuJSON text, quoted. A
  token without policy_file gets 404 {"message": "not found"}, as a feature_settings token did.
- POST /api/v2/tailnet/-/acl/validate always answers 200: {} for a good policy; {"message": ...} for one that does not
  parse; {"message": "test(s) failed", "data": [{"user": ..., "errors": [...]}]} when the state's failing_tests holds
  them, since the fake does not evaluate a policy's tests itself.
- POST /api/v2/tailnet/-/acl saves the body as the new policy when If-Match is the current ETag (412 otherwise), it
  parses (400) and no test fails (400 with the tests' errors); it needs policy_file itself, not :read (403).
- GET and PATCH /api/v2/tailnet/-/settings: the console's lock, aclsExternallyManagedOn and aclsExternalLink, the
  latter absent while unset; a read token sees them, a PATCH needs policy_file. refuse_lock answers the PATCH 403.

Every error is {"message": ...}. answers in the state overrides one call's answer, "<METHOD> <path>": [status, body],
for 429 and the like; answers_after_write replaces answers once a write is saved, for a call that fails right after a
write Tailscale accepted, as the read-back. Each request is logged as a JSON line: method, path, the token's scope
(none without a valid one), the names of the form's fields (the token call's alone has a form), and If-Match, so a
test can tell what was called with what; no value of the form is logged.

    python fake_tailscale_api.py --port 8443 --cert server.pem --key server.key --state api.json --log calls.jsonl

The state: {"client_id", "client_secret", "policy" (HuJSON text), "settings", "failing_tests", "refuse_lock",
"answers", "answers_after_write"}.
"""

import argparse
import hashlib
import json
import os
import ssl
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()
API = "/api/v2"
ACL = f"{API}/tailnet/-/acl"
SETTINGS = f"{API}/tailnet/-/settings"
COMPANIONS = "devices:core:read devices:posture_attributes policy_file"


def _strip(text):
    """HuJSON as JSON: comments, then commas before a closing bracket, dropped outside strings."""

    def walk(text, step):
        out, i = [], 0
        while i < len(text):
            if text[i] == '"':
                j = i + 1
                while j < len(text) and text[j] != '"':
                    j += 2 if text[j] == "\\" else 1
                out.append(text[i : j + 1])
                i = j + 1
            else:
                kept, i = step(text, i)
                out.append(kept)
        return "".join(out)

    def comment(text, i):
        if text.startswith("//", i):
            end = text.find("\n", i)
            return "", len(text) if end < 0 else end
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            return "", len(text) if end < 0 else end + 2
        return text[i], i + 1

    def comma(text, i):
        if text[i] == "," and text[i + 1 :].lstrip()[:1] in ("]", "}"):
            return "", i + 1
        return text[i], i + 1

    return walk(walk(text, comment), comma)


def parse(text):
    """(data, None), or (None, a message like Tailscale's) for a body that does not parse."""
    try:
        return json.loads(_strip(text)), None
    except json.JSONDecodeError as error:
        return None, f"line {error.lineno}, column {error.colno}: parsing value: {error.msg}"


def etag(text):
    return '"' + hashlib.sha256(text.encode()).hexdigest() + '"'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _state(self):
        with open(self.server.state_path) as handle:
            return json.load(handle)

    def _save(self, state):
        with open(self.server.state_path, "w") as handle:
            json.dump(state, handle, indent=1)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()

    def _send(self, status, body, content_type="application/json", headers=()):
        payload = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def _scope(self):
        auth = self.headers.get("Authorization") or ""
        return self.server.tokens.get(auth.removeprefix("Bearer ")) if auth.startswith("Bearer ") else None

    def _log(self, path, scope, fields=()):
        entry = {"method": self.command, "path": path, "scope": scope, "fields": list(fields)}
        entry["if_match"] = self.headers.get("If-Match")
        with open(self.server.call_log, "a") as log:
            log.write(json.dumps(entry) + "\n")

    def _handle(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self._body()
        with LOCK:
            state = self._state()
            if path == f"{API}/oauth/token":
                form = dict(urllib.parse.parse_qsl(body))
                self._log(path, None, fields=sorted(form))
                override = state.get("answers", {}).get(f"{self.command} {path}")
                if override:
                    return self._send(*override)
                return self._token(state, form)
            scope = self._scope()
            self._log(path, scope)
            override = state.get("answers", {}).get(f"{self.command} {path}")
            if override:
                return self._send(*override)
            if scope is None:
                return self._send(401, {"message": "API token invalid"})
            scopes = scope.split()
            reads = "policy_file" in scopes or "policy_file:read" in scopes
            writes = "policy_file" in scopes
            route = {
                ("GET", ACL): lambda: self._read(state, reads),
                ("POST", f"{ACL}/validate"): lambda: self._validate(state, body, reads),
                ("POST", ACL): lambda: self._write(state, body, writes),
                ("GET", SETTINGS): lambda: self._settings(state, reads),
                ("PATCH", SETTINGS): lambda: self._lock(state, body, writes),
            }.get((self.command, path))
            if route is None:
                return self._send(404, {"message": "not found"})
            return route()

    do_GET = do_POST = do_PATCH = _handle

    def _token(self, state, form):
        if form.get("grant_type") != "client_credentials":
            return self._send(400, {"message": "unsupported grant type"})
        if form.get("client_id") != state["client_id"] or form.get("client_secret") != state["client_secret"]:
            return self._send(401, {"message": "invalid client credentials"})
        asked = form.get("scope") or COMPANIONS
        if any(scope not in ("policy_file", "policy_file:read", *COMPANIONS.split()) for scope in asked.split()):
            return self._send(400, {"message": f"scope {asked} is not granted to this client"})
        token = os.urandom(16).hex()
        self.server.tokens[token] = asked
        return self._send(200, {"access_token": token, "token_type": "Bearer", "expires_in": 3600, "scope": asked})

    def _read(self, state, reads):
        if not reads:
            return self._send(404, {"message": "not found"})
        text = state["policy"]
        headers = [("ETag", etag(text))]
        if "application/hujson" in (self.headers.get("Accept") or ""):
            return self._send(200, text, "application/hujson", headers)
        return self._send(200, parse(text)[0], "application/json", headers)

    def _validate(self, state, body, reads):
        if not reads:
            return self._send(404, {"message": "not found"})
        _, error = parse(body)
        if error:
            return self._send(200, {"message": error})
        if state.get("failing_tests"):
            return self._send(200, {"message": "test(s) failed", "data": state["failing_tests"]})
        return self._send(200, {})

    def _write(self, state, body, writes):
        if not writes:
            return self._send(403, {"message": "this token's scope does not allow writing the policy file"})
        if self.headers.get("If-Match") != etag(state["policy"]):
            return self._send(412, {"message": "precondition failed, invalid old hash"})
        data, error = parse(body)
        if error:
            return self._send(400, {"message": error})
        if state.get("failing_tests"):
            return self._send(400, {"message": "test(s) failed", "data": state["failing_tests"]})
        state["policy"] = body
        if "answers_after_write" in state:
            state["answers"] = state.pop("answers_after_write")
        self._save(state)
        return self._send(200, data, "application/json", [("ETag", etag(body))])

    def _settings(self, state, reads):
        if not reads:
            return self._send(404, {"message": "not found"})
        return self._send(200, state.get("settings", {"aclsExternallyManagedOn": False}))

    def _lock(self, state, body, writes):
        if not writes or state.get("refuse_lock"):
            return self._send(403, {"message": "this token's scope does not allow changing this setting"})
        given = json.loads(body or "{}")
        settings = state.get("settings", {"aclsExternallyManagedOn": False})
        settings.update({k: v for k, v in given.items() if k in ("aclsExternallyManagedOn", "aclsExternalLink")})
        state["settings"] = settings
        self._save(state)
        return self._send(200, settings)


def main():
    parser = argparse.ArgumentParser()
    for option in ("--port", "--cert", "--key", "--state", "--log"):
        parser.add_argument(option, required=True)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", int(args.port)), Handler)
    server.state_path, server.call_log, server.tokens = args.state, args.log, {}
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(args.cert, args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

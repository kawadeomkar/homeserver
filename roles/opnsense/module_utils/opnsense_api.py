"""Client for OPNsense's HTTPS API and web UI, shared by this role's modules.

The modules run on the controller. The API (``https://<router>/api/<module>/<controller>/<action>``) takes an API key
and secret as HTTP basic authentication. A configuration file can be restored only through the web UI's legacy page,
which takes a username and password and a CSRF token instead. The same web UI session may call the API too, which
is how the role does what no API user's privilege allows (stopping ISC's DHCP, granting privileges): every write then
carries the session's CSRF token in an X-CSRFToken header (Base/ApiControllerBase.php, beforeExecuteRoute). The
router's certificate is self-signed, so its SHA-256 is pinned: nothing is sent, neither the key pair nor a password,
until the server has presented that certificate.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.client
import json
import os
import re
import secrets
import ssl
import time
from urllib.parse import urlencode


def connection_argument_spec():
    """The options every module takes to reach the router: its address and port, and the certificate pin.

    ``api_host`` is checked in code rather than marked required so the role can supply it through
    ``module_defaults``.
    """
    return dict(
        api_host=dict(type="str", default=""),
        api_port=dict(type="int", default=443),
        validate_certs=dict(type="bool", default=False),
        api_cert_sha256=dict(type="str", default=""),
        api_timeout=dict(type="int", default=60),
    )


def api_argument_spec():
    """The connection options, and the API key pair of the modules that call the API, checked in code too."""
    return dict(
        connection_argument_spec(),
        api_key=dict(type="str", default="", no_log=True),
        api_secret=dict(type="str", default="", no_log=True),
    )


class OPNsenseError(Exception):
    """Any failure talking to OPNsense."""


class OPNsenseConnectionError(OPNsenseError):
    """The connection failed or timed out before an answer arrived."""


class OPNsenseCertificateError(OPNsenseError):
    """The server's certificate is not the pinned one."""


class OPNsenseAuthError(OPNsenseError):
    """The router refused the key and secret or the password, or the user lacks the privilege."""


def normalise_fingerprint(value):
    return (value or "").replace(":", "").replace(" ", "").lower()


def format_fingerprint(hexdigest):
    return ":".join(hexdigest[i : i + 2] for i in range(0, len(hexdigest), 2)).upper()


# A release as opnsense-version prints it: 26.7, 26.7.8, or with a hotfix 26.7.8_2 or, as firmware/info named the
# newest 26.7 in the lab (2026-12-29), 26.7.11p3. A development release (26.7.a_123) has a letter for its third part,
# and matches nothing.
_RELEASE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(?:[_p](\d+))?$")


def release_of(version):
    """The release without its hotfix suffix (26.7.8 for 26.7.8_2, 26.7.11 for 26.7.11p3), or "" for a version that is
    not a release."""
    match = _RELEASE.match(str(version or "").strip())
    if not match:
        return ""
    major, minor, patch = match.group(1, 2, 3)
    return f"{major}.{minor}" + (f".{patch}" if patch is not None else "")


def _context(validate_certs):
    context = ssl.create_default_context()
    # Python's default already refuses anything older; said here too, for code scanning.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if not validate_certs:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def peer_fingerprint(host, port=443, timeout=15):
    """The SHA-256 of the certificate the server at ``host`` presents, sending nothing but the TLS handshake."""
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_context(False))
    try:
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError) as exc:
        raise OPNsenseConnectionError(f"cannot connect to {host}:{port}: {exc}") from exc
    finally:
        conn.close()
    return format_fingerprint(hashlib.sha256(der).hexdigest()) if der else ""


class OPNsenseConnection:
    """HTTPS connections to one server, each checked against the pinned certificate before anything is sent."""

    def __init__(self, host, port=443, validate_certs=False, cert_sha256="", timeout=60, what="the API key"):
        if not host:
            raise OPNsenseError("no OPNsense address given")
        # With neither, the credentials would go to whatever answers on the address.
        if not validate_certs and not cert_sha256:
            raise OPNsenseCertificateError(
                f"certificate validation is off and no certificate is pinned, so nothing proves {host} is the router: "
                f"pin its certificate's SHA-256 (opnsense_api_cert_sha256), or validate certificates; {what} was not "
                "sent"
            )
        self.host = host
        self.port = port
        self.timeout = timeout
        self.what = what
        self.cert_sha256 = normalise_fingerprint(cert_sha256)
        self.context = _context(validate_certs)

    def _connect(self):
        """A connection whose server has presented the pinned certificate; nothing has been sent on it yet."""
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self.context)
        try:
            conn.connect()
        except (OSError, ssl.SSLError) as exc:
            conn.close()
            raise OPNsenseConnectionError(f"cannot connect to {self.host}:{self.port}: {exc}") from exc
        if self.cert_sha256:
            der = conn.sock.getpeercert(binary_form=True)
            actual = hashlib.sha256(der).hexdigest() if der else ""
            if actual != self.cert_sha256:
                conn.close()
                raise OPNsenseCertificateError(
                    f"the server at {self.host} presented certificate SHA-256 {format_fingerprint(actual)}, not the "
                    f"pinned one; {self.what} was not sent"
                )
        return conn

    def _send(self, method, path, body, headers):
        """(status, response headers, body bytes) of one request."""
        conn = self._connect()
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.getheaders(), response.read()
        except (OSError, http.client.HTTPException) as exc:
            raise OPNsenseConnectionError(f"{method} {path}: connection to {self.host} failed: {exc}") from exc
        finally:
            conn.close()


def _error_message(raw):
    """The errorMessage of an API error's JSON answer, or ''."""
    try:
        answer = json.loads(raw.decode(errors="replace"))
    except ValueError:
        return ""
    return str(answer.get("errorMessage") or "") if isinstance(answer, dict) else ""


class OPNsenseClient(OPNsenseConnection):
    """The API, with a key pair."""

    def __init__(self, host, api_key, api_secret, port=443, validate_certs=False, cert_sha256="", timeout=60):
        if not api_key or not api_secret:
            raise OPNsenseError("no OPNsense API key and secret given")
        super().__init__(host, port, validate_certs, cert_sha256, timeout)
        token = base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
        self._authorization = f"Basic {token}"

    def _request(self, method, path, body=None):
        headers = {"Authorization": self._authorization, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        status, _, raw = self._send(method, path, data, headers)
        if status in (401, 403):
            raise OPNsenseAuthError(
                f"{method} {path}: the router answered {status}: it refused the API key and secret, or their user "
                "lacks the privilege for this page (scripts/runbooks/opnsense.md)"
            )
        if status == 404:
            raise OPNsenseError(f"{method} {path}: the router has no such endpoint (404); is its plugin installed?")
        if status >= 400:
            said = _error_message(raw)
            if "user-config-readonly" in said:
                # Config::save() refuses for a user with "Deny config write" (26.7 enforces it on the API too).
                raise OPNsenseAuthError(
                    f'{method} {path}: the router refused to save: its API user has "Deny config write" '
                    "(user-config-readonly). Take that privilege off the user in System > Access > Users "
                    "(scripts/runbooks/opnsense.md, section 1)"
                )
            raise OPNsenseError(f"{method} {path}: the router answered {status}: {said or repr(raw[:300])}")
        return raw

    def call(self, method, path, body=None):
        """Send one request to ``path`` (``/api/...``) and return its JSON answer."""
        raw = self._request(method, path, body)
        try:
            return json.loads(raw.decode(errors="replace"))
        except ValueError as exc:
            raise OPNsenseError(f"{method} {path}: the router's answer is not JSON: {raw[:300]!r}") from exc

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, {} if body is None else body)

    def download(self, path):
        """The raw bytes ``path`` answers with, such as a configuration file."""
        return self._request("GET", path)


# What the legacy pages' CSRF handler adds to every POST form (www/csrf.inc): the session's token under a random name.
_CSRF = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]+)" autocomplete="new-password" />')
# The login form's fields (www/authgui.inc), which a page shows instead of itself to a session not logged in.
_LOGIN_FORM = 'name="usernamefld"'


def csrf_token(page):
    """(name, value) of the CSRF token a legacy page carries, or None."""
    match = _CSRF.search(page)
    return (html.unescape(match.group(1)), html.unescape(match.group(2))) if match else None


def alerts(page, kind):
    """The text of each message the legacy page shows in its alert boxes of `kind` (danger, info, warning): an input
    error list's items (print_input_errors), or a box's message (print_alert_box), without its close button."""
    found = []
    page = re.sub(r"<button\b.*?</button>", "", page, flags=re.S)
    for box in re.findall(rf'<div class="alert alert-{kind}\b[^"]*"[^>]*>(.*?)</div>\s*</div>', page, re.S):
        items = re.findall(r"<li>(.*?)</li>", box, re.S) or [box]
        for item in items:
            text = html.unescape(re.sub(r"<[^>]+>", " ", item))
            text = " ".join(text.split())
            if text:
                found.append(text)
    return found


class OPNsenseWeb(OPNsenseConnection):
    """The web UI, with a username and password: a session cookie and the legacy pages' CSRF token."""

    def __init__(self, host, port=443, validate_certs=False, cert_sha256="", timeout=60):
        super().__init__(host, port, validate_certs, cert_sha256, timeout, what="the password")
        self.cookies = {}
        self.login_path = ""
        self.token = ""

    def request(self, method, path, body=None, content_type=None, accept="text/html", extra=None):
        """(status, headers, text) of one request in the session, keeping the cookies it sets."""
        headers = {"Accept": accept} | (extra or {})
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if content_type:
            headers["Content-Type"] = content_type
        status, response_headers, raw = self._send(method, path, body, headers)
        for name, value in response_headers:
            if name.lower() == "set-cookie":
                cookie = value.split(";", 1)[0]
                if "=" in cookie:
                    key, _, val = cookie.partition("=")
                    self.cookies[key.strip()] = val.strip()
        return status, dict((k.lower(), v) for k, v in response_headers), raw.decode(errors="replace")

    def login(self, username, password, path):
        """Log in through the login form `path` shows to a new session, and stay logged in."""
        _, _, page = self.request("GET", path)
        token = csrf_token(page)
        if token is None or _LOGIN_FORM not in page:
            raise OPNsenseError(f"{self.host} shows no login form at {path}: is it OPNsense's web UI?")
        form = {token[0]: token[1], "usernamefld": username, "passwordfld": password, "login": "1"}
        status, _, page = self.request("POST", path, urlencode(form).encode(), "application/x-www-form-urlencoded")
        if status != 302:
            raise OPNsenseAuthError(
                f"the router at {self.host} refused the web UI login of {username} (wrong password, two-factor "
                "authentication, or a locked account)"
            )
        self.login_path = path
        self.token = ""

    def page(self, path):
        """A page of the logged-in session, and its CSRF token."""
        status, _, page = self.request("GET", path)
        if _LOGIN_FORM in page:
            raise OPNsenseAuthError(f"the router's session ended: {path} shows the login form")
        if status != 200:
            raise OPNsenseError(f"GET {path}: the router answered {status}")
        token = csrf_token(page)
        if token is None:
            raise OPNsenseError(f"{path} carries no CSRF token: the page changed, or its user lacks the privilege")
        return page, token

    def post_form(self, path, fields, files):
        """POST `fields` and `files` ({name: (filename, bytes)}) as multipart/form-data; the answer's text."""
        boundary = "----homeserver" + secrets.token_hex(16)
        parts = []
        for name, value in fields.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
                + str(value).encode()
                + b"\r\n"
            )
        for name, (filename, data) in files.items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n".encode()
                + data
                + b"\r\n"
            )
        body = b"".join(parts) + f"--{boundary}--\r\n".encode()
        status, _, page = self.request("POST", path, body, f"multipart/form-data; boundary={boundary}")
        if status == 403:
            raise OPNsenseError(f"POST {path}: the router answered 403: its CSRF check failed")
        if status != 200:
            raise OPNsenseError(f"POST {path}: the router answered {status}")
        return page

    def api(self, method, path, body=None):
        """One API call (``/api/...``) in the logged-in session, and its JSON answer. A write carries the session's
        CSRF token, the one the legacy page the session logged in through shows: both are the session's
        ``$PHALCON/CSRF$`` (www/csrf.inc; Phalcon's Security::checkToken)."""
        if not self.login_path:
            raise OPNsenseError(f"{method} {path}: the web UI session is not logged in")
        extra, data = {}, None
        if method != "GET":
            if not self.token:
                self.token = self.page(self.login_path)[1][1]
            extra["X-CSRFToken"] = self.token
            data = json.dumps({} if body is None else body).encode()
        content_type = "application/json" if data is not None else None
        status, _, text = self.request(method, path, data, content_type, "application/json", extra)
        if status == 401:
            raise OPNsenseAuthError(f"{method} {path}: the router answered 401: the web UI session ended")
        if status == 403:
            raise OPNsenseAuthError(
                f"{method} {path}: the router answered 403: the session's user lacks the privilege for this page, or "
                "the router refused the session's CSRF token"
            )
        if status == 404:
            raise OPNsenseError(f"{method} {path}: the router has no such endpoint (404); is its plugin installed?")
        if status >= 400:
            said = _error_message(text.encode())
            raise OPNsenseError(f"{method} {path}: the router answered {status}: {said or repr(text[:300])}")
        try:
            return json.loads(text)
        except ValueError as exc:
            raise OPNsenseError(f"{method} {path}: the router's answer is not JSON: {text[:300]!r}") from exc

    def get(self, path):
        return self.api("GET", path)

    def post(self, path, body=None):
        return self.api("POST", path, body)


def open_client(module, kind=OPNsenseClient):
    """An API client (a kind of OPNsenseClient) from the module's connection options. Raises OPNsenseError."""
    params = module.params
    return kind(
        params["api_host"],
        params["api_key"],
        params["api_secret"],
        port=params["api_port"],
        validate_certs=params["validate_certs"],
        cert_sha256=params["api_cert_sha256"],
        timeout=params["api_timeout"],
    )


def open_web(module):
    """A web UI session logged in as the module's gui_user with its gui_password, which may call the API too. Raises
    OPNsenseError; the password goes only to the server the certificate pin names."""
    params = module.params
    if not params.get("gui_password"):
        raise OPNsenseAuthError("no web UI password given (gui_password)")
    web = OPNsenseWeb(
        params["api_host"],
        port=params["api_port"],
        validate_certs=params["validate_certs"],
        cert_sha256=params["api_cert_sha256"],
        timeout=params["api_timeout"],
    )
    web.login(params.get("gui_user") or "root", params["gui_password"], "/diag_backup.php")
    return web


def saved(answer, what):
    """A write's answer, or an error naming the router's validations."""
    if answer.get("result") != "saved":
        problems = answer.get("validations") or {}
        said = "; ".join(f"{field}: {message}" for field, message in sorted(problems.items())) or str(answer)
        raise OPNsenseError(f"the router refused {what}: {said}")
    return answer


def selected(options):
    """The keys an option field marks selected ({key: {value, selected}})."""
    options = options if isinstance(options, dict) else {}
    return [k for k, option in options.items() if isinstance(option, dict) and str(option.get("selected")) == "1"]


def newest_revision(api):
    """(id, file) of the router's newest configuration revision, the one it runs, read through the API key
    ("Diagnostics: Configuration History")."""
    history = api.get("/api/core/backup/backups/this").get("items") or []
    newest = max(history, key=lambda h: float(h.get("time") or 0), default=None)
    if newest is None:
        raise OPNsenseError("the router lists no configuration revision (api/core/backup/backups/this)")
    return newest["id"], api.download(f"/api/core/backup/download/this/{newest['id']}")


# A backup is named after its revision's history id: config-<microtime>.xml, with _<nanoseconds> when two saves shared a
# microsecond (OPNsense/Core/Config.php's backup()). filter_plugins/opnsense.py, which cannot import this, keeps a copy.
BACKUP_ID = re.compile(r"^config-(\d+)(?:\.(\d+))?(?:_(\d+))?\.xml$")


def order(backup_id):
    """A backup's place in time, from its id, or None for a name that is not one."""
    match = BACKUP_ID.match(backup_id)
    if not match:
        return None
    seconds, fraction, nanoseconds = match.groups()
    return (float(f"{seconds}.{fraction or 0}"), int(nanoseconds or -1))


def stored(backup_dir):
    """The ids of the backups in `backup_dir`, oldest first."""
    if not os.path.isdir(backup_dir):
        return []
    return sorted((name for name in os.listdir(backup_dir) if order(name) is not None), key=order)


# What the firmware scripts write to the log firmware/upgradestatus reads (scripts/firmware/config.sh): a job's
# first line names its request, its last says it is done. A job started while another holds the lock writes nothing
# (launcher.sh runs it under flock -n).
_FIRMWARE_REQUEST = "***GOT REQUEST TO {}***"
_FIRMWARE_DONE = "***DONE***"
_FIRMWARE_STATUS = "/api/core/firmware/upgradestatus"


def _firmware_log(answer):
    return str(answer.get("log") or "") if isinstance(answer, dict) else ""


def firmware_state(answer, request):
    """How the job of ``request`` (REMOVE, SYNC) stands, from firmware/upgradestatus's answer: "done", "running" or
    "waiting": the log is empty (the router then says "error": FirmwareController::upgradestatusAction) or another
    job's, so this one has not started. A job is done whether or not its commands worked: the caller reads what the
    router has installed afterwards."""
    log = _firmware_log(answer)
    marker = _FIRMWARE_REQUEST.format(request)
    if marker not in log:
        return "waiting"
    return "done" if _FIRMWARE_DONE in log.split(marker, 1)[1] else "running"


def firmware_job(api, path, request, timeout=900, poll=5, settle=30, sleep=time.sleep, clock=time.monotonic):
    """POST a firmware action (``/api/core/firmware/remove/<plugin>``, ``/api/core/firmware/syncPlugins``) and wait
    for its job; its log once done. The action starts the job in the background (configd's daemon -f), so the first
    polls may still read the log the job before it left, which after a failed removal is a REMOVE job's, done too: a
    done log counts once it differs from the one read before the POST, once a poll saw the log change, or after
    ``settle`` seconds, when it can only be this job's, ending as the last one did. Raises OPNsenseError when the
    router refuses the action or the job does not finish in ``timeout`` seconds."""
    before = _firmware_log(api.get(_FIRMWARE_STATUS))
    answer = api.post(path)
    if not isinstance(answer, dict) or answer.get("status") in ("failure", "error"):
        raise OPNsenseError(f"POST {path}: the router refused the firmware action: {answer}")
    started = clock()
    deadline, moved = started + timeout, False
    while True:
        status = api.get(_FIRMWARE_STATUS)
        log = _firmware_log(status)
        moved = moved or log != before
        state = firmware_state(status, request)
        if state == "done" and (moved or clock() - started >= settle):
            return log
        if clock() >= deadline:
            raise OPNsenseError(
                f"the router's firmware job ({request.lower()}) "
                + ("never started: another firmware job held the lock" if state == "waiting" else "did not finish")
                + f" in {timeout} seconds (System > Firmware shows its log)"
            )
        sleep(poll)


def service_status(api, path, want, timeout=30, poll=2, sleep=time.sleep, clock=time.monotonic):
    """A service's status (GET api/<module>/service/status: running, stopped, disabled or unknown) once it is want,
    or as it is when timeout seconds have passed. A reconfigure answers before the service it starts is up, and answers
    ok when it never comes up: Unbound's start runs in the background, and pluginctl exits 0 either way."""
    deadline = clock() + timeout
    while True:
        status = str(api.get(path).get("status") or "unknown")
        if status == want or clock() >= deadline:
            return status
        sleep(poll)

"""
Meeting Booker - Flask Application
Pure deterministic Python: Google Calendar API + Gmail API (OAuth 2.0)
No LLM used anywhere in this codebase.

OAuth strategy: a temporary single-use HTTP server on a random free port
catches the Google callback. Flask never handles the redirect at all,
so Chrome's localhost-403 block is irrelevant — the callback lands on a
plain Python socket server that immediately grabs the code and shuts down.
The user triggers auth via a /connect route; a background thread spins up
the one-shot server, opens the browser, waits for the code, exchanges it,
saves the token, then the thread exits.
"""

import os
import re
import json
import base64
import socket
import threading
import webbrowser
import requests as req_lib
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import urlencode, urlparse, parse_qs
from http.server import HTTPServer, BaseHTTPRequestHandler

from flask import Flask, render_template, request, redirect, url_for, flash, session
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

# ── App setup ─────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "meeting-booker-dev-secret-2024")
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"]   = False
app.config["SESSION_COOKIE_HTTPONLY"] = True

# ── Constants ─────────────────────────────────────────────────────────────────
SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/gmail.send",
]
CLIENT_SECRETS_FILE = os.path.join(os.path.dirname(__file__), "credentials.json")
TOKEN_FILE          = os.path.join(os.path.dirname(__file__), "token.json")
GOOGLE_AUTH_URL     = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL    = "https://oauth2.googleapis.com/token"

DURATION_OPTIONS = [15, 30, 45, 60, 90, 120]

# Shared state between the callback server thread and Flask
_oauth_state = {}   # keys: "status", "error", "code", "port"
_oauth_lock  = threading.Lock()


# ── Port helper ───────────────────────────────────────────────────────────────

def find_free_port():
    """Return a free TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── One-shot OAuth callback HTTP server ───────────────────────────────────────

class _OAuthHandler(BaseHTTPRequestHandler):
    """Handles exactly one GET request, extracts the code, shuts the server down."""

    def log_message(self, *args):
        pass   # silence access log

    def do_GET(self):
        qs   = parse_qs(urlparse(self.path).query)
        code = qs.get("code",  [None])[0]
        err  = qs.get("error", [None])[0]

        if err:
            html = _page("Connection failed",
                         f"<p>Google returned an error: <strong>{err}</strong></p>"
                         "<p>Close this tab and try again in Meeting Booker.</p>",
                         ok=False)
            with _oauth_lock:
                _oauth_state["status"] = "error"
                _oauth_state["error"]  = err
        elif code:
            html = _page("Connected!",
                         "<p>Your Google account is connected.</p>"
                         "<p><strong>You can close this tab</strong> and return "
                         "to Meeting Booker.</p>",
                         ok=True)
            with _oauth_lock:
                _oauth_state["status"] = "got_code"
                _oauth_state["code"]   = code
        else:
            html = _page("Unexpected response",
                         "<p>No code or error in the callback. Close this tab.</p>",
                         ok=False)
            with _oauth_lock:
                _oauth_state["status"] = "error"
                _oauth_state["error"]  = "no code"

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode())

        # Shut the server down from a new thread so do_GET can finish first
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def _page(title, body, ok=True):
    colour = "#1a7f4b" if ok else "#c0392b"
    icon   = "✅" if ok else "❌"
    return f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<title>{title}</title>
<style>
  body{{font-family:Arial,sans-serif;display:flex;align-items:center;
       justify-content:center;min-height:100vh;margin:0;background:#f5f3ee}}
  .box{{background:#fff;border-radius:16px;padding:40px 48px;
        box-shadow:0 4px 24px rgba(0,0,0,.1);text-align:center;max-width:420px}}
  h1{{color:{colour};font-size:24px;margin-bottom:12px}}
  p{{color:#5a5650;line-height:1.6;margin:6px 0}}
</style></head><body>
<div class="box"><div style="font-size:48px">{icon}</div>
<h1>{title}</h1>{body}</div></body></html>"""


def _run_oauth_flow(client_id, client_secret, redirect_uri, port):
    """
    Background thread:
    1. Starts the one-shot HTTP server on `port`
    2. Opens the browser to Google's auth page
    3. Waits for the callback (server.serve_forever blocks until shutdown)
    4. Exchanges the code for tokens
    5. Saves token.json
    6. Updates _oauth_state["status"] to "done" or "error"
    """
    # Build auth URL — NO code_challenge, NO PKCE
    params = {
        "client_id":     client_id,
        "redirect_uri":  redirect_uri,
        "response_type": "code",
        "scope":         " ".join(SCOPES),
        "access_type":   "offline",
        "prompt":        "consent",
    }
    auth_url = GOOGLE_AUTH_URL + "?" + urlencode(params)

    # Start the one-shot server BEFORE opening the browser
    server = HTTPServer(("127.0.0.1", port), _OAuthHandler)
    webbrowser.open(auth_url)          # open browser
    server.serve_forever()             # blocks until _OAuthHandler shuts it down

    # At this point the handler has populated _oauth_state
    with _oauth_lock:
        if _oauth_state.get("status") != "got_code":
            return
        code = _oauth_state["code"]

    # Exchange code for tokens — raw requests, NO oauthlib, NO PKCE
    try:
        resp = req_lib.post(GOOGLE_TOKEN_URL, data={
            "code":          code,
            "client_id":     client_id,
            "client_secret": client_secret,
            "redirect_uri":  redirect_uri,
            "grant_type":    "authorization_code",
        }, timeout=15)
        resp.raise_for_status()
        tokens = resp.json()

        if "error" in tokens:
            raise ValueError(tokens.get("error_description", tokens["error"]))

        creds = Credentials(
            token=tokens["access_token"],
            refresh_token=tokens.get("refresh_token"),
            token_uri=GOOGLE_TOKEN_URL,
            client_id=client_id,
            client_secret=client_secret,
            scopes=SCOPES,
        )
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())

        with _oauth_lock:
            _oauth_state["status"] = "done"

    except Exception as e:
        with _oauth_lock:
            _oauth_state["status"] = "error"
            _oauth_state["error"]  = str(e)


# ── Client secrets helper ─────────────────────────────────────────────────────

def load_client_secrets():
    with open(CLIENT_SECRETS_FILE) as f:
        data = json.load(f)
    info = data.get("web") or data.get("installed")
    return info["client_id"], info["client_secret"]


# ── Credential helpers ────────────────────────────────────────────────────────

def load_credentials():
    if not os.path.exists(TOKEN_FILE):
        return None
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_FILE, "w") as f:
                f.write(creds.to_json())
        return creds if creds.valid else None
    except Exception:
        return None


# ── Validation helpers ────────────────────────────────────────────────────────

def validate_email(email):
    return bool(re.match(
        r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$",
        email.strip()))


def parse_attendees(raw):
    emails = [e.strip() for e in re.split(r"[,\n]+", raw) if e.strip()]
    valid, invalid = [], []
    for e in emails:
        (valid if validate_email(e) else invalid).append(e)
    return valid, invalid


# ── Calendar / email builders ─────────────────────────────────────────────────

def build_event_body(form, organiser_email):
    start_dt = datetime.fromisoformat(form["start_datetime"])
    end_dt   = start_dt + timedelta(minutes=int(form["duration"]))
    tz       = form["timezone"]
    event = {
        "summary":     form["title"],
        "location":    form.get("location", ""),
        "description": form.get("description", ""),
        "start":       {"dateTime": start_dt.isoformat(), "timeZone": tz},
        "end":         {"dateTime": end_dt.isoformat(),   "timeZone": tz},
        "attendees": [
            {"email": organiser_email, "organizer": True,
             "responseStatus": "accepted"},
        ] + [{"email": e} for e in form["attendees"]],
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "email", "minutes": 24 * 60},
                {"method": "popup", "minutes": 15},
            ],
        },
        "guestsCanInviteOthers": False,
        "guestsCanModify":       False,
    }
    if not form.get("location"):
        event["conferenceData"] = {
            "createRequest": {
                "requestId":             f"meet-{int(datetime.now().timestamp())}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    return event


def build_confirmation_email(to_email, organiser_email, title, start_dt,
                              duration, location, description, attendees,
                              meet_link, tz):
    end_dt    = start_dt + timedelta(minutes=duration)
    start_str = start_dt.strftime("%A, %d %B %Y at %I:%M %p")
    end_str   = end_dt.strftime("%I:%M %p")
    attendees_html = "".join(f"<li>{e}</li>" for e in attendees)
    location_html  = (
        f'<p><strong>Video Call:</strong> <a href="{meet_link}">{meet_link}</a></p>'
        if meet_link else
        (f"<p><strong>Location:</strong> {location}</p>" if location else "")
    )
    desc_html = (
        f"<p><strong>Agenda:</strong></p>"
        f"<p style='white-space:pre-wrap'>{description}</p>"
        if description else ""
    )
    html_body = f"""
<html><body style="font-family:Arial,sans-serif;max-width:600px;margin:auto;color:#1a1a2e;">
  <div style="background:#0d1117;padding:28px 32px;border-radius:12px 12px 0 0;
              border-bottom:3px solid #1a4fd8;">
    <h1 style="color:#e8e4dc;margin:0;font-size:22px;">Meeting Confirmed</h1>
    <p style="color:#8b8880;margin:6px 0 0;font-size:14px;">{title}</p>
  </div>
  <div style="background:#f5f3ee;padding:28px 32px;border-radius:0 0 12px 12px;
              border:1px solid #c8c2b8;border-top:none;">
    <p><strong>When:</strong> {start_str} – {end_str} ({tz})</p>
    <p><strong>Duration:</strong> {duration} minutes</p>
    {location_html}{desc_html}
    <p><strong>Attendees:</strong></p><ul>{attendees_html}</ul>
    <hr style="border:none;border-top:1px solid #c8c2b8;margin:20px 0;"/>
    <p style="color:#8b8880;font-size:12px;">
      Invite created by <strong>{organiser_email}</strong> via Meeting Booker.
    </p>
  </div>
</body></html>"""
    msg            = MIMEMultipart("alternative")
    msg["Subject"] = f"Meeting Confirmed: {title}"
    msg["From"]    = organiser_email
    msg["To"]      = to_email
    msg.attach(MIMEText(html_body, "html"))
    return msg


def send_email_via_gmail(service, raw_msg):
    encoded = base64.urlsafe_b64encode(raw_msg.as_bytes()).decode()
    service.users().messages().send(
        userId="me", body={"raw": encoded}).execute()


# ── Context processor ─────────────────────────────────────────────────────────
@app.context_processor
def inject_now():
    return {"now_iso": datetime.now().strftime("%Y-%m-%dT%H:%M")}


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    creds         = load_credentials()
    authenticated = creds is not None and creds.valid
    # Pass current oauth status so the page can show a spinner / result
    with _oauth_lock:
        oauth_status = _oauth_state.get("status", "idle")
        oauth_error  = _oauth_state.get("error", "")
    return render_template("index.html",
                           authenticated=authenticated,
                           duration_options=DURATION_OPTIONS,
                           oauth_status=oauth_status,
                           oauth_error=oauth_error)


@app.route("/connect")
def connect():
    """
    Spin up a one-shot callback server on a random port, register that port's
    URL in Google Cloud (it must already be listed — see README), then launch
    the browser. The background thread handles everything; Flask just redirects
    back to / where a status poll shows progress.
    """
    if not os.path.exists(CLIENT_SECRETS_FILE):
        flash("credentials.json not found — see README.", "error")
        return redirect(url_for("index"))

    try:
        client_id, client_secret = load_client_secrets()
    except Exception as e:
        flash(f"Could not read credentials.json: {e}", "error")
        return redirect(url_for("index"))

    port         = find_free_port()
    redirect_uri = f"http://127.0.0.1:{port}"

    with _oauth_lock:
        _oauth_state.clear()
        _oauth_state["status"] = "waiting"
        _oauth_state["port"]   = port

    t = threading.Thread(
        target=_run_oauth_flow,
        args=(client_id, client_secret, redirect_uri, port),
        daemon=True,
    )
    t.start()

    return render_template("connecting.html", port=port)


@app.route("/auth-status")
def auth_status():
    """Polled by the connecting page every 2 s to check OAuth progress."""
    with _oauth_lock:
        status = _oauth_state.get("status", "idle")
        error  = _oauth_state.get("error", "")
    from flask import jsonify
    return {"status": status, "error": error}


@app.route("/logout")
def logout():
    session.clear()
    with _oauth_lock:
        _oauth_state.clear()
    if os.path.exists(TOKEN_FILE):
        os.remove(TOKEN_FILE)
    flash("Disconnected from Google.", "info")
    return redirect(url_for("index"))


@app.route("/book", methods=["POST"])
def book():
    creds = load_credentials()
    if not creds or not creds.valid:
        flash("Please connect your Google account first.", "error")
        return redirect(url_for("index"))

    errors = []
    title = request.form.get("title", "").strip()
    if not title:
        errors.append("Meeting title is required.")

    start_raw = request.form.get("start_datetime", "").strip()
    start_dt  = None
    if not start_raw:
        errors.append("Start date/time is required.")
    else:
        try:
            start_dt = datetime.fromisoformat(start_raw)
            if start_dt <= datetime.now():
                errors.append("Start time must be in the future.")
        except ValueError:
            errors.append("Invalid date/time format.")

    duration_raw = request.form.get("duration", "").strip()
    if duration_raw not in [str(d) for d in DURATION_OPTIONS]:
        errors.append("Please select a valid meeting duration.")

    timezone    = request.form.get("timezone", "UTC").strip()
    location    = request.form.get("location", "").strip()
    description = request.form.get("description", "").strip()

    attendees_raw                   = request.form.get("attendees", "").strip()
    valid_attendees, invalid_emails = (
        parse_attendees(attendees_raw) if attendees_raw else ([], []))
    if invalid_emails:
        errors.append(f"Invalid email addresses: {', '.join(invalid_emails)}")
    if not valid_attendees:
        errors.append("At least one valid attendee email is required.")

    if errors:
        for msg in errors:
            flash(msg, "error")
        return redirect(url_for("index"))

    calendar_svc    = build("calendar", "v3", credentials=creds)
    gmail_svc       = build("gmail",    "v1", credentials=creds)
    organiser_email = gmail_svc.users().getProfile(userId="me").execute()["emailAddress"]

    seen, all_recipients = set(), []
    for addr in [organiser_email] + valid_attendees:
        if addr not in seen:
            seen.add(addr)
            all_recipients.append(addr)

    form_data = {
        "title": title, "start_datetime": start_raw, "duration": duration_raw,
        "timezone": timezone, "location": location, "description": description,
        "attendees": valid_attendees,
    }
    event_body         = build_event_body(form_data, organiser_email)
    conference_version = 1 if "conferenceData" in event_body else 0

    event = (calendar_svc.events()
             .insert(calendarId="primary", body=event_body,
                     sendUpdates="all",
                     conferenceDataVersion=conference_version)
             .execute())

    event_link = event.get("htmlLink", "#")
    meet_link  = None
    for ep in event.get("conferenceData", {}).get("entryPoints", []):
        if ep.get("entryPointType") == "video":
            meet_link = ep.get("uri")
            break

    for recipient in all_recipients:
        send_email_via_gmail(gmail_svc, build_confirmation_email(
            to_email=recipient, organiser_email=organiser_email,
            title=title, start_dt=start_dt, duration=int(duration_raw),
            location=location, description=description,
            attendees=all_recipients, meet_link=meet_link, tz=timezone,
        ))

    flash(
        f"Meeting '{title}' booked! Emails sent to {len(all_recipients)} "
        f'recipient(s). <a href="{event_link}" target="_blank">'
        "View in Google Calendar</a>",
        "success",
    )
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)

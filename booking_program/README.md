# Meeting Booker

A pure-Python, deterministic Flask web application that:
1. Presents a polished web form to collect meeting details
2. Validates every field server-side (no LLM, no AI)
3. Creates a Google Calendar event with native .ics invites
4. Sends rich HTML confirmation emails to the organiser AND all attendees via Gmail

---

## Prerequisites

| Requirement | Version |
|---|---|
| Python | 3.11+ |
| pip | any recent |
| Google account | with Calendar & Gmail |

---

## 1 — Google Cloud setup (one-time, ~10 minutes)

### 1a. Create a project
1. Go to https://console.cloud.google.com/
2. Click **Select a project → New Project**, give it a name, click **Create**.

### 1b. Enable the APIs
1. In the left menu → **APIs & Services → Library**
2. Search for and **Enable** each:
   - `Google Calendar API`
   - `Gmail API`

### 1c. Configure the OAuth consent screen
1. **APIs & Services → OAuth consent screen**
2. Choose **External**, click **Create**
3. Fill in App name (e.g. "Meeting Booker"), your email, developer email → **Save and Continue**
4. Skip Scopes → **Save and Continue**
5. Under **Test users**, click **+ Add users** and add your Gmail address → **Save and Continue**

### 1d. Create OAuth 2.0 credentials
1. **APIs & Services → Credentials → + Create Credentials → OAuth client ID**
2. Application type: **Web application**
3. Name: `Meeting Booker`
4. Under **Authorised redirect URIs**, click **+ Add URI**:
   ```
   http://localhost:5000/oauth2callback
   ```
5. Click **Create**
6. Click **Download JSON** (the button with a download icon)
7. Rename the downloaded file to **`credentials.json`**
8. Place it in the `meeting_booker/` folder (next to `app.py`)

---

## 2 — Install Python dependencies

```bash
cd meeting_booker
pip install -r requirements.txt
```

---

## 3 — Run the app

```bash
python app.py
```

Open your browser at http://localhost:5000

---

## 4 — Using the app

1. Click **Connect Google →** (top-right)
2. Sign in with your Google account and grant the requested permissions
3. Fill in the meeting form:
   - **Title** — required
   - **Start Date & Time** — must be in the future
   - **Duration** — select from dropdown
   - **Timezone** — select your timezone
   - **Location** — optional; leave blank to auto-generate a Google Meet link
   - **Description / Agenda** — optional free text
   - **Attendee Emails** — comma or newline separated; at least one required
4. Click **Book Meeting →**

The app will:
- Create the event in your Google Calendar (attendees get native .ics invites automatically via `sendUpdates=all`)
- Send a rich HTML confirmation email to the organiser and every attendee via Gmail

---

## File structure

```
meeting_booker/
├── app.py              # Flask app — all logic here
├── requirements.txt    # Python dependencies
├── credentials.json    # ← YOU add this (downloaded from Google Cloud)
├── token.json          # ← auto-created on first OAuth login (do NOT commit)
├── README.md
└── templates/
    └── index.html      # Single-page form UI
```

---

## Security notes

- `token.json` stores your OAuth refresh token — **add it to `.gitignore`** before committing.
- `credentials.json` contains your client secret — **never commit it either**.
- `OAUTHLIB_INSECURE_TRANSPORT=1` is set in `app.py` for local HTTP development only.
  Remove it (and use HTTPS) before deploying to production.
- Change `app.secret_key` via the `FLASK_SECRET_KEY` environment variable in production.

---

## Environment variables (production)

| Variable | Purpose |
|---|---|
| `FLASK_SECRET_KEY` | Flask session signing key (use a long random string) |

---

## No LLM / AI used

Every action in this codebase is deterministic:
- Form parsing: `str.strip()`, `re.split()`, `re.match()`
- Date validation: `datetime.fromisoformat()`
- Email validation: regex pattern
- Calendar creation: Google Calendar REST API
- Email sending: Gmail REST API + Python `email.mime`

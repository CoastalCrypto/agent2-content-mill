"""
Agent 2 — Content Mill SaaS
Two scheduled jobs:
  - Daily 9AM:   python content_mill_agent.py onboarding
  - Monday 6AM:  python content_mill_agent.py weekly

Revenue model: $150/month per client via Gumroad subscription.
10 clients = $1,500/mo. 20 clients = $3,000/mo.
"""
import os, sqlite3, json, time, logging, smtplib
from datetime import date, datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from pathlib import Path
import requests
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent
DB_PATH  = BASE_DIR / "agent2.db"
OUT_DIR  = BASE_DIR / "output"
TMPL_DIR = BASE_DIR / "templates"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(BASE_DIR / "agent2.log"),
        logging.StreamHandler(),
    ]
)
log = logging.getLogger(__name__)

# Update this with your actual Google Form URL after creating the form
GOOGLE_FORM_URL = "https://docs.google.com/forms/d/YOUR_FORM_ID/viewform"

POSTING_SCHEDULES = {
    "TikTok":          ["Mon 7PM", "Wed 7PM", "Fri 7PM", "Sat 11AM", "Sun 9AM"],
    "Instagram Reels": ["Tue 6PM", "Thu 6PM", "Fri 9PM", "Sat 10AM", "Sun 8PM"],
    "YouTube Shorts":  ["Mon 3PM", "Wed 3PM", "Fri 3PM", "Sat 12PM", "Sun 2PM"],
    "All":             ["Mon 7PM", "Wed 6PM", "Fri 7PM", "Sat 11AM", "Sun 9AM"],
}

# ── Config ────────────────────────────────────────────────────────────────────

def load_config():
    return {
        "gumroad_token":      os.environ["GUMROAD_ACCESS_TOKEN"],
        "gumroad_product_id": os.environ["GUMROAD_PRODUCT_ID"],
        "google_sa_json":     os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"],
        "form_sheet_id":      os.environ["GOOGLE_FORM_SPREADSHEET_ID"],
        "gmail_address":      os.environ["GMAIL_ADDRESS"],
        "gmail_password":     os.environ["GMAIL_APP_PASSWORD"],
        "ollama_url":         os.getenv("OLLAMA_URL", "http://localhost:11434"),
        "coastalclaw_url":    os.getenv("COASTALCLAW_URL", "http://localhost:4747"),
        "telegram_token":     os.getenv("TELEGRAM_BOT_TOKEN", ""),
        "telegram_chat":      os.getenv("TELEGRAM_CHAT_ID", ""),
    }

# ── Database ──────────────────────────────────────────────────────────────────

def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS clients (
            gumroad_subscriber_id  TEXT PRIMARY KEY,
            email                  TEXT NOT NULL,
            name                   TEXT,
            niche                  TEXT,
            tone                   TEXT,
            platform               TEXT,
            target_audience        TEXT,
            drive_folder_id        TEXT,
            status                 TEXT DEFAULT 'pending_onboarding',
            subscribed_at          DATE,
            form_reminder_sent_at  DATE
        );
        CREATE TABLE IF NOT EXISTS used_topics (
            client_id  TEXT NOT NULL,
            topic      TEXT NOT NULL,
            used_on    DATE NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id   TEXT NOT NULL,
            week_of     DATE NOT NULL,
            drive_url   TEXT,
            sent_at     DATETIME,
            status      TEXT DEFAULT 'pending'
        );
        CREATE TABLE IF NOT EXISTS runs (
            run_id             INTEGER PRIMARY KEY AUTOINCREMENT,
            job                TEXT NOT NULL,
            started_at         DATETIME NOT NULL,
            finished_at        DATETIME,
            clients_processed  INTEGER DEFAULT 0,
            deliveries_sent    INTEGER DEFAULT 0,
            status             TEXT DEFAULT 'running',
            error_msg          TEXT
        );
    """)
    conn.commit()

# ── Run logging ───────────────────────────────────────────────────────────────

def _start_run(conn, job):
    cur = conn.execute(
        "INSERT INTO runs (job, started_at, status) VALUES (?,?,?)",
        (job, datetime.now().isoformat(), "running")
    )
    conn.commit()
    return cur.lastrowid

def _finish_run(conn, run_id, clients_processed=0, deliveries_sent=0,
                status="ok", error_msg=None):
    conn.execute(
        """UPDATE runs SET finished_at=?, clients_processed=?, deliveries_sent=?,
           status=?, error_msg=? WHERE run_id=?""",
        (datetime.now().isoformat(), clients_processed, deliveries_sent,
         status, error_msg, run_id)
    )
    conn.commit()

def _post_coastalclaw(cfg, job, status, clients_processed, deliveries_sent, duration_ms):
    try:
        requests.post(f"{cfg['coastalclaw_url']}/api/agent-log", json={
            "agent": "agent2", "job": job, "status": status,
            "clients_processed": clients_processed,
            "deliveries_sent": deliveries_sent,
            "duration_ms": duration_ms,
        }, timeout=5)
    except Exception:
        pass

def _alert_telegram(cfg, message):
    token = cfg.get("telegram_token")
    chat  = cfg.get("telegram_chat")
    if not token or not chat:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": message},
            timeout=5,
        )
    except Exception:
        pass

# ── Gumroad ───────────────────────────────────────────────────────────────────

def sync_gumroad_subscribers(conn, token, product_id):
    resp = requests.get(
        f"https://api.gumroad.com/v2/products/{product_id}/subscribers",
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
    )
    resp.raise_for_status()
    subscribers = resp.json().get("subscribers", [])
    new_ids = []
    today = str(date.today())
    for sub in subscribers:
        sid, email, cancelled = sub["id"], sub["email"], sub.get("cancelled_at")
        existing = conn.execute(
            "SELECT status FROM clients WHERE gumroad_subscriber_id=?", (sid,)
        ).fetchone()
        if cancelled:
            if existing:
                conn.execute(
                    "UPDATE clients SET status='churned' WHERE gumroad_subscriber_id=?", (sid,)
                )
            continue
        if not existing:
            conn.execute(
                "INSERT INTO clients (gumroad_subscriber_id, email, status, subscribed_at) VALUES (?,?,?,?)",
                (sid, email, "pending_onboarding", today)
            )
            new_ids.append(sid)
        elif existing[0] == "churned":
            conn.execute(
                "UPDATE clients SET status='ready' WHERE gumroad_subscriber_id=?", (sid,)
            )
    conn.commit()
    log.info(f"Gumroad sync: {len(new_ids)} new subscribers")
    return new_ids

# ── Google helpers ────────────────────────────────────────────────────────────

def get_drive_service(sa_json_path):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    creds = service_account.Credentials.from_service_account_file(
        sa_json_path, scopes=["https://www.googleapis.com/auth/drive"],
    )
    return build("drive", "v3", credentials=creds)

def get_sheets_service(sa_json_path):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    creds = service_account.Credentials.from_service_account_file(
        sa_json_path, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
    )
    return build("sheets", "v4", credentials=creds)

def create_drive_folder(drive_service, folder_name, share_with_email):
    folder = drive_service.files().create(
        body={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
        fields="id"
    ).execute()
    folder_id = folder["id"]
    drive_service.permissions().create(
        fileId=folder_id,
        body={"type": "user", "role": "reader", "emailAddress": share_with_email},
        sendNotificationEmail=False,
    ).execute()
    return folder_id

def read_form_responses(sheets_service, spreadsheet_id):
    result = sheets_service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range="Form Responses 1!A:F",
    ).execute()
    rows = result.get("values", [])
    if len(rows) < 2:
        return []
    headers = [h.lower().replace(" ", "_") for h in rows[0]]
    return [dict(zip(headers, row)) for row in rows[1:]]

# ── Email helpers ─────────────────────────────────────────────────────────────

def send_email(gmail_address, gmail_password, to_address, subject, body):
    msg = MIMEMultipart()
    msg["From"], msg["To"], msg["Subject"] = gmail_address, to_address, subject
    msg.attach(MIMEText(body, "plain"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(gmail_address, gmail_password)
        server.send_message(msg)

def send_welcome_email(cfg, client_email, client_name, drive_url):
    template = (TMPL_DIR / "welcome_email.txt").read_text()
    body = template.format(name=client_name or "there",
                           form_url=GOOGLE_FORM_URL, drive_url=drive_url)
    send_email(cfg["gmail_address"], cfg["gmail_password"], client_email,
               "Welcome to Content Mill — let's get your content set up", body)
    log.info(f"Welcome email sent to {client_email}")

# ── Content generation ────────────────────────────────────────────────────────

def generate_scripts(client, used_topics, ollama_url, retry=2):
    prompt = (TMPL_DIR / "script_prompt.txt").read_text().format(
        name=client.get("name") or "",
        niche=client.get("niche") or "",
        tone=client.get("tone") or "engaging",
        platform=client.get("platform") or "TikTok",
        target_audience=client.get("target_audience") or "general audience",
        used_topics_last_30_days=", ".join(used_topics) if used_topics else "none",
    )
    for attempt in range(retry + 1):
        try:
            resp = requests.post(
                f"{ollama_url}/api/chat",
                json={"model": "llama3.1:8b",
                      "messages": [{"role": "user", "content": prompt}],
                      "stream": False},
                timeout=120,
            )
            content = resp.json()["message"]["content"].strip().strip("```json").strip("```").strip()
            scripts = json.loads(content)
            if isinstance(scripts, list) and len(scripts) >= 5:
                return scripts[:5]
            raise ValueError(f"Expected 5 scripts, got {len(scripts) if isinstance(scripts, list) else 'non-list'}")
        except Exception as e:
            log.warning(f"Script generation attempt {attempt+1} failed: {e}")
            if attempt < retry:
                time.sleep(10)
    raise RuntimeError("Ollama script generation failed after all attempts")

def format_scripts_txt(scripts):
    lines = []
    for i, s in enumerate(scripts, 1):
        lines += [
            f"-- Script {i}: {s['title']} --",
            f"HOOK: {s['hook']}", "",
            s["body"], "",
            f"CTA: {s['cta']}", "",
        ]
    return "\n".join(lines)

def make_calendar_pdf(scripts, platform, week_of, client_name, out_path):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    schedule = POSTING_SCHEDULES.get(platform, POSTING_SCHEDULES["All"])
    doc = SimpleDocTemplate(str(out_path), pagesize=letter)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph(f"Content Calendar — Week of {week_of}", styles["Title"]),
        Paragraph(f"Client: {client_name} | Platform: {platform}", styles["Normal"]),
        Spacer(1, 20),
    ]
    table_data = [["Day/Time", "Script Title", "Hook"]]
    for slot, script in zip(schedule, scripts):
        table_data.append([slot, script["title"], script["hook"][:60]])
    table = Table(table_data, colWidths=[100, 200, 220])
    table.setStyle(TableStyle([
        ("BACKGROUND",     (0, 0), (-1, 0), colors.HexColor("#1a1a2e")),
        ("TEXTCOLOR",      (0, 0), (-1, 0), colors.white),
        ("FONTNAME",       (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID",           (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f5f5")]),
        ("FONTSIZE",       (0, 0), (-1, -1), 10),
        ("PADDING",        (0, 0), (-1, -1), 6),
    ]))
    elements.append(table)
    doc.build(elements)

# ── Drive delivery ────────────────────────────────────────────────────────────

def upload_to_drive(drive_service, parent_folder_id, file_path, file_name, mime_type):
    from googleapiclient.http import MediaFileUpload
    metadata = {"name": file_name, "parents": [parent_folder_id]}
    media = MediaFileUpload(str(file_path), mimetype=mime_type)
    file = drive_service.files().create(
        body=metadata, media_body=media, fields="id,webViewLink"
    ).execute()
    return file["webViewLink"]

def deliver_to_client(cfg, conn, client, week_of):
    sid   = client["gumroad_subscriber_id"]
    email = client["email"]
    name  = client["name"] or email.split("@")[0]
    used  = [r[0] for r in conn.execute(
        "SELECT topic FROM used_topics WHERE client_id=? AND used_on >= date('now','-30 days')",
        (sid,)
    ).fetchall()]

    scripts = generate_scripts(client, used, cfg["ollama_url"])
    week_dir = OUT_DIR / sid / f"week_{week_of}"
    week_dir.mkdir(parents=True, exist_ok=True)

    scripts_path  = week_dir / "scripts.txt"
    calendar_path = week_dir / "calendar.pdf"
    scripts_path.write_text(format_scripts_txt(scripts))
    make_calendar_pdf(scripts, client.get("platform") or "All", week_of, name, calendar_path)

    drive = get_drive_service(cfg["google_sa_json"])
    sub_folder = drive.files().create(
        body={"name": f"Week of {week_of}",
              "mimeType": "application/vnd.google-apps.folder",
              "parents": [client["drive_folder_id"]]},
        fields="id"
    ).execute()
    sub_id = sub_folder["id"]
    upload_to_drive(drive, sub_id, scripts_path,  "scripts.txt",  "text/plain")
    upload_to_drive(drive, sub_id, calendar_path, "calendar.pdf", "application/pdf")
    folder_url = f"https://drive.google.com/drive/folders/{sub_id}"

    template = (TMPL_DIR / "weekly_email.txt").read_text()
    body = template.format(name=name, week_of=week_of,
                           drive_url=folder_url,
                           script1_preview=scripts[0]["hook"][:120])
    send_email(cfg["gmail_address"], cfg["gmail_password"], email,
               f"Your content for week of {week_of} is ready", body)

    conn.execute(
        "INSERT INTO deliveries (client_id, week_of, drive_url, sent_at, status) VALUES (?,?,?,?,?)",
        (sid, week_of, folder_url, datetime.now().isoformat(), "delivered")
    )
    for s in scripts:
        conn.execute(
            "INSERT INTO used_topics (client_id, topic, used_on) VALUES (?,?,?)",
            (sid, s["title"], str(date.today()))
        )
    conn.commit()
    log.info(f"Delivered to {email} — week of {week_of}")

# ── Jobs ──────────────────────────────────────────────────────────────────────

def run_onboarding(cfg, conn):
    start_ts = time.time()
    run_id = _start_run(conn, "onboarding")
    processed = 0
    try:
        new_ids = sync_gumroad_subscribers(conn, cfg["gumroad_token"], cfg["gumroad_product_id"])
        drive  = get_drive_service(cfg["google_sa_json"])
        sheets = get_sheets_service(cfg["google_sa_json"])

        for sid in new_ids:
            email, name = conn.execute(
                "SELECT email, name FROM clients WHERE gumroad_subscriber_id=?", (sid,)
            ).fetchone()
            display_name = name or email.split("@")[0]
            try:
                folder_id = create_drive_folder(drive, f"{display_name} — Content Mill", email)
                drive_url = f"https://drive.google.com/drive/folders/{folder_id}"
                conn.execute(
                    "UPDATE clients SET drive_folder_id=? WHERE gumroad_subscriber_id=?",
                    (folder_id, sid)
                )
                send_welcome_email(cfg, email, display_name, drive_url)
                processed += 1
            except Exception as e:
                log.warning(f"Onboarding failed for {email}: {e}")

        for resp in read_form_responses(sheets, cfg["form_sheet_id"]):
            email = resp.get("email_address", "")
            if not email:
                continue
            conn.execute(
                """UPDATE clients SET niche=?, tone=?, platform=?, target_audience=?,
                   status='ready' WHERE email=? AND status='pending_onboarding'""",
                (resp.get("niche"), resp.get("tone"),
                 resp.get("platform"), resp.get("target_audience"), email)
            )

        for sid, email, name, subscribed_at, reminder_sent in conn.execute(
            "SELECT gumroad_subscriber_id, email, name, subscribed_at, form_reminder_sent_at FROM clients WHERE status='pending_onboarding'"
        ).fetchall():
            if subscribed_at:
                days_waiting = (date.today() - date.fromisoformat(subscribed_at)).days
                if days_waiting >= 3 and not reminder_sent:
                    send_email(cfg["gmail_address"], cfg["gmail_password"], email,
                               "Reminder: fill out your content preferences",
                               f"Hi {name or 'there'},\n\nFill out your preferences to get started:\n{GOOGLE_FORM_URL}\n\n— Content Mill")
                    conn.execute(
                        "UPDATE clients SET form_reminder_sent_at=? WHERE gumroad_subscriber_id=?",
                        (str(date.today()), sid)
                    )

        conn.commit()
        _finish_run(conn, run_id, clients_processed=processed, status="ok")
    except Exception as e:
        _finish_run(conn, run_id, status="error", error_msg=str(e))
        raise
    _post_coastalclaw(cfg, "onboarding", "ok", processed, 0,
                      int((time.time()-start_ts)*1000))

def run_weekly(cfg, conn):
    start_ts = time.time()
    run_id = _start_run(conn, "weekly")
    week_of = str(date.today())
    delivered = 0
    ready_clients = []
    try:
        sync_gumroad_subscribers(conn, cfg["gumroad_token"], cfg["gumroad_product_id"])
        ready_clients = conn.execute("SELECT * FROM clients WHERE status='ready'").fetchall()
        cols = [d[0] for d in conn.execute("SELECT * FROM clients LIMIT 0").description]
        for row in ready_clients:
            client = dict(zip(cols, row))
            try:
                deliver_to_client(cfg, conn, client, week_of)
                delivered += 1
            except Exception as e:
                log.warning(f"Delivery failed for {client['email']}: {e}")
                conn.execute(
                    "INSERT INTO deliveries (client_id, week_of, status) VALUES (?,?,?)",
                    (client["gumroad_subscriber_id"], week_of, "failed")
                )
                conn.commit()
        _finish_run(conn, run_id, clients_processed=len(ready_clients),
                    deliveries_sent=delivered, status="ok")
    except Exception as e:
        _finish_run(conn, run_id, status="error", error_msg=str(e))
        _alert_telegram(cfg, f"Agent 2 weekly run failed: {e}")
        raise
    _post_coastalclaw(cfg, "weekly", "ok", len(ready_clients), delivered,
                      int((time.time()-start_ts)*1000))

# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    job = sys.argv[1] if len(sys.argv) > 1 else "onboarding"
    cfg  = load_config()
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if job == "onboarding":
            run_onboarding(cfg, conn)
        elif job == "weekly":
            run_weekly(cfg, conn)
        else:
            print(f"Unknown job: {job}. Use 'onboarding' or 'weekly'.")
    finally:
        conn.close()

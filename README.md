# Agent 2 — Content Mill SaaS

Autonomous agent that generates 5 short-form video scripts + a posting calendar for each paying subscriber weekly, delivered via Google Drive + email. Handles onboarding, billing sync, and content delivery with zero human involvement.

## Revenue model
$150/month per client via Gumroad subscription. 10 clients = $1,500/mo. 20 clients = $3,000/mo.

## Setup

1. Copy `.env.example` to `.env` and fill in credentials
2. Create a Google Cloud service account with Drive + Sheets API access → download JSON
3. Create a Google Form with fields: email, niche, tone, platform, target_audience → link to a Sheet
4. Update `GOOGLE_FORM_URL` in `content_mill_agent.py` with your form URL
5. Install dependencies: `pip install -r requirements.txt`
6. Install Ollama + pull model: `ollama pull llama3.1:8b`
7. Test onboarding: `python content_mill_agent.py onboarding`
8. Register tasks (run as Administrator): `setup_scheduler.bat "C:\path\to\python.exe" "C:\agent2"`

## Required credentials
- `GUMROAD_ACCESS_TOKEN` + `GUMROAD_PRODUCT_ID` — your $150/mo subscription product
- `GOOGLE_SERVICE_ACCOUNT_JSON` — service account JSON with Drive + Sheets access
- `GOOGLE_FORM_SPREADSHEET_ID` — Sheet ID linked to your onboarding Google Form
- `GMAIL_ADDRESS` + `GMAIL_APP_PASSWORD` — Gmail with 2FA + app password enabled

## Jobs
| Job | Schedule | Command |
|-----|----------|---------|
| Onboarding check | Daily 9AM | `python content_mill_agent.py onboarding` |
| Weekly delivery | Monday 6AM | `python content_mill_agent.py weekly` |

## Notes
- Clients are picked up for delivery once they complete the Google Form (status = `ready`)
- Failure for one client never blocks other clients
- CoastalClaw offline never blocks the agent

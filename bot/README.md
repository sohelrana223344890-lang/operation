# OPERATION Telegram bot: site-code setup

The bot can look up site coordinates/address and the key records associated with
a site code. Site and key data stay in a local SQLite database; the Excel
workbooks are read during import and are not changed.

## Setup

From the repository root:

```bash
cd bot
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Edit `bot/.env` and set `BOT_TOKEN`, `ADMIN_PASSWORD`, `EMPLOYEE_PASSWORD`, and
`MASTER_ADMIN_PASSWORD`. Keep `.env` private and do not commit it. Set the
`GROUP_GPI_BL_OPS_CTG`, `GROUP_GPI_METRO_OPERATION`, and
`GROUP_DAILY_ACTIVITIES` values to the exact WhatsApp group IDs or names printed
by the bridge. Install bridge dependencies once with `npm ci` in
`whatsapp_bridge/`; the bot starts the bridge itself. `WHATSAPP_GROUP_ID`
remains available for a legacy TT group.

## Windows one-click start

Install Python 3.11+ and Node.js 20+ if they are not already installed, then
double-click `START.bat` in the repository root. On first run it creates
`bot/.env` from the example and opens it in Notepad, installs Python/Node
dependencies, and imports the two root Excel workbooks when both are present.
It then opens one bot log window; the bot owns and starts the WhatsApp bridge.
`STOP.bat` stops the bot and its child processes. Select WhatsApp Connect in
Master Admin to create a QR code. Run `STOP.bat` before restarting if an older
version left a separate WhatsApp service running.

Daily service logs are written under the ignored root `logs/` directory. Python
and Node dependencies are reinstalled only when their dependency files change.
Excel data is re-imported only if either workbook changes. The expected workbook
names are `ON AIR SITES DETAILS _250630.xlsx` and `.xlsx`.
The bot log reports when Telegram polling starts, API/polling errors, and when a
`/start` command reaches its handler.

## Import the supplied workbooks

Run this from the `bot` directory, with both supplied Excel workbooks at the
repository root:

```bash
python -m app.import_excel --sites "../ON AIR SITES DETAILS _250630.xlsx" --keys "../.xlsx"
```

The importer reads the `Sites` tab for 2G/4G site codes, coordinates, generic
site ID, address, O&M office, district, and thana. It reads the recognized
key-list tabs from the second workbook and indexes entries by site code.
Re-running the importer updates existing site rows and avoids duplicate key
rows. On startup, missing site codes and district/thana metadata are imported
from `ON AIR SITES DETAILS _250630.xlsx`; existing site details are preserved.
Key-list entries are also imported from `.xlsx` on startup. Set
`SITE_WORKBOOK_PATH` and `KEY_WORKBOOK_PATH` to the workbook locations when
they are not in the repository root.

The SQLite file is created at `bot/data/operation.db` by default. Override its
location with `DATABASE_PATH` in `.env`.

## Run and use

```bash
python -m app.main
```

English is the default language. Use the **Language** menu to switch to
Bengali. In Telegram, choose **Admin**, enter the configured admin password,
then choose **ON-CALL**. Use **📍 Sites** or **🗝 Keys** and enter a site code. Site
lookup returns the available address, coordinates, Google Maps link, and
office; key lookup returns matching key records and their source sheet.
`/find CTG_X0518 0748` sends all matching records as a spreadsheet-style image
with the columns Site Code, Key Profile, and Board Location. Variant suffixes
such as `_X`, `_Y`, and `_Z` are normalized only while searching; displayed
values come from the matching Excel row.
At the Employee ID prompt, `/new` starts a restricted guest session. Guest
sessions can use only **📍 সাইট সার্চ** and **Logout**; key search, history, and
admin features remain unavailable.

Private-chat text inputs and bot replies are saved separately by the logged-in
Employee ID. Use `/history [page]` or **🧾 History** to view only that Employee
ID's history. Password entries are never recorded. Logout attempts to remove
that Employee ID's tracked messages from the current Telegram chat; Telegram
only permits deletion for the last 48 hours, so older messages and messages
sent before history tracking was enabled may remain visible in chat.

Master Admin can change the three configured passwords, upload a site/key
workbook, add/deactivate employees, set the office coordinates, and add/edit
site and key records in the same SQLite tables used by Excel imports. The start
screen reads employee/on-duty/task counts from SQLite. Employee Live and work
screens show data stored in SQLite; live GPS/network fields remain unavailable
until the Android app/backend writes employee updates into those records.

The Employee menu groups Employee list and Attendance, and the Master Admin
menu contains the Site Database download action. Manual attendance accepts an active
employee name or ID; the daily list shows present and absent employees.
Attendance is unique per employee per Bangladesh date, so a WhatsApp group
message and a manual entry cannot count the same employee twice. To connect a
group, open **Attendance → Attendance গ্রুপ কানেক্ট** as Master Admin and enter its
WhatsApp group ID (shown in the bridge terminal). The connected bridge records
active employee names or IDs found in messages from that group.

Set `GROUP_DAILY_ACTIVITIES` in `bot/.env` to the WhatsApp group ID or exact
group name. When the bridge connects, it syncs that group's participants into
the employee table, using their WhatsApp phone number as the employee ID when
available, and stores their WhatsApp ID, display name, phone number, and
available profile photo. Group messages refresh the sender's display name and
are also checked for Attendance. The Employee button asks for the Employee
password and then an ID; the resulting profile includes the name, ID, phone,
photo, today's Attendance, and recent Attendance dates.

The bridge also recognizes the `EM_Token_poin` recharge group by its subject.
Optionally set `GROUP_EM_TOKEN_POIN` to that group's exact ID or subject. A
site-coded message in this group is stored as a `Recharge` TT; when its sender
matches an employee synced from `GROUP_DAILY_ACTIVITIES`, that employee's name
is written into the existing tracker responsible/remarks fields.

Use `/admin`, `/masteradmin`, or `/employee` for password-protected direct
entry. `/site`, `/key`, and `/tt` ask for the Admin password;
`/sitecodeadd`, `/sitecodeedit`, `/keyadd`, `/keyedit`, `/keychange`,
`/passwordchange`, `/excelupload`, and `/whatsappconnect` ask for the Master
Admin password and open that screen directly. `/attendance` and `/language`
open their menus; `/back`, `/home`, and `/start` navigate without a password.
Telegram's command menu is populated when the bot starts.

ON-CALL also has **📋 TT Tracker** and **🧭 Movement**. TT rows can be assigned to
an active employee with an ETA. Movement shows the current stored location,
destination and ETA; employee details include the profile fields and photo
managed by Master Admin. Personal employee details are visible only to Admin
users.

## TT message parser

`app.tt_parser.parse_tt_message` parses PGR, TT, Trouble Ticket, and related
messages, including CTG and CG regional site codes, without
connecting to WhatsApp. It creates one record per distinct site code and
carries the sender, group, message ID, TT category, and received timestamp as
metadata. `database.ingest_tt_records` deduplicates by WhatsApp message/site
and normalized site code plus the received minute, including manual entries.
Existing TT rows are preserved by the schema migration.

`app.tt_parser.format_tt_notification` formats newly inserted TT records as an
Admin notification. The listen-only Baileys bridge and Telegram notification worker are documented
in [whatsapp_bridge/README.md](../whatsapp_bridge/README.md).
An Admin who logs in to this bot from a private chat is registered to receive TT
notifications. The start-screen status counters use the latest employee/TT
records in SQLite; Android location reporting needs a reachable backend.

The WhatsApp bridge records text messages from every joined group and relevant
one-to-one chats; private chats are retained only when they contain a site code
or operational TT/activity terms. It deterministically extracts site codes,
then optionally asks Gemini and OpenRouter free models to identify message
details. Provider values are accepted only when their quoted evidence occurs
verbatim in the message; absent/unconfigured providers fall back to the
deterministic parser. Configure `GEMINI_API_KEY` (or the existing
`GEMINI-api` alias) and/or `OPENROUTER_API_KEY` in the private `.env`; free
model defaults are `gemini-3.5-flash-lite` and `openrouter/free`.

BL `Sending` messages are matched once to the oldest unmatched TT for that
site; code-free messages are retained as aggregate signals. Daily Activity
messages are correlated with open TT records by site and Bangladesh date and
can update employee/activity/arrival/completion details. Group and manual TT
records share the same database and duplicate entries of the same category are
deduplicated by normalized site code and received minute; Recharge entries stay
distinct from service TTs. ON-CALL → **📋 TT Tracker** provides today’s TT,
site-code history, manual TT entry, and tracker download. `/tt`, `/ttsite`,
`/ttmanual`, and `/ttdownload [YYYY-MM-DD]` require the Admin password.

Tracker downloads are dated copies of the supplied `TT Traker .xlsx`, with a
formatted daily `TT Tracker` sheet showing date, site code, sender, time, work
type, and issue note. The original sheets are retained: BL, manual, and
other-source records use the existing BL tracker layout, while Metro records
use the existing KTBL/STL layouts. The original workbook is never modified. In
private Telegram chat, Admins can also use `/ttstatus` for a live message refreshed
every 15 seconds (`/ttstop` stops it) and `/ttexport [YYYY-MM-DD]` to download
a 07:00–17:00 Bangladesh-time report (today is the default).

## Backend-dependent alerts

TT notifications work through the WhatsApp bridge. GPS-off and site-arrival
Telegram alerts are not connected yet: the Android app expects `/api/login` and
`/api/location`, but this repository does not include a running FastAPI backend.
The Android API URL is a placeholder until that backend is implemented and
hosted. Do not treat the dashboard problem counter as live until location data
is being received by a backend.

## Deploy the bot and WhatsApp bridge on Render

See the repository's [Render deployment guide](../RENDER.md). The Blueprint
runs both existing services together with persistent SQLite and WhatsApp
session storage. It does not deploy the missing FastAPI backend.
Run its regression tests from the `bot` directory:

```bash
python -m unittest discover -s tests -v
```

# OPERATION WhatsApp listen-only bridge

The bridge uses Baileys to listen to text messages in every joined group and
relevant one-to-one chats, then passes them to Python workers and SQLite. It
never sends messages to WhatsApp. It creates Telegram notifications only for
new, non-duplicate TT records.

## Requirements

- Node.js 20 or newer
- The Telegram bot's Python environment and `bot/.env` configured as described
  in [the bot setup](../bot/README.md)
- A separate WhatsApp number whose owner can scan the QR code

## Install and find the group ID

1. Install the Node dependencies once:

   ```bash
   cd whatsapp_bridge
   npm ci
   ```

2. Start the Telegram bot:

   ```bash
   cd ../bot
   source .venv/bin/activate
   python -m app.main
   ```

   The bot starts and supervises the bridge itself. Do not run `npm start`
   while the bot is running; only one bridge process may use the WhatsApp
   session and status files.

3. Log in to the Telegram bot as Admin from a **private chat** at least once.
   Then enter the Master Admin password; the chat is saved as an authorized TT
   notification recipient.
4. On the first run, choose **📱 WhatsApp Connect** in the Telegram bot's
   Master Admin menu. The bot sends the current QR as a photo; scan it using the
   separate phone at **WhatsApp → Linked devices → Link a device**. The QR
   expires quickly, so request a fresh one if needed. The terminal also prints
   a fallback QR. The session is stored locally in `whatsapp_bridge/.session/`;
   do not share or commit that folder.
5. After login, the bot terminal prints joined group names and IDs. Copy the IDs
   for the BL TT group (for example `GPI-BL Ops CHATTOGRAM`), Metro Operation,
   and `GROUP_DAILY_ACTIVITIES`; each ID ends in `@g.us`.
6. Stop the bot with `Ctrl+C`. In `bot/.env`, set:

   ```dotenv
   GROUP_GPI_BL_OPS_CTG=the-bl-group-id@g.us
   GROUP_GPI_METRO_OPERATION=the-metro-group-id@g.us
   GROUP_DAILY_ACTIVITIES=the-daily-activities-group-id@g.us
   GROUP_EM_TOKEN_POIN=the-em-token-poin-group-id@g.us
   ```

7. Restart the bot. The configured IDs are used to classify BL, Metro, and
   Daily Activity messages. Other joined groups are also collected;
   relevant one-to-one messages are collected when they contain a site code or
   operational TT/activity terms. `WHATSAPP_GROUP_ID` can still identify a
   legacy TT source. The recharge group is auto-detected by the
   `EM_Token_poin` subject; `GROUP_EM_TOKEN_POIN` can override it with an exact
   group ID or subject.
8. To also collect attendance, open **Attendance → Attendance গ্রুপ কানেক্ট**
   in Telegram as Master Admin and enter the attendance group's ID from the
   terminal list. This selection is saved next to the configured SQLite
   database, shared with the bot and bridge, and takes effect without restarting
   the bridge. The attendance group can be different from the TT group.

## What happens to a matching message

The bridge passes text, WhatsApp message/group/sender IDs, display name, chat
type, and received timestamp to `python -m app.tt_worker`. Every joined group
message is indexed; direct messages are indexed only when relevant. Site codes
are found deterministically. If `GEMINI_API_KEY` (or the existing `GEMINI-api`
alias) and/or `OPENROUTER_API_KEY` is configured, the worker tries the free
Gemini model and falls back to OpenRouter on provider errors or limits. The
default model names are `gemini-2.5-flash-lite` and `openrouter/free`. Extracted
fields require exact, in-message evidence; missing facts remain blank.

New group, direct, and manual TT records share a site-code/minute deduplication
key. New TT records notify private-chat Admins who have logged in. BL `Sending`
messages with a site code match the oldest unmatched TT; code-free messages
increment the aggregate Sending count. Daily Activity reports are joined to
open TT records by site and Bangladesh date, updating recorded work, employee,
arrival, completion time, and duration when the message supports those facts.
Site-coded messages in the `EM_Token_poin` group are recorded as `Recharge`
TTs. Sender IDs/phone numbers are matched against the employee roster synced
from `GROUP_DAILY_ACTIVITIES`, and matched employee names are included in the
existing tracker fields.

Messages from the configured attendance group are passed to
`python -m app.attendance_worker`. A message marks each active employee whose
name or ID appears as present; unknown names are ignored. Manual and WhatsApp
attendance share the same `(employee, local date)` uniqueness constraint, so
repeated messages or a manual/WhatsApp overlap do not add a second entry.

TT events update dated copies of `TT Traker .xlsx` using only its existing
sheets and columns. BL, manual, and other-source records use the existing BL
layout; Metro records use the existing KTBL/STL layouts. Telegram Admins can
search today's messages by site code, manually enter a TT, and download the
tracker from ON-CALL → **📋 TT**. `/ttstatus` refreshes a status message
every 15 seconds and `/ttexport [YYYY-MM-DD]` downloads a selected day's
07:00–17:00 Bangladesh-time report.

The listener is receive-only: it does not call any WhatsApp send API. A closed
connection is retried with a delay that grows to 30 seconds. A logged-out
session stops instead of retrying endlessly; inspect the terminal and scan a
new QR only if WhatsApp requires relinking.

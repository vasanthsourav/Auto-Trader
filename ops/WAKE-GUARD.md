# Wake-guard — auto-wake + "did it come up?" WhatsApp alert

Goal: the Mac sleeps outside market hours, **wakes itself for the session**, and
if it *fails* to wake, you get a **WhatsApp** so you can switch it on manually.

## Why the alert must be external
If the Mac is off, nothing on it can tell you. So the design is a **dead-man's-
switch**: when the Mac wakes and is healthy, `wake-check.sh` **pings out** to a
free watchdog. If that ping doesn't arrive by ~9:10, the *watchdog* WhatsApps
you. No ping = the Mac didn't wake.

```
08:55  pmset auto-wakes the Mac ─► stack resumes (launchd)
09:05  wake-check.sh runs ─┬─► pings Healthchecks.io  ─► (silence) ─► watchdog WhatsApps you
                           └─► WhatsApps you "✅ up"       if the ping never came
```

## One-time setup (your accounts — I can't create these)

### 1. Auto-wake the Mac (weekdays 08:55)
```bash
sudo pmset repeat wakeorpoweron MTWRF 08:55:00
pmset -g sched          # verify the schedule
```
Requires the Mac plugged in + lid open (or clamshell w/ external display+power).

### 2. WhatsApp channel — CallMeBot (free)
- Add **+34 644 51 95 23** to contacts, WhatsApp it: `I allow callmebot to send me messages`
- You'll get an **apikey**. Then add to `ops/local.env`:
  ```bash
  export CALLMEBOT_PHONE=<your number with country code, e.g. 9198XXXXXXXX>
  export CALLMEBOT_APIKEY=<the apikey>
  ```
- Test: `zsh ops/wake-check.sh` → you should get the "✅ up" WhatsApp.

### 3. External dead-man's-switch — Healthchecks.io (free)
- Sign up at healthchecks.io, create a check:
  - **Schedule:** cron `*/10 9-23 * * 1-5`, **timezone Asia/Kolkata**, **grace 20 min**
  - The heartbeat pings this **every ~5 min from 09:00–23:30**, so a *missing*
    ping catches BOTH "Mac never woke" AND "Mac slept/crashed mid-session" —
    covering **NFO (→15:30) and MCX (→23:30)**, not just the open.
- Copy its **ping URL** → `ops/local.env`:
  ```bash
  export HEALTHCHECK_PING_URL=https://hc-ping.com/<your-uuid>
  ```
- In the check's **Integrations**, add a **Webhook** for the *"down"* event pointing to CallMeBot:
  ```
  https://api.callmebot.com/whatsapp.php?phone=<yourphone>&text=Green+Book+did+NOT+wake+-+switch+on+your+Mac&apikey=<apikey>
  ```
  Now if the 09:05 ping is missing (Mac asleep/off), Healthchecks.io fires that
  webhook → **WhatsApp: "switch on your Mac"**.

### 4. Load the timers
```bash
chmod +x ops/wake-check.sh
cp ops/com.greenbook.caffeinate.plist ops/com.greenbook.wakecheck.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.greenbook.caffeinate.plist
launchctl load ~/Library/LaunchAgents/com.greenbook.wakecheck.plist
```

## Test it end-to-end
- **Success path:** `zsh ops/wake-check.sh` → WhatsApp "✅ up" + Healthchecks shows a ping.
- **Failure path:** in Healthchecks.io hit "Pause" (simulates no ping past grace) → you should get the "did NOT wake" WhatsApp. Un-pause after.
- **Real drill:** one evening `sudo pmset sleepnow`; next morning confirm it wakes + you get "✅ up". If it doesn't wake, you'll get the failure WhatsApp instead.

## Notes
- Only covers the equity window (09:05 check, caffeinate to 15:30). For MCX
  evenings, raise the caffeinate `-t` and add a later check.
- The daily Samco re-login is still manual — the "✅ up" message reminds you.

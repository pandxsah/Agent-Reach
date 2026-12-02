# Operon creator-discovery worker

Finds candidate Instagram usernames for a niche and sends them to Operon's Control Center
(admin.heyoperon.tech → **Creator Discovery**). It sends **usernames only**. Operon checks each one
through Meta's official Business Discovery API, and every number you see in the console comes from Meta.

## Setup (once)

```sh
git clone https://github.com/pandxsah/Agent-Reach && cd Agent-Reach
pip install -e .
agent-reach doctor            # optional: shows which sources work on this machine
```

Set two environment variables (Windows PowerShell shown; use `export` on macOS/Linux):

```powershell
$env:OPERON_FUNCTIONS_URL = "https://<project-ref>.supabase.co/functions/v1"
$env:DISCOVERY_WORKER_TOKEN = "<same value as the Supabase secret DISCOVERY_WORKER_TOKEN>"
```

## Run

```sh
python operon_worker/worker.py          # process every queued search, then exit
python operon_worker/worker.py --loop   # keep checking every 5 minutes
```

Queue a search in the console, run the worker, then open the search in the console and click
**Verify pending**. Approve the right accounts into the niche's seed list.

## Sources

| Source | Login | Notes |
|---|---|---|
| Web | none | Searches for "top <niche> creators" articles and reads them for Instagram links |
| YouTube | none | Channel and video descriptions that link an Instagram profile |
| Reddit | Reddit login | Threads recommending creators |
| Instagram | Instagram login | **Secondary account only.** Experimental; may stop working at any time |

## Rules

- Never log the worker into Instagram with your main account or Operon's account.
- The token stays in your environment. Never commit it.
- The worker is read-only. It never posts, likes, follows or messages anyone.

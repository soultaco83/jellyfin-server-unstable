#!/usr/bin/env python3
"""Send one Discord message about the job that is ending. It never fails the job.

  notify.py --status STATUS [--quiet true] [--note TEXT]

--quiet true: say nothing if the job succeeded (a daily sync that found nothing new).
Picks up by itself: AI fixes (ai-fix.py), /tmp/failed_patches.txt, /tmp/merge_results.txt and,
for a failure, the last error lines of the job's log.

Environment: DISCORD_WEBHOOK, NOTIFY_TOKEN (the job's token, to read the run's details).
The same file is used in every repository: change one, copy it to the others.
"""
import argparse, json, os, re, subprocess, time
import urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ENV = os.environ
REPO, SERVER = ENV.get("GITHUB_REPOSITORY", "unknown/unknown"), ENV.get("GITHUB_SERVER_URL", "")
EVENTS = Path(ENV.get("AI_EVENTS_FILE") or "/tmp/ai-fix-events-%s-%s" % (ENV.get("GITHUB_RUN_ID", "local"), ENV.get("GITHUB_JOB", "job")))
LOOK = {"success": ("✅", "Success", 0x2ECC71), "failure": ("❌", "Failed", 0xE74C3C), "cancelled": ("⚪", "Cancelled", 0x95A5A6)}
TRIGGERS = {"schedule": "Schedule", "workflow_dispatch": "Started by hand", "push": "Push", "workflow_run": "After another workflow", "pull_request": "Pull request"}
ERROR = re.compile(r"\berror\b|^e: |\bfatal\b|\bfailed\b|unresolved reference|cannot find|no such", re.I)
NOISE = re.compile(r"\[error\]|exitcode|job failed|docker proxy probe|docker\.sock|\becho\b|fail-on-|^\+ |0 error|ai-fix\]|^##|FAILED_|if:|\$\{", re.I)


def get(path, raw=False):
    headers = {"Authorization": f"token {ENV['NOTIFY_TOKEN']}"} if ENV.get("NOTIFY_TOKEN") else {}
    with urllib.request.urlopen(urllib.request.Request(f"{SERVER}/api/v1/repos/{REPO}{path}", headers=headers), timeout=20) as r:
        return r.read().decode(errors="replace") if raw else json.loads(r.read())


def quietly(f, default):
    try:
        return f()
    except Exception as e:                     # a missing detail must not stop the message
        print(f"[notify] detail left out: {type(e).__name__}: {e}")
        return default


def lines(path):
    p = Path(path)
    return [l.strip() for l in p.read_text(errors="replace").splitlines() if l.strip()] if p.is_file() else []


def listing(items, limit=950):
    out = ""
    for n, i in enumerate(items):
        if len(out) + len(i) > limit:
            return out + f"... and {len(items) - n} more"
        out += i + "\n"
    return out.strip()


def duration():
    """Time since the job's container started."""
    ticks = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
    s = int(float(Path("/proc/uptime").read_text().split()[0]) - ticks / os.sysconf("SC_CLK_TCK"))
    return f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else f"{s // 60}m {s % 60}s"


def log_errors():
    jobs = get(f"/actions/runs/{ENV['GITHUB_RUN_ID']}/jobs")
    jobs = jobs if isinstance(jobs, list) else jobs.get("jobs") or jobs.get("workflow_jobs") or []
    running = [j for j in jobs if j.get("status") in ("running", "in_progress", "failure")]
    text = get(f"/actions/jobs/{running[-1]['id']}/logs", raw=True)
    text = re.sub(r"(?m)^\d{4}-\d\d-\d\dT\S+ ", "", re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text))
    found = [l.strip()[:220] for l in text.splitlines() if ERROR.search(l) and not NOISE.search(l)]
    return list(dict.fromkeys(found))[-6:]


def message(status, note):
    icon, word, colour = LOOK.get(status, ("❔", status or "Unknown", 0x95A5A6))
    web = quietly(lambda: get("")["html_url"], f"{SERVER}/{REPO}")          # the public address, not the LAN one
    number, sha, workflow = ENV.get("GITHUB_RUN_NUMBER", "?"), ENV.get("GITHUB_SHA", ""), ENV.get("GITHUB_WORKFLOW", "workflow")
    run = f"{web}/actions/runs/{number}"                                     # Forgejo's address uses the number, not the id
    name = REPO.split("/")[-1]
    subject = quietly(lambda: subprocess.run(["git", "log", "-1", "--format=%s", sha], capture_output=True, text=True, check=True).stdout.strip(), "")
    events = quietly(lambda: [json.loads(l) for l in lines(EVENTS)], [])
    patches = [l.split("|") for l in lines("/tmp/failed_patches.txt")]
    prs = [l for l in lines("/tmp/merge_results.txt") if l.startswith("❌")]
    plain = lambda t: re.sub(r"[\[\]`*_~|<>]", "", t)

    fields = [("Status", f"{icon} {word}", True), ("Workflow", workflow, True), ("Took", quietly(duration, "?"), True),
              ("Trigger", TRIGGERS.get(ENV.get("GITHUB_EVENT_NAME", ""), ENV.get("GITHUB_EVENT_NAME", "?")) + f" ({ENV.get('GITHUB_ACTOR', '?')})", True),
              ("Branch", f"[{plain(ENV.get('GITHUB_REF_NAME', '?'))}]({web}/src/branch/{ENV.get('GITHUB_REF_NAME', '')})", True),
              ("Commit", f"[{sha[:8]}]({web}/commit/{sha}) {plain(subject)[:100]}", True)]
    for e in events:
        fields.append(("🤖 AI fixed it" if e["fixed"] else "🛑 AI could not fix it: needs you",
                       f"**{plain(e['what'])}**\n{e['text'][:700]}" + (f"\n{e['link']}" if e.get("link") else ""), False))
    if prs: fields.append(("PRs left out", listing(prs), False))
    if status == "failure":
        if patches: fields.append(("Failed patches", listing([f"`{p[0]}` {p[2] if len(p) > 2 else ''}" for p in patches]), False))
        errors = quietly(log_errors, [])
        if errors: fields.append(("Last errors", "```\n" + listing(errors).replace("```", "'''") + "\n```", False))
    if note and status == "success": fields.append(("Result", note, False))
    if status == "success" and any(not e["fixed"] for e in events): colour = 0xF39C12      # passed, but something was left out
    return {"username": "Forgejo", "allowed_mentions": {"parse": []}, "embeds": [{
        "title": f"{icon} {name}: {word}"[:250], "url": run, "color": colour,
        "description": f"**[Repository]({web})** • **[Run #{number}]({run})** • [All runs]({web}/actions) • [Issues]({web}/issues) • [Pull requests]({web}/pulls)",
        "fields": [{"name": n, "value": (v or "?")[:1024], "inline": i} for n, v, i in fields][:25],
        "timestamp": datetime.now(timezone.utc).isoformat()}]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", required=True); ap.add_argument("--quiet", default=""); ap.add_argument("--note", default="")
    a = ap.parse_args()
    status = a.status.lower()
    if status == "success" and a.quiet == "true" and not EVENTS.exists():
        return print("[notify] nothing new: no message")
    hook = (ENV.get("DISCORD_WEBHOOK") or "").strip()
    if not hook:
        return print("::warning::no DISCORD_WEBHOOK_API secret: no Discord message")
    body = json.dumps(message(status, a.note)).encode()
    for _ in range(3):
        try:
            urllib.request.urlopen(urllib.request.Request(hook, data=body, headers={"Content-Type": "application/json", "User-Agent": "forgejo-notify/1"}), timeout=20).close()
            return print("[notify] Discord message sent")
        except urllib.error.HTTPError as e:
            print(f"::warning::Discord answered {e.code}: {e.read().decode(errors='replace')[:300]}")
            if e.code != 429 and e.code < 500: return
        except (OSError, ValueError) as e:
            print(f"::warning::Discord not reached: {type(e).__name__}")     # no details: they could contain the address
        time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"::warning::notify.py failed: {type(e).__name__}: {e}")

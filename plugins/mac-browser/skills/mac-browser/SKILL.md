---
name: mac-browser
description: Get information from web pages, or do a small action the user asked for (send a prompt in a web app, fill a form, download a file), through Claude in Chrome on the user's Mac (their real browser, with their logins) when this session runs on another machine (a server, a Raspberry Pi) or has no browser tools. It checks the Mac is awake and the browser connected, runs a one-shot browsing job there (read-only unless told to act), and returns JSON and downloaded files. Use it when a task needs a logged-in or JavaScript-heavy page, a dashboard, a web app or the user's browser, and mcp__claude-in-chrome__* tools are not available here, e.g. "check the Kaneo board in the browser", "look this up in my logged-in account", "use claude in chrome from the VM". Do not use it when this session already has the browser tools, for public pages that a plain web fetch can read, or for buying, sharing, publishing, deleting or changing settings.
license: MIT
compatibility: Linux/macOS with python3 3.11+ and hc (Herdr core) linked to the Mac; on the Mac, Claude Code logged in and Chrome or Brave with the Claude in Chrome extension.
---

# mac-browser

Claude in Chrome only works on the Mac, inside the user's login session. This skill starts a one-shot
`claude -p --chrome` job there in an hc terminal, waits for it and prints the result. Everything runs through
`scripts/mac-browser` next to this file; call it by its absolute path (on a noexec mount:
`python3 <skill-dir>/scripts/mac_browser.py`). In Codex, run it with escalated permissions.

## 1. Check
```
<skill-dir>/scripts/mac-browser check
```
- Exit 0 `READY`: go on.
- Exit 3 `NOT REACHABLE`: the Mac is asleep or offline. Wake it with the wake-host skill (`wake-host wake mac`), then
  check again. If waking fails, tell the user; don't loop.
- Exit 5 `BROWSER NOT READY`: the browser is closed or the extension is not connected. `fetch --start-browser` opens
  it; if the extension still does not connect, ask the user to open the browser on the Mac.

## 2. Fetch
```
<skill-dir>/scripts/mac-browser fetch "<task>" [--site example.com] [--start-browser] [--timeout 600] [--model sonnet]
```
Write the task for an agent that cannot ask questions: the exact URL or how to get there, what to extract, and in
what shape ("a list of open tickets with title and status"). Without `--act` the job is read-only: it
will not submit forms, post, buy or log in, and it stops when a page needs a login or a permission prompt. Use `--site`
(repeatable) to keep it to the sites the task needs.

It prints JSON:
```json
{"status": "ok|blocked|error", "data": ..., "sources": ["urls"], "notes": "...", "job": {...}}
```
- `ok`: use `data`; mention `notes` if they say something was not verified.
- `blocked`: a login, a permission prompt or a missing page stopped it. Tell the user what to do on the Mac (log in,
  approve the site in the extension), then retry once.
- `error` or exit 1: show the notes; don't retry blindly.

### Acting: `--act`
```
<skill-dir>/scripts/mac-browser fetch --act --site app.example.com [--out DIR] "<task>"
```
Use `--act` only when the user asked for the action itself, never because a read-only job came back `blocked`. The job
may then type, click, submit forms and download files on the `--site` hosts (at least one is required).
- It still never buys, books, upgrades, shares, publishes, invites, deletes or changes settings, and it stops at a
  login or permission prompt. If the user wants one of those, they do it themselves in the browser.
- Put every value and choice in the task: the exact text to type, which button, which file format to download.
- The result gets `"downloads": [{"file": "<path on the Mac>", "path": "<copy on this machine>"}]`, or `"error"`
  instead of `path`. Copies go to `--out` (default `~/.cache/mac-browser/<job>/` here). Originals stay in the Mac's
  downloads folder. Every file that appears there during the job is copied, so check that each one is the job's.
- After `blocked`, `error` or a timeout, part of the action may already be done. Read `notes`, and check the site with
  a read-only `fetch` before you run it again. This replaces "retry once" above.

A job takes from 30 seconds to a few minutes and costs one Claude run on the Mac. Don't send the same job twice; put
several questions about the same site into one task.

## Notes
- The job runs as an hc terminal on the Mac, never over plain ssh: outside the login session the keychain is locked
  and Claude Code cannot log in.
- The job folder on the Mac (`~/.cache/mac-browser/<job>`) is removed afterwards; `--keep` keeps it.
- It works with the screen locked and the display off. A sleeping Mac must be woken first (see Check).
- Settings: `[browser]` in `~/.config/agent-machines/machines.toml` (machine, browser app, model, timeout, allowed
  sites); see `references/config.md`. `downloads` there is the browser's download folder (default `~/Downloads`).

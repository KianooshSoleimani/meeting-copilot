---
name: meeting-brief
description: Summarize the current coding-assistant session as a "work brief" for Meeting Copilot, so you can answer questions about this work in a meeting. Use when the user types /meeting-brief or asks for a meeting brief, a summary of this session for a meeting, or to send this session to the meeting copilot.
---

# Meeting brief

Write a short brief of THIS conversation's work, so that during a meeting the Meeting
Copilot can answer colleagues' questions about it
as your own work. Then copy it to the clipboard and, if the copilot is running,
send it there.

## 1. Write the brief

Use only what actually happened in this session (what was asked, built, changed, tested,
measured, decided, and what failed). Never invent results. If something was not verified,
say "not tested yet". Before writing, re-read the session for: every bug found (fixed or
not), every place where a careful choice or a workaround was needed, every part of the
code or system that was touched, and anything left open. These are what colleagues ask
about, so they must be in the brief.

Write it in simple, spoken-style English (B2 level), in this exact shape:

```
# <short title of the work> (<YYYY-MM-DD>)
Topics: <5-12 comma-separated keywords people would use in a meeting for this work:
feature names, ticket ids, screen/service/module names, the bug's symptom>

## What I worked on
- 1-3 bullets: the goal, why it mattered, and which product/feature/ticket it belongs to.

## What I did / built
- Concrete changes, in plain words (what it does for users or the team).

## How it works (parts of the code / system)
- One bullet per part I touched: its name as the team calls it (service, module, screen,
  endpoint, job, table), what it does, and how the pieces connect. Enough that I can
  explain "how does X work?" or "where does Y happen?" out loud, without reading code.

## Bugs and issues
- Each bug or problem found: symptom -> cause -> fix (or "still open" and the workaround).
  Include known limitations and edge cases that still fail.

## Careful details
- Things done carefully or that are easy to break: edge cases handled, data migrations,
  backward compatibility, security/permissions, performance, things NOT to change and why.

## Results and numbers
- Measured facts: speeds, counts, sizes, before -> after, test results, dates.

## Decisions and reasons
- Decision - why, and what was rejected.

## Still open / next steps
- What is left, who/what it waits on, rough time if one was said.

## Likely questions and short answers
- Q: <question a manager, teammate, QA or reviewer would ask>
  A: <1-2 sentence spoken answer, first person, with the concrete fact>
  (8-15 of these, covering: status and timeline; "is it tested / how did you test it";
  each bug: "what caused it / is it fixed"; "how does <part> work"; "why did you do it
  this way and not <alternative>"; risks / "can this break <other thing>"; "what's left";
  anything a reviewer would challenge.)
```

Rules:
- First person ("I moved...", "I decided..."). Do not mention AI or assistants.
- Be concrete: keep the real names of features, modules, endpoints, screens and tickets
  (the copilot matches the meeting topic against them). Skip raw file paths, code and
  commands unless a teammate would say them in the meeting.
- Keep it under ~700 words; cut the least likely questions first.
- NEVER include secrets: passwords, API keys, tokens, private keys, UUIDs, IP addresses
  of private servers, account numbers. Replace with a plain description ("the API key").
- Skip sections that have nothing.

## 2. Deliver it

Save it to a temp file, copy it, and push it to the copilot's live session (append mode):

```bash
F="${TMPDIR:-/tmp}/meeting-brief.md"
cat > "$F" <<'BRIEF'
<the brief>
BRIEF
pbcopy < "$F" 2>/dev/null || clip.exe < "$F" 2>/dev/null || xclip -selection clipboard < "$F" 2>/dev/null || true
python3 -c 'import json,sys; print(json.dumps({"text": open(sys.argv[1]).read(), "mode": "append"}))' "$F" \
  | curl -s -m 3 -X POST -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:8765/api/brief \
  || echo "copilot not running"
```

- If the curl answers `{"ok": true, ...}`, tell the user it was added to the live meeting
  session (give the session title from the reply).
- If the copilot is not running, say the brief is on the clipboard: paste it in the copilot
  at **Prepare -> Work brief** (full page) or the **📋** button in the Chrome glass panel.
- Finally show the brief itself in the reply so the user can read it.
- Use `"mode": "replace"` only if the user asks to replace the existing brief.

# Commit gate

`core.hooksPath` points here, so every commit in this repo runs `pre-commit`
before it lands. Cloning and running `git config core.hooksPath scripts/hooks`
is the whole install; nothing else to remember.

## What it blocks

1. **The repo being public while personal data is staged.** It prints the
   visibility every commit so the fact is in front of you at the moment it
   matters.
2. **Personal or runtime paths** — `context/`, `personal/`, `journal/`,
   `private/`, `me.yaml`, `me-digest.md`, `horizon.json`, `.env`, `*.private`,
   `*.local`. These belong under `$HERMES_HOME`, not in git.
3. **Personal data inside staged content** — salary figures, certification
   expiry, birthdays, behavioural or psychological model vocabulary, medical
   language. Narrow on purpose: a gate that cries wolf gets bypassed.
4. **Long commit messages.** Over 19 lines total is rejected. House style is
   8-17 body lines. A short message cannot accidentally include what an essay
   does.
5. **Commit messages that name personal data**, and messages that narrate their
   author (`I used`, `I noticed`). A commit is a fact about the code.

## Bypass

`git commit --no-verify`. Deliberate, not forgotten.

## Why a hook and not just a rule

The rules already existed as prose in two skills. They were written after the
incident and did not prevent it, because prose is consulted by choice and a hook
is consulted by git. Add a gate for anything the user has already had to ask for
twice.

## Test before trusting

Every branch of this hook was exercised against the real commits that leaked
during the 2026-12-03 incident. If you change a pattern, re-run those fixtures:

```bash
printf 'feat(x): y\n\nBirthdays live in the calendar.\nMB-500 expires 2026-12-09.\n' \
  > /tmp/msg.txt && bash scripts/hooks/pre-commit /tmp/msg.txt   # must exit 1
```

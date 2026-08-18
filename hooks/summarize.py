#!/usr/bin/env python3
"""Turn a quill session's transcript into structured meeting notes.

Wired up as quill's `on_stop` hook, so it runs once per meeting with the
session directory as its only argument:

    {"on_stop": "~/.config/quill/venv/bin/python /path/to/hooks/summarize.py"}

Reads `transcript.md`, writes `summary.md` beside it, and notifies. Everything
it has to say goes to `summarize.log` in the same directory — the hook is
spawned by a LaunchAgent, so stderr has nowhere to land.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

MODEL = "claude-sonnet-5"

# USD per million tokens, (input, output), keyed by model — the log reports a
# real cost per meeting, and a hardcoded rate silently lies the moment MODEL
# changes. Standard rates: Sonnet 5 is on introductory pricing ($2/$10) through
# 2026-08-31, so the logged figure runs slightly high until then.
PRICING = {
    "claude-sonnet-5": (3.00, 15.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-haiku-4-5": (1.00, 5.00),
}

# Thinking is on by default on this model and shares the max_tokens budget with
# the response, so this is deliberately well above the length of any real
# summary — too tight and notes get truncated mid-sentence.
MAX_TOKENS = 16_000

# Summarizing an existing transcript is not a reasoning-heavy task, and effort
# drives thinking tokens, which bill at the output rate. Raise to "high" if the
# notes come out shallower than you want.
EFFORT = "medium"

# A transcript shorter than this is a mic test or a call that never happened.
# Below the bar, a summary costs money to say nothing.
MIN_WORDS = 40

# Resolution order for the key: env var first (so a shell run can override),
# then this file. The LaunchAgent environment has almost nothing in it, which
# is why the file exists at all.
KEY_FILE = Path.home() / ".config/quill/anthropic-api-key"

PROMPT = """\
You are writing the meeting notes for the person labelled `me` in this \
transcript. `them` is everyone on the other side of the call.

The transcript is machine-generated and imperfect: expect mangled proper nouns, \
missing punctuation, and the occasional dropped word. Read through those errors \
to the intent, but never invent a fact to smooth one over.

Write the notes as follows.

Group by topic, not chronology. A meeting that circles back to pricing three \
times gets one pricing section, not three. Give each section a `##` heading \
naming the actual subject — "Referral attribution", "Q3 hiring plan" — never a \
generic label like "Discussion" or "Key points".

Under each heading, use bullets. Keep every specific: numbers, dates, amounts, \
percentages, names, job titles, company names, deadlines, contract terms. Those \
are the reason someone reads notes instead of the transcript. Nest sub-bullets \
where detail hangs off a parent point.

Attribute a position when it matters who held it. "Simon proposed a 3-year \
term" beats "a 3-year term was proposed" — the notes are read later by someone \
deciding what to do about Simon.

Mark decisions plainly. If something was agreed, say it was agreed. If it was \
raised and left open, say it is open. Do not let a maybe read as a yes.

End with `## Action items` — one bullet per commitment, each starting with the \
owner's name (or "Me"), and including the deadline if one was stated. Omit the \
section entirely if nobody committed to anything; an empty checklist is worse \
than none.

Write in plain sentences. No preamble, no "in this meeting", no closing summary \
paragraph, no filler like "the participants discussed". Start at the first \
`##` heading.

If the transcript is too garbled or too sparse to support real notes, say so in \
one line rather than padding it out.
"""


def log(session: Path, message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} {message}\n"
    try:
        with (session / "summarize.log").open("a") as handle:
            handle.write(line)
    except OSError:
        pass
    sys.stderr.write(line)


def notify(title: str, body: str) -> None:
    """Best-effort banner. A failure here must never fail the summary."""
    script = (
        f'display notification {json.dumps(body)} with title {json.dumps(title)}'
    )
    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def read_api_key() -> str | None:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    try:
        key = KEY_FILE.read_text().strip()
    except OSError:
        return None
    return key or None


def summarize(transcript: str, api_key: str) -> tuple[str, object]:
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)

    # Streamed because a long meeting is a long request, and a non-streaming
    # call at this max_tokens risks an HTTP timeout with the work already paid
    # for. get_final_message() gives back the whole thing regardless.
    with client.messages.stream(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=PROMPT,
        output_config={"effort": EFFORT},
        messages=[{"role": "user", "content": transcript}],
    ) as stream:
        message = stream.get_final_message()

    # A refusal is a successful HTTP response with empty or partial content, so
    # this has to be checked before reading the blocks rather than after.
    if message.stop_reason == "refusal":
        category = getattr(message.stop_details, "category", None)
        raise RuntimeError(f"model declined to summarize (category: {category})")

    text = "".join(b.text for b in message.content if b.type == "text").strip()
    if not text:
        raise RuntimeError(f"empty response (stop_reason: {message.stop_reason})")

    usage = message.usage
    return text, usage


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("usage: summarize.py <session-dir>\n")
        return 2

    session = Path(sys.argv[1]).expanduser()
    if not session.is_dir():
        sys.stderr.write(f"not a directory: {session}\n")
        return 2

    transcript_path = session / "transcript.md"
    summary_path = session / "summary.md"

    if summary_path.exists() and "--force" not in sys.argv:
        log(session, "summary.md already exists — skipping (pass --force to redo)")
        return 0

    try:
        transcript = transcript_path.read_text()
    except OSError as error:
        log(session, f"no transcript to summarize: {error}")
        return 1

    if len(transcript.split()) < MIN_WORDS:
        log(session, f"transcript under {MIN_WORDS} words — skipping")
        return 0

    api_key = read_api_key()
    if not api_key:
        log(session, f"no API key in $ANTHROPIC_API_KEY or {KEY_FILE}")
        notify("quill — summary skipped", "No Anthropic API key configured.")
        return 1

    log(session, f"summarizing with {MODEL} (effort={EFFORT})")
    try:
        text, usage = summarize(transcript, api_key)
    except Exception as error:  # noqa: BLE001 — the hook must never crash silently
        log(session, f"summarization failed: {type(error).__name__}: {error}")
        notify("quill — summary failed", str(error)[:200])
        return 1

    # Front matter so a future notepad UI (or Obsidian) has something structured
    # to read without re-parsing the prose.
    header = "\n".join(
        [
            "---",
            f"session: {session.name}",
            f"model: {MODEL}",
            f"generated: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
            "---",
            "",
        ]
    )
    summary_path.write_text(header + text + "\n")

    rate_in, rate_out = PRICING.get(MODEL, (0.0, 0.0))
    cost = (
        usage.input_tokens * rate_in + usage.output_tokens * rate_out
    ) / 1_000_000
    priced = f" · ~${cost:.3f}" if MODEL in PRICING else ""
    log(
        session,
        f"wrote summary.md · {MODEL} · in={usage.input_tokens} "
        f"out={usage.output_tokens}{priced}",
    )
    notify("quill — notes ready", session.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())

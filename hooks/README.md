# hooks

Things quill runs after a session, via the `on_stop` config key. Nothing in
here is upstream — it's a local addition, kept in its own directory so it never
collides with a `git merge upstream/master`.

## summarize.py

Turns `transcript.md` into `summary.md`: structured, topic-grouped meeting
notes with the specifics kept and an action-item list at the end. This is the
part quill doesn't do — it records and transcribes; nothing in the app reads a
transcript back and tells you what happened in the meeting.

### Setup

One Python environment, outside the repo, because the hook runs under a
LaunchAgent whose `PATH` is nearly empty and can't be relied on to find a
`python3` with the SDK installed:

```sh
python3 -m venv ~/.config/quill/venv
~/.config/quill/venv/bin/pip install anthropic
```

The API key, same reasoning — a LaunchAgent doesn't inherit your shell's
environment, so `export ANTHROPIC_API_KEY` in a dotfile is invisible here:

```sh
mkdir -p ~/.config/quill
printf '%s' 'sk-ant-...' > ~/.config/quill/anthropic-api-key
chmod 600 ~/.config/quill/anthropic-api-key
```

`$ANTHROPIC_API_KEY` still wins if it's set, which is what you want when
running the script by hand from a terminal.

Then point `on_stop` at it — absolute paths on both, for the same reason:

```json
{
  "on_stop": "~/.config/quill/venv/bin/python ~/quill/hooks/summarize.py"
}
```

quill appends the session directory as the final argument, so the command
string takes no placeholder.

### Running it by hand

```sh
~/.config/quill/venv/bin/python hooks/summarize.py ~/Recordings/2026.08.14-1437
```

It refuses to overwrite an existing `summary.md`, so notes you've edited
survive a re-run. Pass `--force` when you actually want to regenerate.

### What it costs

Roughly $0.09 for an hour-long meeting on `claude-sonnet-5` — about 20K input
tokens and a couple of thousand out. Each run logs its actual token counts and
cost to `summarize.log` in the session directory, so the guess above gets
replaced by your real numbers within a few meetings.

| Model | Per hour-long meeting |
|---|---|
| `claude-haiku-4-5` | ~$0.03 |
| `claude-sonnet-5` (current) | ~$0.09 |
| `claude-opus-5` | ~$0.15 |

Change `MODEL` at the top of the script and add its rates to `PRICING` in the
same edit — the logged cost is computed from that table, so a model without an
entry logs token counts and omits the dollar figure rather than quoting a wrong
one.

The other knob is `EFFORT`, `medium` by default. This is summarization rather
than reasoning, and effort drives thinking tokens, which bill at the output
rate. Raise it to `high` if the notes come out shallower than you want — try
that before rewriting the prompt.

### What it deliberately doesn't do

- **Summarize trivia.** Under 40 words of transcript, it exits without calling
  the API — a mic test shouldn't cost anything.
- **Fail loudly.** Every error path writes to `summarize.log` and posts a
  notification. The hook is spawned detached by the app, so an uncaught
  exception would otherwise vanish with nothing to show for it.

### Privacy

This sends the transcript to the Anthropic API. That is a real departure from
quill's "nothing ever leaves this machine" design, and worth knowing if a
meeting is under NDA. Set `on_stop` to something else, or drop the key, and
recording and transcription stay entirely local as before.

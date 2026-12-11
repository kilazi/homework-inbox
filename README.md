# homework-inbox
One phone-first page for your Gmail and Slack: it ranks who is waiting on you, does the homework, drafts each reply, and sends nothing until you tap to confirm that one message.

![a ranked card with its homework and the confirm sheet](docs/screenshot.png)

The real page on made-up data (`--demo`).

```
pipx install git+https://github.com/kilazi/homework-inbox
```

`homework-inbox --demo` opens a made-up inbox on http://127.0.0.1:8765. For your own: `homework-inbox init` (Gmail app password, Slack user token, Anthropic key or any LLM command), then `homework-inbox`.
Sending is off until you start it with `--allow-send`; until then every card has Copy & open. Needs Python 3.9+, no other dependencies.

## Why not your mail app's AI drafts?
Those draft inside one app, one thread at a time. homework-inbox puts Gmail and Slack in one queue, sorted by priority and then by who has waited longest. Each draft comes with the facts it used and where it found them.
The send path is narrow on purpose. Every send is one message at a time, after a confirm sheet that shows the exact text and everyone who will read it. The server refuses a changed audience, a reused confirm, the same text twice and drafts with blanks like [name]. A card closes only when your reply shows up in Gmail or Slack.

Apache-2.0. Reusing it? Keep the NOTICE: credit kilazi/homework-inbox.

More: https://kilazi.com/wiki/homework-inbox/ · by kilazi

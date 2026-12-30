# orberad-command-bridge

<img src="docs/orberad.svg" align="right" width="72" alt="The logo of Orberad">

Connect one assistant program of your own to Orberad and ask it things from the terminal and the web. A
plugin of [Orberad](https://github.com/Vasissualiyp/orberad).

![The web: asking the assistant why an agent is waiting, over that agent's conversation](docs/screenshots/sheet-desktop.png)

## What it does

You have a program that can answer questions: an assistant, a script, a wrapper around services you already
run. Orberad starts it as a process, writes one JSON request to its stdin and reads one JSON answer from its
stdout; [docs/contract.md](docs/contract.md) is the whole interface. You then get `orberad ask` in the terminal,
an "ask" sheet on the web, and other plugins can reach the program through this one.

![The same sheet on a phone](docs/screenshots/sheet-phone.png)

## What you need

- Orberad, interface 1.12 or newer (below 2). No other plugin.
- A program that speaks [the contract](docs/contract.md). `describe` and `ask` are enough to be useful. None
  comes with this plugin; [section 11](docs/contract.md#11-a-minimal-program) is a complete one in twenty lines.
- Optional: `fzf` (completion in the `orberad ask` prompt) and `less` (long answers).

## Install

1. Install [Orberad](https://github.com/Vasissualiyp/orberad) and check it with `orberad doctor`.
2. Add the plugin. It shows what it declares and asks before it installs:

   ```
   orberad plugin add https://github.com/Vasissualiyp/orberad-command-bridge
   ```

3. Name your program in `~/.config/orberad/config.toml`:

   ```toml
   [plugins.command-bridge]
   command = ["my-assistant"]
   ```

4. If the web server runs, `orberad web restart`.
5. See that it works: `orberad command-bridge check` tries the program and says what is wrong.

**From a checkout** instead of step 2:

```toml
[plugins]
paths = ["~/src/orberad-command-bridge"]
```

**Update, switch off, remove** (restart the web server after each):

```
orberad plugin update command-bridge
orberad plugin disable command-bridge     # back on: orberad plugin enable command-bridge
orberad plugin remove command-bridge      # --purge also deletes its state and settings
```

## Use it

### In the terminal

```
orberad ask what is on today          # answers, streamed on a terminal
orberad ask                           # a prompt with completion (fzf when installed)
git log -5 | orberad ask -            # the text from stdin
orberad ask /new                      # forget the conversation
orberad ask --new ...                 # one message in a fresh conversation
orberad ask --agent box1/claude-0a1b why is this stuck    # with a digest of that agent
orberad ask --to coder fix the build  # hand work over, when the program offers `submit`
orberad ask --status [ID]             # what was handed over
```

Also `--json`, `--no-stream` and `--hold` (wait for Enter before closing). Exit codes: 0 done, 1 the program failed,
2 wrong usage or nothing configured, 3 refused or not offered, 4 not found, 5 busy, 130 interrupted.

```
orberad command-bridge check [--ask]  # try the program and say what is wrong
orberad command-bridge call VERB '{"param": 1}' [--write] [--dry-run] [--ttl S] [--timeout S] [-o FILE | --upload FILE]
orberad command-bridge forget         # drop cached answers and remembered conversations
```

`orberad doctor` shows one line for the connected program.

Shorter ways to type it, for your own shell and tmux configuration:

```sh
alias ask='orberad ask'                        # bash, zsh
abbr -a ask orberad ask                        # fish
bind-key a display-popup -E "orberad ask --hold"   # tmux.conf
```

### On the web

When a program with `ask` is connected, an owner device gets:

- the palette word `ask` ("Ask the assistant"), which opens a sheet with what you typed after it, not sent yet. On a
  phone the palette is under More, then Commands (Orberad with interface 1.13 or later);
- "Ask about this agent" in the menu of an agent. The server attaches a digest of the agent; the browser never
  receives it.

The sheet sends with its button or Ctrl+Enter (Cmd+Enter), and a follow-up continues the same conversation. Closing
it does not stop a question under way; its answer is dropped. The web has a conversation of its own, apart from the
terminal's. Viewer devices get none of this, `web = false` turns it off, and with nothing configured there is no
entry and no banner.

## Settings

All under `[plugins.command-bridge]`. "File" means the config files only: the web's saved settings are ignored
for it.

| Name                | Default               | Meaning                                           |
| ------------------- | --------------------- | ------------------------------------------------- |
| `command`           | `[]` (not configured) | argv prefix of your program. File                 |
| `env`               | `{}`                  | extra variables for the program. File             |
| `env_pass`          | `[]`                  | names of Orberad's variables passed through. File |
| `allow_agents`      | `false`               | let agents use the program. File                  |
| `web`               | `true`                | the web entries and routes. File                  |
| `max_procs`         | `4`                   | runs at once, 1 to 16                             |
| `max_download_mb`   | `50`                  | largest download, 1 to 1024                       |
| `max_upload_mb`     | `50`                  | largest upload, 1 to 1024                         |
| `timeouts.describe` | `10`                  | seconds, 1 to 3600, like all timeouts             |
| `timeouts.complete` | `3`                   | completion                                        |
| `timeouts.read`     | `8`                   | calls that only read                              |
| `timeouts.write`    | `20`                  | calls that change something                       |
| `timeouts.ask`      | `900`                 | one question                                      |
| `timeouts.file`     | `60`                  | file transfers                                    |

`command` runs a program with your rights, so a signed-in web page must not be able to set it; `env` and
`allow_agents` change who sees your data. The settings page shows `allow_agents` and `web` read-only and lets you
change the numbers; they count from the next start. It does not show `command`, `env` and `env_pass`: every
signed-in device, viewers too, can read that page, and a command can name a machine or hold a private argument.

A program on another machine works through the prefix, for example `command = ["ssh", "box2", "my-assistant"]`:
the only argument added is the verb, so nothing needs quoting and no text shows in the process list.

The program gets a reduced environment: `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_*`, `TZ`, `TMPDIR`,
`XDG_RUNTIME_DIR`, `SSH_AUTH_SOCK`, the names in `env_pass`, and `env`. Its own secrets belong in its own
configuration.

## Privacy and security

- **Agents.** An assistant's answer can hold your calendar, mail, documents and tasks. Inside an agent it would land in
  a transcript that goes to a model provider and may be read by other agents, and an agent that read a hostile page
  could be steered to ask for exactly that. So agents are refused unless you set `allow_agents = true`: `orberad ask`,
  `orberad command-bridge call` and `check --ask` end with exit 3, and the completion rows stay empty.
- **The web.** The routes are for owner devices; sending needs a click or a key. The browser gets the reply, actions,
  pending work and warnings of an answer, nothing else the program adds, and never the digest of an agent.
- **The process.** No shell; the argv is your prefix plus a checked verb; the request goes over stdin. On a time-out or
  cancellation the whole process group is ended. At most `max_procs` run at once; output is capped.
- **Cache.** Answers that a plugin asks to keep are stored in `<cache>/plugins/command-bridge/` (directory 0700, files
  0600). It holds personal data: a change of `command` drops it, and writes drop the areas they change.
- **Records.** `<state>/plugins/command-bridge/` holds the ids of remembered conversations and an audit log with verb,
  caller, duration, outcome and sizes. Never parameters, texts or answers.

## Limits and what is not verified

- Tested with a stand-in program only. No real assistant was connected.
- The web pictures are from a browser at desktop and phone size, over made-up data; no real phone was used.

## For other plugins

The service `command-bridge.client`, version 1.1: [docs/for-plugins.md](docs/for-plugins.md). Never start the
program yourself.

## Development

Python 3.11 or newer and a checkout of orberad. The plugin itself is not installed: the tests
load it from this directory.

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e "../orberad[dev]"   # pytest, Playwright, ruff
playwright install chromium                    # for the browser tests

python -m pytest -q -m "not e2e"
python -m pytest -q tests/e2e                  # the browser tests; ORBERAD_SHOTS=DIR keeps the pictures
ruff format --check . && ruff check .
orberad plugin check .
```

## Licence

AGPL-3.0-or-later. See [LICENSE](LICENSE).

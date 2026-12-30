# The command-bridge contract, version 1

This document describes how Orberad talks to an external program: your own assistant, a script, or a small wrapper
around services you already run. Orberad never links to that program; it starts it as a process, writes one JSON
request to its stdin and reads one JSON answer from its stdout. Anything that can do that can be connected.

A program that answers only `describe` and `ask` is already useful: it gives you `orberad ask` in the terminal and the
"Ask the assistant" palette entry in the web interface. Everything else is optional.

Contents: 1 the process · 2 the request · 3 the answer · 4 errors and exit codes · 5 streaming · 6 files · 7 limits and
time-outs · 8 the verbs of the contract (describe, ask, complete, submit, status) · 9 areas: conventions for everything
else · 10 versioning · 11 a minimal program · 12 for plugin authors: the Python service · 13 testing helpers.

The words MUST, SHOULD and MAY are used in their usual sense.

---

## 1. The process

The owner sets an argv prefix in Orberad's config file, and nothing else:

```toml
[plugins.command-bridge]
command = ["my-assistant"]               # default: [] (not configured: nothing is ever run)
# command = ["ssh", "box2", "my-assistant"]   # a program on another machine works the same way
```

One call is one process:

```
<command...> <verb>
```

- `<verb>` matches `^[a-z][a-z0-9.-]*$` (at most 64 characters) and is the ONLY argument Orberad adds. No free text,
  id or path is ever put on the command line, so a prefix such as `["ssh", "box2", "my-assistant"]` needs no quoting
  and nothing private shows in the process list.
- The request is one JSON object on the first line of stdin (section 2), always, even when it is `{}`.
- The answer is on stdout (section 3). stderr is free diagnostic text: Orberad keeps at most its last 64 KiB, redacts it,
  and uses it only for an error message when stdout holds no answer.
- The working directory is not specified; do not rely on it. The environment is reduced (section 7.3).
- Orberad starts the program in its own process group and, on a time-out or cancellation, ends the whole group
  (SIGTERM, then SIGKILL after 2 seconds). A program that starts background work it wants to survive MUST detach it
  itself (see `submit`, section 8.4).

## 2. The request

The first line of stdin, UTF-8 JSON, terminated by `\n`:

```json
{
  "v": 1,
  "verb": "tasks.list",
  "id": "9f2c4e1a7b3d4c55",
  "params": { "limit": 50 },
  "write": false,
  "deadline_s": 8.0,
  "client": { "name": "orberad", "version": "1.0", "tz": "Europe/Paris", "lang": "en" }
}
```

| Key          | Type   | Meaning                                                                                                                                                                                          |
| ------------ | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `v`          | int    | contract major version, `1`                                                                                                                                                                      |
| `verb`       | str    | the same verb as the argument; a program MAY ignore it                                                                                                                                           |
| `id`         | str    | request id, 16 lowercase hex characters, unique per call. A program SHOULD remember the ids of write calls for 10 minutes and answer a repeated id with the first answer instead of acting twice |
| `params`     | object | the verb's parameters; `{}` when it has none                                                                                                                                                     |
| `write`      | bool   | `true` when the caller intends to change something (9.3)                                                                                                                                         |
| `dry_run`    | bool   | optional; only with `write`: describe what would change, change nothing (9.3)                                                                                                                    |
| `if_rev`     | str    | optional; only with `write`: act only if the object is still at this revision (9.5)                                                                                                              |
| `stream`     | bool   | optional; the caller accepts a streamed answer (section 5)                                                                                                                                       |
| `bytes`      | int    | optional; an upload follows this line (section 6)                                                                                                                                                |
| `deadline_s` | float  | seconds after which Orberad will end the process; a program SHOULD give up a little earlier and answer with an error                                                                             |
| `client`     | object | who calls: `name`, `version`, `tz` (IANA zone of the person), `lang` (BCP 47)                                                                                                                    |

`client.name` is `orberad`; `client.version` is the version of the command-bridge plugin (for example `0.2.0`).
`client.tz` is `TZ`, else the zone behind `/etc/localtime`, else `UTC`. `client.lang` is `LANG` before the `.`, with
`_` written `-`; it is `en` when `LANG` is `C`, `POSIX` or unset.

A program MUST ignore keys it does not know. Further lines of stdin exist only for uploads (section 6); otherwise stdin
is closed after the request line.

## 3. The answer

Unless the answer is a download (section 6), the **last line of stdout** is the answer envelope, one JSON object:

```json
{ "ok": true, "v": 1, "as_of": "2030-01-01T12:00:00+00:00", "tasks": [], "next": null }
```

- `ok` is required. `true` means the call succeeded; `false` means it did not (section 4).
- Every other key is the verb's data, at the top level of the envelope, beside the reserved keys below.
- Lines before the last are ignored, except stream events (section 5). A program SHOULD print nothing else on stdout.
- An empty stdout, or a last line that is not a JSON object with `ok`, is an error of kind `upstream` ("no answer").

Reserved keys of the envelope (an area MUST NOT use them for anything else):

| Key                               | Type                | Meaning                                                                                            |
| --------------------------------- | ------------------- | -------------------------------------------------------------------------------------------------- |
| `ok`                              | bool                | success                                                                                            |
| `v`                               | int                 | contract major version of the answer; missing counts as `1`                                        |
| `kind`, `error`                   | str                 | the error, when `ok` is false (section 4)                                                          |
| `as_of`                           | ISO time            | when the data was true at its source (9.4)                                                         |
| `stale`                           | object              | `{"since": ISO time, "error": kind}`: the data is older than asked because the source failed (9.4) |
| `next`, `total`, `truncated`      | str/null, int, bool | paging (9.6)                                                                                       |
| `rev`, `current_rev`              | str                 | revisions (9.5)                                                                                    |
| `dry_run`, `preview`              | bool, str           | the answer to a dry run (9.3)                                                                      |
| `invalidates`                     | array of str        | areas whose cached answers are now out of date (9.7)                                               |
| `bytes`, `name`, `mime`, `sha256` | int, str, str, str  | a download (section 6)                                                                             |
| `retry_after`                     | int                 | seconds; with kind `lock` or `upstream`, when trying again makes sense                             |
| `warnings`                        | array of str        | short texts worth showing, each at most 300 characters                                             |

## 4. Errors and exit codes

An error answer:

```json
{ "ok": false, "kind": "not_found", "error": "no task 412" }
```

`error` is one line for a person, at most 300 characters, without secrets. `kind` is one of:

| Kind          | Exit code | Meaning                                                                       |
| ------------- | --------- | ----------------------------------------------------------------------------- |
| `usage`       | 2         | the request is malformed or a parameter is wrong                              |
| `upstream`    | 3         | a service behind the program failed or timed out; trying again later may work |
| `not_found`   | 4         | the object does not exist                                                     |
| `lock`        | 5         | the object is locked or changed since `if_rev` (9.5); reread and retry        |
| `forbidden`   | 6         | the program refuses this caller or this action                                |
| `unsupported` | 7         | the program does not offer this verb (or this parameter)                      |

Exit code 0 means success (also when serving stale data, 9.4). How Orberad reads a finished process:

1. A valid envelope with `ok: true` and exit 0: success.
2. A valid envelope with `ok: false`: an error of its `kind` when that is one of the six above, else of the kind of the
   exit code, else `upstream`.
3. No valid envelope: the kind of the exit code; any other non-zero code is `upstream`. A program that could not be
   started at all (not found, not executable, exit 126 or 127) is `unavailable`; with an ssh prefix exit 255 is
   `unavailable` too.
4. `ok: true` with a non-zero exit code: the kind of the exit code.

Two more kinds exist only inside Orberad and are never sent by a program: `unavailable` (the program cannot be run,
does not answer `describe`, speaks another major version, or no process slot became free in time) and
`not_configured` (no `command` is set). A call that starts and then times out is `upstream` (7.2).

**Unsupported is a clean answer, not a failure.** Orberad calls only verbs that `describe` lists; a verb that is not
listed is refused inside Orberad with `unsupported` without starting a process. A program that receives a verb it does
not know MUST answer `{"ok": false, "kind": "unsupported", "error": "..."}` with exit code 7. Orberad shows
"not offered by your assistant", never an error banner, and keeps working.

## 5. Streaming

A verb whose `describe` entry has `"stream": true` MAY answer in parts when the request has `"stream": true`. Then
stdout is a sequence of lines, each one JSON object, flushed as they happen; every line but the last is an **event**
(it has `event` and no `ok`), the last line is the envelope as in section 3:

```json
{"event": "progress", "text": "searching the calendar"}
{"event": "delta", "text": "You have two meetings "}
{"event": "delta", "text": "tomorrow morning."}
{"event": "action", "action": {"name": "cal.list", "status": "ok", "ms": 140}}
{"ok": true, "conversation": "c-20300101-01", "reply": "You have two meetings tomorrow morning."}
```

| Event      | Fields                      | Meaning                                                                     |
| ---------- | --------------------------- | --------------------------------------------------------------------------- |
| `progress` | `text`                      | what the program is doing now; shown as a status line, replaced by the next |
| `delta`    | `text`                      | the next piece of the answer text, in order                                 |
| `action`   | `action` (as in `ask`, 8.2) | an action done                                                              |
| `ping`     |                             | nothing; keeps a remote link alive                                          |

The envelope MUST repeat the whole answer (for `ask`, the full `reply`): a caller that ignores events loses nothing.
Unknown events are ignored. A program that never streams just prints the envelope; that is always valid.

## 6. Files

No path of either machine ever crosses the contract: files travel as bytes on stdin and stdout.

**Download.** A verb whose `describe` entry has `"output": "bytes"`. The envelope is the **first** line of stdout, with
`"bytes": n`, followed by exactly `n` raw bytes, then end of output:

```
{"ok": true, "bytes": 18342, "name": "invoice.pdf", "mime": "application/pdf", "sha256": "…"}\n
<18342 raw bytes>
```

`name` is a display file name (Orberad makes it safe before using it); `mime` and `sha256` are optional but SHOULD be
sent. An error is an ordinary error envelope on the first (and only) line. Fewer than `n` bytes, or more output after
them, is an `upstream` error and the bytes are discarded. Orberad refuses a download larger than the limit the
caller set (7.1) without reading it to the end.

**Upload.** A verb whose `describe` entry has `"input": "bytes"`. The request line carries `"bytes": n` and, in
`params`, at least `name` and `mime`; exactly `n` raw bytes follow the request line on stdin, then stdin is closed.
The answer is an ordinary envelope on the last line.

## 7. Limits, time-outs and environment

### 7.1 Sizes

| What                                     | Limit                                                                                      |
| ---------------------------------------- | ------------------------------------------------------------------------------------------ |
| request line                             | 1 MiB                                                                                      |
| stdout of an ordinary or streamed answer | 4 MiB in total; one line at most 1 MiB                                                     |
| a download                               | the caller's `max_bytes`; never more than `max_download_mb` of the config (default 50 MiB) |
| an upload                                | `max_upload_mb` of the config (default 50 MiB)                                             |
| stderr                                   | the last 64 KiB are kept                                                                   |
| `error`, each warning, `preview`         | 300, 300, 4000 characters                                                                  |

Output beyond a limit ends the process group; the call fails with `upstream` ("answer too large").

### 7.2 Time-outs

Each call has a time-out, sent as `deadline_s`. Defaults (seconds), changeable in `[plugins.command-bridge.timeouts]`:

| Class      | Verbs                                              | Default |
| ---------- | -------------------------------------------------- | ------- |
| `describe` | `describe`                                         | 10      |
| `complete` | `complete`                                         | 3       |
| `read`     | area verbs called without `write`                  | 8       |
| `write`    | area verbs called with `write`, `submit`, `status` | 20      |
| `ask`      | `ask`                                              | 900     |
| `file`     | downloads and uploads                              | 60      |

A plugin MAY pass a shorter or longer time-out for one call (12.2). On a time-out Orberad ends the process group and
the call fails with `upstream` ("timed out after N s").

### 7.3 Environment of the program

The program does not inherit Orberad's environment. It gets only `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_*`,
`TZ`, `TMPDIR`, `XDG_RUNTIME_DIR`, `SSH_AUTH_SOCK` (when set), the names listed in `env_pass`, and the table `env` of
the config. Secrets your program needs belong in its own configuration, not in Orberad's.

## 8. The verbs of the contract

Verbs without a dot belong to the contract itself. `describe` is required; everything else is optional.

### 8.1 `describe`

Request `params`: `{}`. Answer:

```json
{
  "ok": true,
  "v": 1,
  "contract": "1.0",
  "program": { "name": "my-assistant", "version": "2.3.0" },
  "verbs": {
    "ask": { "stream": true },
    "complete": {},
    "submit": {},
    "status": {},
    "tasks.list": { "ttl": 60 },
    "tasks.add": { "write": true },
    "docs.file": { "output": "bytes" },
    "docs.upload": { "write": true, "input": "bytes" }
  },
  "areas": { "tasks": "1.0", "docs": "1.0" },
  "completion": {
    "commands": [
      { "name": "new", "summary": "start a new conversation", "aliases": [], "args": null },
      { "name": "remind", "summary": "set a reminder", "aliases": ["r"], "args": "lists" }
    ],
    "lists": {
      "lists": [
        { "name": "home", "desc": "household" },
        { "name": "work", "desc": "" }
      ]
    }
  },
  "targets": [
    { "id": "coder", "label": "a coding agent" },
    { "id": "default", "label": "the assistant itself" }
  ],
  "limits": { "ask_s": 600 }
}
```

| Key          | Meaning                                                                                                                                                                                                                                          |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `contract`   | `"MAJOR.MINOR"` of this document the program implements; the major MUST be `1`                                                                                                                                                                   |
| `program`    | name and version, shown in `orberad command-bridge check`                                                                                                                                                                                        |
| `verbs`      | every verb offered, `describe` itself optional. Per verb, all optional: `write` (it changes something, 9.3), `stream` (5), `output: "bytes"` / `input: "bytes"` (6), `ttl` (seconds a caller may cache its answer, a hint), `summary` (one line). Other switches are an area's own, see below |
| `areas`      | area name → version of that area's shapes (9.1), as documented by the plugin that owns the area                                                                                                                                                  |
| `completion` | what the interactive prompt completes without calling the program (8.3); dropped when nested deeper than 8 levels                                                                                                                                                                          |
| `targets`    | where `submit` can hand work over (8.4)                                                                                                                                                                                                          |
| `limits`     | optional hints: `ask_s` (a time-out the program prefers for `ask`, used when it is below the configured one)                                                                                                                                     |

A verb's entry may also carry switches that belong to its area (for example `"original": true` on a file verb, when
the area's plugin documents it). Orberad keeps such a key for the plugin when the value is `true` or `false` and the
name matches `[a-z_]{1,40}`: at most 16 per verb, the first ones in the entry. Anything else is dropped. The keys of
the table above keep their own meaning and are not switches.

Orberad calls `describe` once and caches the answer (10 minutes after success, 1 minute after a failure; the owner can
refresh it). `describe` MUST be fast (well under a second) and MUST NOT need the network if it can avoid it.

### 8.2 `ask`

A message to the assistant, inside a conversation.

```json
{
  "text": "what is on my calendar tomorrow?",
  "conversation": "c-20300101-01",
  "new": false,
  "context": [
    {
      "kind": "agent",
      "label": "box1/claude-0a1b2c3d4e5f",
      "text": "task: fix the login form\nattention: waiting for review\nlast output: …"
    }
  ],
  "detach": false,
  "source": "cli"
}
```

| Param          | Meaning                                                                                                                                                                                                                                                                                      |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `text`         | the message, 1 to 20000 characters                                                                                                                                                                                                                                                           |
| `conversation` | continue this conversation; `null` or missing: the program's current or a new one, its choice                                                                                                                                                                                                |
| `new`          | `true`: start a new conversation (ignores `conversation`)                                                                                                                                                                                                                                    |
| `context`      | material the person attached, appended to the message for the assistant. Each item: `kind` (`agent`, `text`, `ref`), `label` (one line), `text` (at most 20000 characters). The program SHOULD give it to the model but SHOULD NOT show it as part of the person's message in any transcript |
| `detach`       | `true`: accept the message and return at once; the answer arrives in the conversation later                                                                                                                                                                                                  |
| `source`       | where the person typed it: `cli`, `tui`, `web`, or `plugin:<id>` for a message a plugin sends on the person's behalf                                                                                                                                                                         |

Answer:

```json
{
  "ok": true,
  "conversation": "c-20300101-01",
  "turn": "t-17",
  "reply": "Two meetings: 09:00 design review, 11:30 call with the bank.",
  "actions": [{ "name": "cal.list", "status": "ok", "ms": 140, "text": "" }],
  "pending": [{ "id": "j-42", "label": "drafting the summary" }],
  "invalidates": ["cal"]
}
```

| Key            | Meaning                                                                                                                                                                                 |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `conversation` | the conversation used; Orberad remembers it for the next `ask` from the same place                                                                                                      |
| `turn`         | optional id of the answer turn inside the conversation                                                                                                                                  |
| `reply`        | the answer text (plain text or Markdown), at most 100000 characters                                                                                                                     |
| `actions`      | things the assistant did while answering: `name` (free text, e.g. a tool or an `<area>.<verb>`), `status` (`ok`, `error`, `skipped`), `ms` (int, optional), `text` (one line, optional) |
| `pending`      | work that continues in the background: `id`, `label`. Its result comes in the conversation; if the program also supports `status`, the ids are `status` ids                             |
| `invalidates`  | areas changed by the actions (9.7)                                                                                                                                                      |

With `detach: true` the answer is `{"ok": true, "accepted": true, "conversation": "…", "turn": "…"}` and nothing else
is required. Asking for a new conversation is `{"text": "...", "new": true}`; there is no separate verb.

### 8.3 `complete`

Live completion of the interactive prompt. Optional: without it, Orberad completes from `describe.completion`.

Request `{"text": "/remind wo", "cursor": 10}`; answer `{"ok": true, "items": [{"insert": "/remind work ", "label":
"work", "desc": ""}]}` with at most 200 items, best first. `insert` replaces the whole text before the cursor.

Completion from `describe.completion`, done by Orberad: when the text before the cursor has one word that is empty or
starts with `/`, candidates are `/<name>` of every command and `/<alias>` of every alias. When the first word is a
command whose `args` names a list in `lists`, candidates for the last word are that list's `name`s. The last word is
ranked against candidates: exact match, then prefix, then a prefix of a part split at `- _ / . :` or space, then
subsequence; ties by shorter name. `args` MAY also be an object mapping a sub-command (the second word) to a list name,
with key `""` for the default.

### 8.4 `submit` and `status`

Hand a piece of work over without waiting for it, and look at it later.

`submit` request: `{"text": "...", "target": "coder", "context": [...], "source": "cli"}`. `target` is an `id` from
`describe.targets` (missing: the first target). Answer `{"ok": true, "id": "j-42", "accepted": true}`. The program MUST
detach the work from its own process before answering (Orberad ends the process group when the answer is read).

`status` request: `{"id": "j-42"}` for one job, or `{}` for the most recent ones (at most 20, newest first). Answer:

```json
{
  "ok": true,
  "jobs": [
    {
      "id": "j-42",
      "target": "coder",
      "state": "running",
      "label": "fix the login form",
      "started": "2030-01-01T12:00:00+00:00",
      "ended": null,
      "exit": null,
      "summary": ""
    }
  ]
}
```

`state` is `queued`, `running`, `done`, `failed` or `cancelled`; `summary` at most 300 characters; `exit` an int or
null. An unknown id is `not_found`.

## 9. Areas: everything else

Tasks, calendars, documents, schedules, conversations, projects and the like are **areas**. The contract does not fix
their shapes: each area is documented by the Orberad plugin that uses it (in that plugin's README, under "Bridge
area"), so the shapes of `tasks.*` are written once, where they are used. This section fixes what every area shares.

### 9.1 Names and ownership

- An area verb is `<area>.<verb>`; `<area>` and `<verb>` each match `^[a-z][a-z0-9-]{0,30}$`. Example: `tasks.list`,
  `cal.show`, `docs.file`.
- Verbs without a dot are reserved for this contract. An area MUST NOT redefine them: a plugin that sends a message
  to the assistant uses `ask`, one that hands work over uses `submit`.
- One area has one owning plugin; its README is the reference, with a version `MAJOR.MINOR` per area. A program lists
  the areas it implements and their versions in `describe.areas`.
- Common verb names, when they fit: `list`, `show`, `add`, `edit`, `delete`, `done`, `comment`, `file`, `upload`,
  `sync`, `set`. Parameters of one object are `{"id": "..."}`; ids are strings (programs that use integers send them as
  strings).

Areas documented by Orberad plugins at the time of writing (check each README):

| Area                  | Documented by               |
| --------------------- | --------------------------- |
| `tasks`, `cal`        | the planner plugin          |
| `docs`                | the documents plugin        |
| `schedules`, `switch` | the schedules plugin        |
| `conv`                | the assistant-chat plugin   |
| `apps`                | the job-applications plugin |
| `notes`               | the voice-notes plugin      |
| `projects`            | the quickchat plugin        |

### 9.2 Answers

Area data sits at the top level of the envelope (section 3) under keys the area chooses: a list under a plural noun
(`"tasks": [...]`), one object under the singular (`"task": {...}`). Every object that can change carries `id` and,
where the source has one, `rev` (9.5) and `updated` (ISO time).

### 9.3 Writes and confirmation

- A verb that changes anything has `"write": true` in `describe.verbs`. Orberad sends `"write": true` in every call
  to such a verb and in no other call. A program MUST refuse (`usage`) a call to a write verb whose request lacks
  `"write": true`: a read can then never change anything by mistake.
- Orberad never retries a write by itself. A write's request `id` lets a program recognise a repeat (section 2).
- `"dry_run": true` asks what would change: the program changes nothing and answers `{"ok": true, "dry_run": true,
"preview": "Delete event 'Dentist' on 2030-01-03"}`. A program that cannot preview answers `unsupported`.
- Confirmation by the person is Orberad's job: a plugin that offers a destructive action asks the person before it
  sends the write (and MAY show a dry-run preview). A program SHOULD NOT ask for confirmation through extra round
  trips; when it must refuse because a person has to confirm something in the program's own interface, it answers
  `forbidden` with an `error` saying where.
- The answer of a write returns the changed object (with its new `rev`) when there is one, and `invalidates` when it
  changed other areas.

### 9.4 Freshness and staleness

- `as_of` (ISO time) says when the data was true at its source. A program that answers from its own cache SHOULD send
  it.
- When the source fails and the program serves older data instead, it answers `ok: true`, exit 0, with
  `"stale": {"since": "<ISO time of that data>", "error": "upstream"}`.
- Orberad does the same with its own cache (12.3): its stale answers carry the same `stale` object. A caller treats a
  stale answer as valid data with a visible "out of date since ..." note.

### 9.5 Revisions and concurrent edits

- `rev` is an opaque string that changes whenever the object changes (a counter, an etag, a modification time).
- A write MAY carry `"if_rev": "<rev>"` at the top level of the request. If the object's revision differs, the program
  changes nothing and answers `{"ok": false, "kind": "lock", "error": "changed elsewhere", "current_rev": "<rev>"}`,
  exit 5. The same kind serves an object locked by someone else (`retry_after` when known).
- A program without revisions ignores `if_rev`, and says so in its area documentation.

### 9.6 Paging

- Parameters `limit` (int) and `cursor` (opaque string from a previous answer) in `params`.
- The answer has `next`: the cursor of the following page, or `null` at the end; `truncated: true` when the program
  stopped early for its own reasons without a cursor; `total` when known.
- A program MAY ignore `limit` above its own maximum; it MUST then set `next` or `truncated`.

### 9.7 Invalidation

Any answer (of `ask` most of all) MAY carry `"invalidates": ["tasks", "cal"]`: areas whose cached answers are now out of
date. Orberad drops its cache of those areas. A write also drops the cache of its own area without being told.

### 9.8 Times, text and references

- Times: ISO-8601 with an offset, `2030-01-01T12:00:00+00:00`; a day without time (all-day events, due dates without
  time) is `YYYY-MM-DD`; durations are seconds (number); time zones are IANA names (`Europe/Paris`). The person's zone
  is `client.tz` of the request.
- Text is UTF-8 plain text unless a key says `_html` or `_md` at the end of its name. Orberad never renders HTML from
  a program as HTML.
- A reference to an object of an area, inside free text, is `@<area>:<id>` (for example `@tasks:412`), where `<id>`
  matches `[A-Za-z0-9_.-]{1,64}`.

## 10. Versioning

- `v` in requests and envelopes is the major version, `1`. `describe.contract` is `"1.MINOR"`.
- Minor versions only add: new optional keys, verbs, events, kinds of context items. Both sides ignore what they do
  not know. A new error kind is mapped by the reader to the kind of the exit code.
- A program whose `describe.contract` has a major other than `1`, or whose `describe` is not a valid answer, is
  `unavailable` ("speaks contract 2, this Orberad speaks 1"); no other verb is called.
- Area shapes are versioned separately (9.1).

## 11. A minimal program

```python
#!/usr/bin/env python3
"""The smallest useful program: describe and ask."""
import json
import sys

verb = sys.argv[-1]
request = json.loads(sys.stdin.readline() or "{}")
params = request.get("params") or {}

if verb == "describe":
    answer = {"ok": True, "v": 1, "contract": "1.0", "program": {"name": "echo", "version": "1"},
              "verbs": {"ask": {}}}
elif verb == "ask":
    answer = {"ok": True, "conversation": params.get("conversation") or "c-1",
              "reply": "You said: " + params.get("text", "")}
else:
    answer = {"ok": False, "kind": "unsupported", "error": "unknown verb " + verb}

print(json.dumps(answer))
sys.exit(0 if answer["ok"] else 7)
```

`orberad command-bridge check` runs `describe`, a test `ask` only when you add `--ask`, and explains what it finds.

---

## 12. For plugin authors: the service `command-bridge.client` 1.1

Plugins never start the program themselves. The command-bridge plugin provides one service, version `1.1`, which runs
every call, caches, limits and audits.

### 12.1 Declaring the dependency

A plugin that cannot work without it:

```python
class Contributor:
    id = "planner"
    owner = "planner"
    requires = ("command-bridge",)
    optional = ()

    def register(self, api):
        api.on_ready(self._ready)

    def _ready(self, booted):
        self.bridge = booted.services.require("command-bridge.client", ">=1,<2")
```

and in `plugin.toml`: `[requires] command-bridge = ">=0.1"` (`">=0.2"` when it needs service 1.1). A plugin that only uses it when present puts
`"command-bridge"` in `optional` (and `[optional]` of `plugin.toml`) and uses
`booted.services.get("command-bridge.client", ">=1,<2")`, which is `None` when the plugin is absent or disabled.
(`services.get` and `require` work only after boot, hence `on_ready`.)

**Bridge answers and agents.** A consumer MUST NOT hand bridge answers to agents (MCP tools, messages to agents) unless
a setting of its own, read from the config file, allows it: an answer can hold the person's calendar, mail or
documents, and what an agent reads goes into its transcript. command-bridge's own surfaces follow its `allow_agents`.
An explicit act of the person (a click or key on an owner device, a command typed outside any agent) may hand one named
object to an agent without that setting; only that object, never the list around it. The same act by an agent does not
count: a reference inside a message that an agent sends hands nothing over.

**Not configured.** The service is always provided, also when no `command` is set. Then `status()["configured"]` is
false, `available()` is false, and every call raises `Error` with kind `not_configured` before any process starts. A
consumer SHOULD then hide what depends on the bridge, or show one quiet hint: "Connect an assistant: set
`[plugins.command-bridge] command` in the config file". It MUST NOT show an error banner for `not_configured` or
`unsupported`.

### 12.2 Interface

```python
# orberad_command_bridge.client  (the object provided as "command-bridge.client")

KINDS = ("upstream", "not_found", "usage", "lock", "forbidden", "unavailable", "not_configured", "unsupported")


class Error(Exception):
    kind: str            # one of KINDS
    message: str         # one line for people, redacted, at most 300 characters
    stale: dict | None   # always None on a raised error (stale answers are returned, not raised)
    current_rev: str | None   # with kind "lock" when the program sent it
    retry_after: int | None

    def __init__(self, kind: str, message: str = "", *, stale: dict | None = None,
                 current_rev: str | None = None, retry_after: int | None = None) -> None: ...

    def to_dict(self) -> dict: ...   # {"kind", "error", "current_rev"?, "retry_after"?}, for an answer to a browser


class Cancelled(Error):
    """The caller cancelled the call. kind is "unavailable", message "cancelled"."""


class Client:
    Error = Error
    Cancelled = Cancelled

    def call(self, verb: str, params: dict | None = None, *, ttl: float | None = None, key: str | None = None,
             write: bool = False, invalidate: Sequence[str] = (), timeout: float | None = None,
             stale_max: float | None = None, dry_run: bool = False, if_rev: str | None = None,
             context_source: str = "", cancel: threading.Event | None = None) -> dict: ...

    def stream(self, verb: str, params: dict | None = None, *, timeout: float | None = None,
               cancel: threading.Event | None = None,
               context_source: str = "") -> Iterator[dict]: ...

    def fetch(self, verb: str, params: dict | None, *, out: BinaryIO | Path, max_bytes: int,
              timeout: float | None = None, cancel: threading.Event | None = None,
              context_source: str = "") -> dict: ...

    def push(self, verb: str, params: dict | None, path: Path, *, write: bool = True,
             invalidate: Sequence[str] = (), timeout: float | None = None,
             cancel: threading.Event | None = None, context_source: str = "") -> dict: ...

    def invalidate(self, area: str | None = None) -> None: ...
    def cached(self, prefix: str) -> list[tuple[str, dict]]: ...
    def available(self, area: str | None = None) -> bool: ...
    def supports(self, verb: str) -> bool: ...
    def describe(self, *, refresh: bool = False) -> dict: ...
    def status(self) -> dict: ...
```

The object is thread safe: every method may be called from any thread at the same time.

**`call(verb, params=None, *, ttl=None, key=None, write=False, invalidate=(), timeout=None, ...) -> dict`**: runs one
verb and returns the envelope (a dict with `ok: True`), or raises `Error`.

- `params=None` sends `{}`. Free text belongs in `params`, never in the verb.
- `ttl` (seconds): `None` or `0` means no caching: the program always runs and nothing is stored. With `ttl > 0` the
  answer is cached under `key`; a cached answer younger than `ttl` is returned without a process.
- `key`: default `verb + " " + canonical JSON of params` (`json.dumps(params, sort_keys=True, separators=(",", ":"),
ensure_ascii=False)`). The key's area is the part of `verb` before the first dot (`""` for contract verbs).
- **Single flight**: concurrent calls with the same key share one process; the others wait for its answer.
- **Stale**: when a refresh of a cached key fails with any kind except `forbidden`, `not_found`, `usage` and
  `unsupported`, and an older good answer exists that is not older than `stale_max` seconds (`None` = no limit), that
  answer is returned with `"stale": {"since": <ISO time of that answer>, "error": <kind>}` added. Otherwise the error
  is raised.
- A verb that `describe` marks `write` and that is called without `write=True` (or the other way round) raises
  `Error("usage")` without a process. `ask` and `submit` are not marked: they take no `write`.
- `write=True` marks the request as a write (9.3); it is never cached, never retried, and after it returns or fails
  the cache of the verb's area and of every area in `invalidate` is dropped, as well as every area the answer names
  in `invalidates`. `dry_run` and `if_rev` are passed through (9.3, 9.5); a dry run drops no cache.
- `timeout` overrides the class default of 7.2 for this call (clamped to 1..3600 seconds).
- `cancel`: when the event is set, the process group is ended and `Cancelled` is raised.
- `context_source`: free text recorded in the audit line (for example `"planner: agenda refresh"`).
- A verb that `describe` does not list raises `Error("unsupported")` without a process; `describe` itself is called
  first when its cached answer is missing (and its failure raises `unavailable`).

**`stream(verb, params=None, *, timeout=None, cancel=None) -> Iterator[dict]`**: sends `"stream": true` and yields every
event dict as it arrives, then the envelope as the last item (the only item with `ok`). Raises `Error` like `call`
(after the events seen so far). Closing the iterator early (`close()`, `break` out of a `for`) ends the process
group. A verb not marked `stream` in `describe` is run normally and yields only its envelope. Never cached.

**`fetch(verb, params, *, out, max_bytes, timeout=None, cancel=None, context_source="") -> dict`**: a download (section 6). Writes the bytes
to `out` (an open binary file, or a path written as a 0600 file through a temporary name and renamed only on
success) and returns the envelope (`bytes`, `name`, `mime`, ...). A declared `bytes` above `max_bytes` raises
`Error("upstream", "file too large")` without reading the bytes. `sha256`, when sent, is checked. `context_source` as in
`call` (from service 1.1).

**`push(verb, params, path, *, write=True, invalidate=(), timeout=None, cancel=None, context_source="") -> dict`**: an upload. Reads
`path` (a local file of the caller), sends its size as `bytes` and its content after the request line; `params`
SHOULD hold `name` and `mime`. Cache handling as `call(write=True)`. `context_source` as in `call` (from service 1.1).

**`invalidate(area=None)`**: drops the cached answers of one area (`""` for contract verbs), or of all areas.

**`cached(prefix) -> list[(key, answer)]`**: cached answers whose key starts with `prefix`, newest first, without a
process and whatever their age. Answers older than their `ttl` are returned too, with `stale` set.
Their `stale` is `{"since": <ISO time>, "error": "expired"}`; `expired` is the only `error` of a `stale` object that
is not an error kind.

**`available(area=None) -> bool`**: cheap and cached, never blocks longer than one `describe` call. True when a
command is configured, `describe` answered with contract major 1, and (with `area`) `describe.areas` lists it.

**`supports(verb) -> bool`**: `available()` and `verb` is listed in `describe.verbs`.

**`describe(refresh=False) -> dict`**: the cached `describe` answer (10 min after success, 1 min after failure);
raises `Error`.

**`status() -> dict`**: `{"configured": bool, "ok": bool, "areas": {"tasks": "1.0", ...}, "error": "" | "<kind>:
<message>", "program": {"name", "version"} | None, "checked": ISO time | None}`. Never runs a process itself: it
reports what the last `describe` said.
It also holds `"verbs": [verb, ...]` (the verbs `describe` listed) and `"targets": [{"id", "label"}, ...]`.

**What else to rely on.**

- When the program is down, so that `describe` itself fails, a `call` with a `ttl` still answers from the cache: a
  fresh answer as it is, an older one with `stale` (`error: "unavailable"`), within `stale_max`.
- Calls that wait for another with the same key share its failure as they share its answer. `cancel` also ends the
  wait.
- A read that overlaps a write of its area, in this process or another, is returned but not cached.
- `fetch` returns `name` already made safe for use as a file name. A download into an open file is written as it
  arrives: when `fetch` raises, discard what the file holds.
- What the program leaves running in its process group is ended once its answer has been read (8.4).

### 12.3 Cache

- In memory (at most 200 answers, least recently used dropped) and on disk under Orberad's cache directory,
  `plugins/command-bridge/` (0700), one file per key named by a hash of the key, mode 0600. The disk copy survives a restart
  and serves stale answers when the program is down.
- `invalidate`, writes and `invalidates` drop both copies. Changing `command` in the config drops the whole cache at
  the next start.
- The cache belongs to the one owner of the instance; nothing is shared between instances.

### 12.4 Limits the service applies

- At most `max_procs` (config, default 4) processes run at once; a call waits for a free slot within its time-out,
  then fails with `unavailable` ("busy").
- The sizes and time-outs of section 7, the environment of 7.3, process-group kill on time-out and cancel.
- Every process run is one audit line (verb, caller plugin, duration, outcome kind, bytes in and out; never params or
  answers). The service cannot tell which plugin calls it: the caller of the line is the call's `context_source`
  (`""` when not given), so pass one that names your plugin.

## 13. Testing helpers: `orberad_command_bridge.testing`

Plugins that use the bridge test against a fake program shipped with it; no real assistant is ever needed.

### 13.1 The fake program

`orberad_command_bridge.testing.FAKE_PROGRAM` is the path of a Python script; `fake_command() -> list[str]` returns
`[sys.executable, str(FAKE_PROGRAM)]`, to be used as `command`. It reads its behaviour from environment variables (set
them through `[plugins.command-bridge] env`, since the program does not inherit the environment):

| Variable                       | Meaning                                                                                                                                                                              |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ORBERAD_FAKE_BRIDGE_AREAS`    | comma-separated `area=target`. `target` is a Python module (`mypkg.fake_tasks`, imported from `PYTHONPATH`, which must then be in `env_pass`) or an absolute directory of JSON files |
| `ORBERAD_FAKE_BRIDGE_MODES`    | comma-separated `verb=mode` or `*=mode` (section 13.2); default `ok` for every verb                                                                                                  |
| `ORBERAD_FAKE_BRIDGE_STATE`    | a directory where the fake keeps conversations, jobs and counters between calls                                                                                                      |
| `ORBERAD_FAKE_BRIDGE_LOG`      | a file to which every call appends one JSON line `{"verb", "request", "upload_bytes", "argv_extra"}`                                                                                 |
| `ORBERAD_FAKE_BRIDGE_CONTRACT` | the `contract` that `describe` reports (default `"1.0"`)                                                                                                                             |
| `ORBERAD_FAKE_BRIDGE_HIDE`     | comma-separated built-in verbs (`ask`, `complete`, `submit`, `status`) that `describe` leaves out and the fake refuses                                                               |

`FakeBridge` also writes these variables to `<state>/live.json`, which the fake reads at every call: `area()`,
`mode()`, `contract()` and `hide()` therefore also reach a config written or a server booted earlier.

Built in: `describe` (lists the contract verbs below plus every verb of every configured area), `ask` (replies
`"echo: <text>"`, keeps a conversation id per `new`, streams three `delta` events when asked to, records context
items, returns `invalidates` named by params `{"_invalidates": [...]}`), `complete` (completes `/new`, `/help`),
`submit` and `status` (jobs kept in the state directory, `state: "done"` on the second `status`).

An area **module** defines `VERBS: dict[str, dict]` (verb without the area prefix → the `describe` entry) and
`handle(verb: str, request: dict, upload: bytes | None) -> dict | tuple[dict, bytes]`: return an envelope, or for a
download the envelope and the bytes (the fake adds `bytes` and `sha256`). Raise `testing.FakeError(kind, message)` for
an error answer. An area **directory** holds `<verb>.json` (the envelope; `ok: true` is added when missing), optional
`<verb>.bin` (download bytes) and optional `_verbs.json` (the `describe` entries; default `{}` per file found, `write:
true` for files whose verb is in `add edit delete done comment set upload`).

The `verb` given to `handle` is the short name, without the area (`list`, not `tasks.list`); `request["verb"]` holds the
full one. The fake adds `ok: true` to an answer that lacks it, and refuses (`usage`) a write verb whose request lacks
`write: true`. In a directory, a verb with a `.bin` file is marked `output: "bytes"`; an upload verb needs
`{"input": "bytes"}` in `_verbs.json`.

### 13.2 Modes

| Mode            | What the fake does                                                                    |
| --------------- | ------------------------------------------------------------------------------------- |
| `ok`            | answers normally                                                                      |
| `fail:<kind>`   | answers `{"ok": false, "kind": <kind>}` with that kind's exit code                    |
| `exit:<n>`      | prints nothing, exits `n`                                                             |
| `hang`          | sleeps forever (also ignores SIGTERM, to prove the group is killed)                   |
| `slow:<s>`      | waits `s` seconds, then answers normally                                              |
| `garbage`       | prints non-JSON text and exits 0                                                      |
| `huge`          | prints 8 MiB of text on one line                                                      |
| `short-bytes`   | a download that sends half of its declared bytes                                      |
| `child`         | starts a grandchild that sleeps forever, then hangs (to prove the process group dies) |
| `wrong-version` | `describe` reports contract `"2.0"`; every other verb answers normally                |

In mode `child` the grandchild's process id is written to `<ORBERAD_FAKE_BRIDGE_STATE>/child.pid`.

### 13.3 pytest helpers

```python
pytest_plugins = ["orberad_command_bridge.testing.pytest_plugin"]

def test_agenda(fake_bridge, tmp_path):
    fake_bridge.area("cal", "tests.fake_cal")          # or a directory of JSON files
    fake_bridge.mode("cal.list", "slow:0.2")
    client = fake_bridge.client()                     # a Client wired to the fake, own cache dir
    assert client.call("cal.list", {"from": "2030-01-01"}, ttl=60)["ok"]
    assert fake_bridge.calls()[-1]["verb"] == "cal.list"
```

`fake_bridge` (function scope) is a `FakeBridge` with:

```python
class FakeBridge:
    command: list[str]                       # fake_command()
    env: dict[str, str]                      # the variables of 13.1, pointing into a tmp directory
    state_dir: Path
    def area(self, name: str, target: str | Path) -> None
    def mode(self, verb: str, mode: str) -> None          # "*" for every verb
    def contract(self, version: str) -> None
    def hide(self, *verbs: str) -> None                   # leave built-in verbs out of describe
    def calls(self) -> list[dict]                         # parsed ORBERAD_FAKE_BRIDGE_LOG
    def config_toml(self) -> str                          # a [plugins.command-bridge] section for a test ORBERAD_HOME
    def write_config(self, orberad_home: Path) -> Path       # appends config_toml() to <home>/config/config.toml
    def client(self, **overrides) -> Client               # overrides: timeouts (dict), max_procs, clock, max_download_mb, max_upload_mb
```

`config_toml()` sets `command`, `env`, `env_pass = ["PYTHONPATH"]` and short time-outs (`read = 2`, `write = 2`,
`ask = 5`), so a consumer's contract test boots core with the command-bridge plugin and its own plugin, and both talk
to the fake.

`env` sets `PYTHONPATH` itself, from the test process's `sys.path`. A contract test that boots core with both plugins:

```python
settings = tomllib.loads(fake_bridge.config_toml())
with InProcessServer([orberad_command_bridge.contributor, my_contributor], settings=settings) as server:
    client = server.booted.services.require("command-bridge.client", ">=1,<2")
```

For a real `orberad` process, `fake_bridge.write_config(Path(os.environ["ORBERAD_HOME"]))`.

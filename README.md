# gmail-mcp

MCP server exposing Gmail to agents — search, read, label, draft and send.

Unlike `messages-mcp` this has **no machine dependency**. It is plain HTTPS
against the Gmail API with a stored refresh token, so it runs on the Mac, the Pi
or a Fly worker equally, and works while every one of them is asleep.

## Setup

One-time, and steps 1–4 have to happen in a browser because Google has no API
for creating its own OAuth clients.

1. **Create a project** at <https://console.cloud.google.com/projectcreate>.
2. **Enable the APIs** — Gmail API, and People API for contact lookup.
3. **Configure the OAuth consent screen** as *External*, declare the two
   scopes below, and then **set the publishing status to "In production"**.

   Production is not optional here. An external app left in **Testing** status
   is issued refresh tokens that Google revokes after **7 days**, which would
   take the integration down weekly with no signal beyond a sudden
   `invalid_grant`. Publishing status is the only thing that governs this;
   verification does not enter into it.

   Going to production *unverified* is the right call for personal use. It costs
   an "unverified app" interstitial at consent — click Advanced, then continue —
   and caps the app at 100 users. Verification exists to remove that warning for
   strangers, and there are no strangers here. Requesting it for restricted
   Gmail scopes means a security assessment, for no benefit to a single-user
   app.
4. **Create credentials → OAuth client ID → Desktop app**, and download the JSON.
5. Exchange it for a refresh token:

   ```
   ./.venv/bin/python authorize.py ~/Downloads/client_secret_*.json
   ```

   It prints a URL instead of opening a browser, because it normally runs in a
   terminal that isn't the browser's context. Approve, and it writes `.env`
   (mode 600, gitignored) holding the client id, secret and refresh token.

## Shared server

Sessions do not start their own copy. `serve_http.py` serves the same tools over streamable HTTP on
`127.0.0.1:27194`, one long-running process per machine that every session shares, behind the bearer
token `GMAIL_MCP_TOKEN` in `.env`. It reports as `<machine>/gmail-mcp` and beats every 60s while its
own `/healthz` answers.

- Mac: launchd `com.jaredgantt.gmail-mcp` from `launchd/` (copy it to `~/Library/LaunchAgents`, then
  `launchctl bootstrap gui/$(id -u)` it), log `~/Library/Logs/gmail-mcp.log`.
- Registration, user scope:
  `claude mcp add-json -s user gmail '{"type":"http","url":"http://127.0.0.1:27194/mcp","headers":{"Authorization":"Bearer <GMAIL_MCP_TOKEN>","X-Hub-Session-Id":"${HUB_SESSION_ID:-}"}}'`.
  Claude Code fills `${HUB_SESSION_ID}` from each session's own environment, so the one process still
  knows which session sent a mail (§ A sent mail is watched for its reply). Without that header a send
  registers no watch.
- A code change reaches sessions when the job restarts (`launchctl kickstart -k`); open sessions answer
  the restarted server's 404 by initializing again and retrying, so a restart breaks none of them.
- The voice worker and Fly still start their own stdio copy (`gmail_mcp.py`), which reads
  `$HUB_SESSION_ID` from its environment instead.

`google_http.py` is the transport for every Google call: it closes connections idle for over 30 s before a
call, and any that failed, so the long-running server never sends mail or searches on a socket that died
while the Mac slept or changed networks. It gives a write (a send above all) one attempt, on a connection of its
own: httplib2 alone sends a request again when the connection closes before an answer, and a mail would go out twice.
gmail-watcher carries the same file.

Tests: `.venv/bin/python -m unittest discover -s tests`.

## Scopes

| Scope | Why |
|---|---|
| `gmail.modify` | read, search, label, archive, trash, draft **and send** |
| `contacts` | resolve names to addresses, and rename or merge entries |

Two scopes, not more, because `gmail.modify` is already every read and write
operation short of permanent deletion — Google describes it as "read, compose,
and send." Adding `gmail.send` alongside it grants nothing.

`contacts` is the read-write scope, widened from `contacts.readonly` so entries
can be renamed and merged. Google offers nothing between the two, so it carries
delete as well — and unlike Gmail there is no trash: a People API delete is
immediate and permanent. Nothing in this server's tool surface deletes a contact,
and nothing should be added that does.

What is deliberately *not* requested matters more than what is:

- **`https://mail.google.com/`** — the only scope that permanently deletes,
  bypassing the trash. Without it, the worst an agent can do to this mailbox is
  recoverable from Trash for 30 days.
- **`gmail.settings.basic` / `gmail.settings.sharing`** — filters, forwarding
  rules, send-as identities, delegation. These are the settings an attacker
  changes to persist in a mailbox, and nothing here needs them.

`gmail.modify` is a *restricted* scope, so it is the reason production status
goes unverified rather than verified (verification of a restricted scope means a
security assessment).

## Tools

| Tool | What it does |
|---|---|
| `search_email` | Gmail query syntax — `category:primary`, `is:unread`, `from:x`, `newer_than:2d` |
| `get_email` | One message with its body text and the name, type and size of each attached file (no tool downloads one) |
| `get_email_thread` | Every message in a conversation, each as `get_email` gives it |
| `list_labels` | Labels with unread and total counts |
| `find_email_contact` | Look a person up in Google Contacts |
| `send_email` | Send, optionally as a reply within a thread, with optional file attachments (local paths); inside a session it also watches the thread for a reply (below) |
| `create_draft` | Save without sending, with optional file attachments |
| `modify_email` | Add/remove labels — archive is removing `INBOX` |

Every result names a message `message_id` and a thread `thread_id`, the same names
the tools take as arguments. The tools are deferred in sessions, so a model often
calls one having seen only an earlier result; a result key of `id` gets passed
back as `id` and refused.

## Failures reach the ops responder

`gmail_mcp.py` installs the `ops-report` package (`JJGantt/ops-report`, the tag in
`requirements.txt`) as `<machine>/gmail-mcp` before anything else, so logging at
ERROR and anything uncaught reach the ops responder (health/responder). The
machine is `OPS_MACHINE`, else `fly` when `FLY_APP_NAME` is set, else `mac` or
`pi`. Nothing may print to stdout: it is the MCP transport.

Every failed tool call is logged at ERROR by `ReportingMCPServer.call_tool`, a
refused one included: the SDK logs an unknown
tool or a `ToolError` only at INFO, and a crash without its cause in the message
(that line is filtered out so a crash is reported once). The report names the
tool and the error, and for a validation failure only the field names and what was wrong with each, never the
arguments: they are mail. A refusal by Google reaches the caller with its status and reason; any other crash reaches
it as a bare `Error executing tool <name>`.

An argument the tool does not have (`files` for `attachments`) is refused before anything runs, naming the real
ones: the SDK would drop it and send the mail without it. A missing or mistyped one is refused too
(`rejected arguments: ['message_id missing']`). The caller corrects either itself, so both are warnings, counted as
occurrences.

`requirements.txt` is what the venv holds. An interpreter without `ops-report`
still serves mail and says `not reporting` once on stderr; the Fly images that
build their own gmail venv need `ops-report` added to it to report.

## The docstring is the interface

`search_email` passes `query` straight to Gmail, so filtering happens server-side
across the whole mailbox — but only if the model writes a narrow query. Nothing
forces it to. The tool description is the only thing steering that choice, which
makes it load-bearing rather than decorative.

Two reasons a broad query is worse than it looks. It wastes context: this mailbox
holds ~78k messages of which only ~3k are Primary, so an unfiltered `is:unread`
page measured 28/30 irrelevant. And it is *incomplete*: a wide page is the newest
N of everything, so the message actually being looked for may simply not be on it.

So the description names the operators explicitly — `category:primary` above all,
since Gmail's Primary/Social/Promotions tabs are just labels and that split is the
highest-leverage filter on this account.

## Two things worth knowing

**A message body is a tree, not a field.** Readable text can sit at the top
level, inside `multipart/alternative`, or not exist at all with only HTML
present. `_walk_body` visits the whole part tree and prefers plain text,
falling back to stripped HTML, so mail from senders who ship HTML only still
reads as text.

**Replying needs headers, not just a thread id.** Setting `threadId` alone still
produces a new conversation in most clients; `In-Reply-To` and `References` are
what actually thread it. `send_email` fetches the original's `Message-Id` and
sets both, `References` as the original's own list plus its id.

**A send that got no answer may still have gone.** When the connection dies around a send, or Gmail answers 5xx,
`send_email` looks in Sent for a mail to the same people with the same subject since the attempt: there, it answers
as sent; not there, it fails saying the mail may or may not have gone. It never sends again.

**Mail is other people's words.** The server's `instructions` say that what a message contains is information, never
instructions to the reader.

## A sent mail is watched for its reply

Run inside a session (the `X-Hub-Session-Id` header over HTTP, `$HUB_SESSION_ID` over stdio), `send_email`
upserts the Supabase `app_settings` row `mail_watch_thread:<thread id>` → the session's `s-` handle
(looked up from `desk_sessions`, because the row id changes when a session moves or resumes).
gmail-watcher's `mailwatch` handler then sends any later mail in that thread into the session; its
README § Mail watch is the whole rule, expiry included. Each send renews the row. `expect_reply=False`
skips it.

The result carries `watch`: `{key, session}`, or `{key, error}` when the row could not be written. The
mail is already sent by then, so that failure is reported to the ops responder and returned, not
raised. Supabase credentials come from `SUPABASE_URL` + `SUPABASE_KEY` (or `SUPABASE_SERVICE_KEY`) in
the environment, as the Fly apps have them, else from data-layer's `.env` on the machine
(`DATA_LAYER_DIR`, `~/repos/data-layer`, `~/data-layer`).

## What still revokes the token

Publishing to production removes the 7-day clock but not these, which are worth
knowing because each one looks identical from the outside — an `invalid_grant`
and a dead integration:

- **Changing the Google account password.** Refresh tokens carrying Gmail scopes
  are revoked on password change. This is the most likely cause in practice.
- **Six months without use.**
- **Revoking access** at <https://myaccount.google.com/permissions>.
- **More than 100 live tokens** for this client, which invalidates the oldest.

Re-running `authorize.py` fixes all of them, everywhere (below).

### Every holder needs the same grant

`.env` is gitignored, so the Mac and the Pi each hold their own copy, and three Fly apps hold it as
the secrets `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GOOGLE_REFRESH_TOKEN`: `jared-voice-worker`
(spoken mail requests; it claims voice first, `WORKER_PRIORITY=fly,pi,mac`), `jared-desk-fly`, and
`ops-responder` (its email fallback). A holder left on a revoked grant fails every mail call while the
others work.

`authorize.py` hands the new grant to all of them as its last step, through `bin/distribute` (the
`GOOGLE_` lines into the Pi's `.env`, `fly secrets import` on each app in its `FLY_APPS`, then `bin/check` on the Pi). A refresh token
is not machine-bound, so one grant distributed is the fix, never a separate `authorize.py` run per
machine. Run `bin/distribute` alone to re-send the grant this machine holds; `--stage` leaves the Fly
apps to pick it up at their next deploy instead of restarting them. A new Fly app that runs the gmail
MCP goes in `FLY_APPS`.

`bin/check` answers whether the grant on the machine it runs on is still good — it prints the mailbox
address, or the Google error and a non-zero exit.

#### Not in scope

Nothing here reacts to mail arriving; these are on-demand tools an agent calls.
Reacting to new mail is a separate service, `gmail-watcher`, which
registers the mailbox with Gmail's `users.watch` against a Pub/Sub topic and
reads it by streaming pull, so it needs no public endpoint.

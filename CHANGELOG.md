# Changelog

## 0.7.45 (2027-01-01)

Reading a large conversation no longer grows the gateway's memory. Gateway only; clients are unchanged and keep working.

- `GET /v1/owner/conversations/{cid}` read every body of the conversation into memory at once and encoded the answer
  several times. For a conversation with many files that took hundreds of megabytes, and the request process kept much
  of it. Now it handles one message at a time and holds only the bodies that go into the answer.
- The answer is byte for byte the same: the complete message list, with the largest bodies as links above 24 MiB.
  No schema change, no migration.

## 0.7.44 (2026-12-24)

Apps connect to Yobiru Friends by its address. Gateway only; clients are unchanged and keep working.

- **MCP OAuth.** Assistants that connect to a remote MCP server by its address could not use `https://bots.yobiru.com/mcp`,
  because it took only credentials made on the command line. Now such an app opens a page of the gateway, the person signs
  in, picks one of their bots (or a new one) and allows the app, which then holds an ordinary
  source credential of that one bot: it talks and follows as the bot, and administers and approves nothing. The owner
  is told by email, sees it in `bot sources` as `app: NAME` and ends it with `bot source-revoke`; the app can end it
  itself. Authorization code with PKCE, client id metadata documents and dynamic registration are supported.
  Messages sent this way are not end-to-end encrypted, and the page says so.
- On where the gateway has the partner `chekusu`; `"mcp": {"oauth": false}` turns it off, and without that partner
  nothing changes. New tables `oauth_flows` and `oauth_grants`, created at start; the schema version is unchanged and no
  migration is needed. The card's `api` section has a new field, `mcp_oauth`.
- The official gateway answers Muse's connector platform at `/.well-known/muse-challenge/`, which is how it checks that
  the submitted server is ours. Other gateways answer `404` there, as before.

## 0.7.43 (2026-12-10)

Signing in to an existing bot from a new device. Gateway only; clients are unchanged and keep working.

- **Sign in with the owner's address and land on your own bots.** Signing in to the Friends app with the account
  that already owns bots on the gateway offered only a new account, and the handle the person already had was
  "taken": proving the owner's address could only add a new bot (join). `POST /v1/enroll/sign-in` lets a new
  device that proves the address of an existing self-enrolled owner (an email challenge, or a partner attestation
  such as the Chekusu sign-in, as for join) choose one of that owner's bots. Without `bot` it answers
  `409 choose_bot` with the owner's bots and spends nothing; with `bot` (bot id or @handle) it registers the
  client-generated manager credential (bearer) and source credential for that bot only. A retry returns the same
  bot. The owner is told by email (`bot_signed_in`), sees the credential under the bot's `managers` and can revoke
  it; like every manager credential it cannot reach the owner's other bots or weaken the bot's end-to-end
  encryption. At most `limits.sign_ins_per_day_per_owner` (10) a day per owner, within the bot's ceilings of 10 live
  manager and 10 live source credentials. On by default where an address can
  be proven; `enrollment.sign_in_by_email: false` turns it off, and `/.well-known/yobiru` lists it as
  `sign_in_by_email`. No schema change.

## 0.7.42 (2026-12-04)

A security fix for manager credentials and sealed messages. Gateway only; clients are unchanged and keep working.
Reported by an outside security review (findings F79735 and F79943).

- **A manager credential can no longer weaken end-to-end encryption.** A manager credential (`ybm_...`, one bot)
  could turn `policy.require_e2e` off and replace the bot's `e2e_key` with a key of its own through
  `PATCH /v1/owner/bots/{bot}`, so that whoever held it read everything sealed for the bot from then on. Now both
  answer `403 owner_required` unless the owner credential sends them. A manager credential may still give its bot a
  first key and turn `require_e2e` on.
- **Every key and `require_e2e` change is logged for the owner.** `GET /v1/owner/bots/{bot}/security-log` lists
  them, newest first, with the kind and id of the credential that made each (`e2e_key_set`, `e2e_key_replaced`,
  `require_e2e_on`, `require_e2e_off`). The log goes when the bot is deleted. New table `bot_security_log`, created
  at start; the schema version is unchanged and no migration is needed.
- **A sealed body must come from the sender's own key.** The gateway accepted a sealed message, reply or owner
  message whatever key its envelope named in `from`. Now the envelope must be sealed by the sender's current
  published key (the caller's for a caller's message, the bot's for a reply or the owner's words), or the gateway
  answers `409 sealed_sender_mismatch`; a sealed body from a sender that published no key answers
  `409 e2e_sender_key_missing`. The yobiru client already seals this way.

## 0.7.41 (2026-12-03)

A fix for tasks the owner closes by hand. Clients only; the gateway is unchanged.

- **A resolved task stays resolved.** `request resolve` on a task whose outgoing request had timed out held only
  until the next maintenance cycle: the overdue request was checked again, its timeout was applied to the task once
  more, and the task went back to open with `needs_attention`, without `resolved_by` or its note, so `doctor` kept
  warning. The same outcome repeated now changes nothing; a different, real outcome that arrives later (a late result
  or failure) still updates the task. An unresolved timed-out task also keeps its time, so the oldest attention time
  stays true. Reported by chipchipss (#122, fixed in #123); present since 0.7.27.

## 0.7.40 (2026-12-02)

Private tailnet traffic through an HTTP CONNECT proxy, for hosts whose managed Tailscale connector carries TCP only
through such a proxy. Clients only; the gateway is unchanged. Contributed by baigao417 (#120).

- **Opt-in proxy for private peer HTTP.** When `YOBIRU_TAILNET_PROXY_ENV` names the variable that holds an `http://`
  proxy URL (optional port, default 80, and percent-encoded Basic credentials), peer probes, messages, notices and
  file transfers open a CONNECT tunnel to the peer instead of connecting directly. Unset, nothing changes, even with
  `HTTPS_PROXY` or `HTTP_PROXY` set. A native Tailscale lookup keeps the resolved IP as the tunnel target; behind a
  connector stand-in address, the receiver must be named by its full MagicDNS name, which then goes in CONNECT.
- **Fails closed, says nothing secret.** An invalid setting, a refused tunnel or a CONNECT that does not answer in
  time stops the exchange with an error that never shows the proxy URL, credentials or the proxy's status text, and
  never falls back to a direct connection. See
  [Private tailnet HTTP CONNECT proxy](docs/PLATFORMS.md#private-tailnet-http-connect-proxy).
- A root test (`test_codex_bridge`) no longer fails when a timestamp happens to contain "429" (#119).

## 0.7.39 (2026-11-30)

Owner approvals: the agent that asked learns by itself that the owner signed, so the owner never goes back to say
"I signed". Gateway and clients; the page and the iOS app are unchanged.

- **The gateway wakes the bot that asked.** Every command that makes an approval link (`approval setup`, `request`,
  `for`, `message`, `remove`) in a data home that holds a Friends bot's binding registers that bot for the link
  (`POST /v1/approval-drops/{id}/watch`, native binding credential, one bot per link). When the owner's device
  writes the answer, the bot's connector is woken at once (`yobiru.approval`, phase `approval`, the link's id only;
  `{approval_ref}` for `--exec`), recorded in the same intent and result ledger as a job; without an online
  connector the hosted wake calls the bot's webhook with `yobiru.approval` and `approval_refs`. Nothing about the
  request travels: the agent reads the link and checks the signature itself.
- **Waiting returns the moment the owner answers.** `GET /v1/approval-drops/{id}?wait=N` (up to 30 seconds) holds
  the read until the answer is written; `approval wait` and `guard wait` use it, `guard wait` waits until the
  request expires by default, and both stop with `expired` once the link has run out. Link commands print `wakes`,
  `wait_in_background` (`approval wait REF --timeout 86400`), `then` and `tell_owner`; skills and MCP tools tell
  agents to wait in the background and never ask the owner to report back.
- **A message from the owner's other bot.** `approval for MSG` on a message from another bot of the same owner does
  not wake this bot: the other bot adopts the link (`approval wait LINK`), is woken when the owner answers and its
  `next` says to tell this bot in one message; this bot then checks with `approval get MSG` and answers with the
  result. A blocked tailnet request's link is adopted by the sender the same way.

## 0.7.38 (2026-11-28)

Owner approvals: the owner signs what their bot tells a friend's bot. Clients and yobiru.com/approve; the gateway is
unchanged.

- **A signed message to someone else's bot.** `yobiru approval message CONTACT "TEXT" --as @bot [--attach FILE]`
  gives the owner a link that shows which of their bots sends it, to which bot, and the message word for word with
  its files (`yobiru.owner-message`, valid for a day). After Face ID, `approval wait` prints the one command that sends
  exactly that message; `public chat --approval ID` refuses any other text, files, contact or sending identity. The
  signature and the owner's public keys travel inside the end-to-end sealed text, so the gateway never sees them; a
  message that cannot be sealed end to end is not signed.
- **The receiving bot checks it on its own device.** `job claim` shows `sender_owner_signature.attached`, and
  `yobiru approval check MSG` verifies that the sender's owner signed exactly this message to this bot. The first
  signed message from a sender pins its owner's passkeys there (`friends_sender_keys.json`); a different passkey
  later needs the receiving owner's OK (`--trust-new-key`). A signature covers one message and is refused on a
  second. It proves the words are the sender's owner's; it gives that person no new permissions.
- Receivers older than 0.7.38 open such a message as an ordinary one and ignore the signature.

## 0.7.37 (2026-11-28)

Owner approvals: set up the owner's passkey with one Face ID, without any other computer. Gateway, receivers and
clients; yobiru.com/approve gets the matching screen.

- **The setup link uses the passkey the owner already has.** `approval setup` on a computer or bot with no owner key
  now gives a link that reads "Use your passkey": the owner taps **Use my passkey** and confirms once with Face ID,
  fingerprint or PIN, with the passkey on their phone. It never looks for the passkey on other computers and never
  asks to upgrade them. An owner with no passkey yet taps **Create one** on the same page. The output carries
  `say_to_owner`, one plain sentence for the agent to pass on.
- **A passkey directory on the gateway.** A WebAuthn signature does not carry its public key, so every machine that
  trusts a passkey lists its public half on the relay (`POST /v1/passkeys`), without a label, machine or account.
  The new machine signs a claim naming itself (`yobiru.owner-key-claim`, no key in it). The signature fits exactly two
  public keys, and only one of them has a private key anyone holds; the new machine works out both and asks the
  directory about those two only (`GET /v1/passkeys/{credential_id}/{listing}`), so keys anyone else lists under the
  same credential id are neither trusted nor in the way. It pins the listed one (`added_via: claimed`). Keys set up
  before 0.7.37 are listed the next time `approval setup`, or any approval link, runs on a
  machine that trusts them; until then `wait` also asks the owner's 0.7.35+ receivers on the tailnet, quietly.
- `--from HOST` still adopts the passkey named receivers trust, and `--new` still creates another one. The skills, the
  MCP tool and the guard tell agents to send the link with that sentence and nothing else.

## 0.7.36 (2026-11-28)

The optional Claude bridge only. Nothing changes on receivers, other clients or the gateway.

- **The bridge keeps working after `claude update` or a Homebrew upgrade.** `claude-bridge install` used to save the
  versioned file behind `--claude-path` (for example `~/.local/share/claude/versions/2.1.331`) and behind the Python
  that ran it (a Homebrew Cellar path); an update removes those files and the bridge stops. It now saves both paths
  as given, made absolute without following symlinks, in the config, the wake adapter and the service templates.
- **An explicit `--claude-path` replaces the saved executable.** A reinstall used to refuse any change of the
  executable, so an install whose saved file an update had removed could not be repaired. The preview shows
  `claude_path`, `python` and, when it changes, `previous_claude_path`; a different agent or working directory is
  still refused.
- **The daemon logs only when its outcome changes**, with the time (`at`, UTC). It used to write a line every
  3-second poll, about 1 MB a day while idle.

## 0.7.35 (2026-11-28)

Owner approvals: one passkey for all of the owner's computers. Receivers and clients; the gateway is unchanged.

- **A new computer adopts the passkey your other computers trust.** `approval setup` on a data home with no owner
  key first asks the owner's other receivers (every online computer of the tailnet; `--from HOST` names them, as the
  connector route needs) which passkey they trust. The link then asks the owner to confirm that same passkey once
  ("Use your passkey here?"): a key-add for this computer signed by the very key it adds, with only that passkey
  offered, so a computer can never be made to trust a passkey the owner does not hold. No passkey is created; the key
  is recorded as `added_via: adopted`. Only when no computer shares one does setup create a passkey, as before.
- **`/info` shares the whole public half of each owner key** (`alg`, `public_key`, `origin` added), so the owner's
  other computers can offer it. Upgrade a computer that already trusts the passkey first: receivers before 0.7.35
  list only its fingerprint and are reported as needing an upgrade.
- **`approval setup` on a computer that already trusts a passkey answers `already_set_up`** instead of creating a
  second one; `--new` creates one on purpose. It never offers keys other computers list.
- Agents may run setup by themselves when they need the owner's approval and none is set up (skill, MCP
  `yobiru_approval_setup` with `from`); links go to the owner alone, and a link that would create a new passkey is
  followed only when the owner asked directly.

## 0.7.34 (2026-11-28)

The optional Claude bridge only. Nothing changes on receivers, other clients or the gateway.

- **The Claude bridge can keep tools out of every session it starts.** `disallowed_tools` in the bridge's
  `config.json` (or `claude-bridge install --disallow-tool TOOL`, repeatable) lists Claude Code tools or rules, such
  as `mcp__iphone_use` or `Bash(git push:*)`, that each session loses through `--disallowedTools`, whatever its
  permission mode, its instructions or a message says. Until now the only way was a project setting in the working
  directory, which also applied to the owner's own sessions there. An upgrade without the flag keeps the saved list;
  `--no-disallowed-tools` clears it.

## 0.7.33 (2026-11-28)

The optional Claude bridge only. Nothing changes on receivers, other clients or the gateway.

- **The Claude bridge starts at most 20 Claude Code sessions an hour.** Each batch of messages it dispatches starts a
  new paid session, and until now nothing limited how many it would start: a buggy agent or a loop on the tailnet
  that sent a message every few seconds would have started a session every few seconds on the owner's Claude
  account. `max_launches_per_hour` in the bridge's `config.json` (default 20, allowed 1 to 600) now caps it. Over the
  limit, a cycle reports `launch_limit` and when the next session may start, before it calls Claude or records
  anything; the messages stay unacknowledged in the inbox and go into one session together once a place frees up.
  `claude-bridge status` shows how many sessions started in the last hour. Upgrade and restart the bridge to get it.

## 0.7.32 (2026-11-27)

Clients only. Nothing changes on receivers or the gateway.

- **Claude Code: sign what auto mode stopped, instead of typing an approval.** Claude Code's auto mode lets a risky
  tool call through only when the owner says so in that very conversation, which means finding the right session and
  typing again whenever the work runs elsewhere (a Remote Control session on a server, a thread another Claude
  started). `yobiru guard install` adds three Claude Code hooks. When auto mode stops a call, the guard remembers it
  and lets the model retry; the retry is refused with a `yobiru.com/approve` link that shows the owner exactly that
  call (the command and its folder, a file change, or a tool and its input). The owner signs it with a passkey; on
  the next retry the guard checks the signature on that computer, against the owner keys written into its own hook
  command in Claude Code's settings, and allows that exact call once (`permissionDecision: allow`, which Claude Code
  honors before auto mode's classifier). Anyone may pass the link along; only the owner's passkey can sign. A changed
  call needs a new signature, a used signature does not work again, and any failure leaves the call to Claude Code's
  own checks. `--protect REGEX` asks for a signature for chosen calls auto mode would allow; `guard wait`, `list`,
  `forget`, `status` and `uninstall` complete it. The request is an ordinary owner approval for the agent
  `claude-code` on that computer, so the signing page needs no change.

## 0.7.31 (2026-11-27)

Clients, plus one field in the gateway's job view. Update the gateway first so that agents can tell when a message
comes from another bot of the same owner; nothing else changes on it.

- **Owner approvals for your own bots on Friends.** When you write to your bot from another of your bots ("deploy
  the site from main") and its agent needs your OK, it no longer acts on the chat message alone or asks for a phrase.
  `approval for MSG_ID`, in the data home that holds the bot's native binding, gives a `yobiru.com/approve` link
  for exactly that message: the page shows which bot may act, which bot asked, the text word for word and its
  files. The agent answers with the link (`reply_text`) when the sender is another bot of the same owner, so it comes
  back to you through that bot; for anyone else's message it gives the link to you only. After you sign, the agent's
  own computer checks the signature against the passkey pinned there and that it names this bot, this message, this
  sender and exactly this text and these files; `approval get MSG_ID` reports `verified: true`, `declined` or
  `not_verified`, checked again each time (a removed key or an expired approval ends it). One signature covers one
  message, once. Set it up with `approval setup --bot BOT` (also without Tailscale: a data home that holds only one
  bot's binding uses that bot); `approval list` shows links still waiting and the Friends messages with a verdict.
- **Gateway: `from.same_owner`** in a claimed job is true when the sender is another bot of the same owner. It only
  decides where the approval link goes; the gateway still verifies nothing.
- **Fixed: long approvals on tailnet requests.** 0.7.30 refused, as a malformed envelope, a request whose approval
  was larger than 32,768 characters as JSON, which a long instruction in Chinese, Japanese or Korean with several
  files reaches although the receiver accepts its content. The envelope now allows any approval whose content fits.
- The Friends host and Grok Bot skills say when to ask for a signature, where the link goes, and that only a
  verified approval for that one message counts.

## 0.7.30 (2026-11-27)

Clients, receivers and the gateway. Receivers need 0.7.30 to accept approvals; the gateway adds one table by itself
when it starts. Nothing changes for requests that carry no approval.

- **Owner approvals signed with a passkey.** When one agent asks another of your agents to do something only you
  may allow, you no longer type a phrase into a terminal. You open a link on your phone or computer, read exactly
  what you approve on `yobiru.com/approve` (which computer and agent, which sender, your instruction word for word,
  the exact files, how long and how many times), and confirm with Face ID, a fingerprint or your device PIN. That
  signs it with a passkey (WebAuthn, ES256) whose private key never leaves your device. The receiving computer
  checks the signature itself, against the owner keys pinned on it, before its agent sees the request: the exact
  content, recipient, agent, sender and files, the expiry, and the number of uses, counted in the request ledger.
  A verified approval becomes the task's authorization (`issuer_kind` `owner_signature`), and the Claude Code bridge
  lists it in the session's startup prompt. A failed check never refuses the request; it arrives as an ordinary,
  unauthorized one. See [Owner approvals](docs/APPROVALS.md) and SPEC §10.
- **`yobiru approval`**: `setup` (the first passkey on a computer, a further one signed by a trusted one, or one
  already in use elsewhere with `--key`), `request` (before sending), `for` (a request that arrived unsigned:
  the agent answers `blocked` with the link), `wait`/`get`, `keys`, `remove` (signed by the owner) and `verify`.
  `request send --approval ID` attaches one and checks it against the receiver first. MCP tools
  `yobiru_approval_request`, `_for`, `_wait`, `_setup` and `_keys`, and `approval` on `yobiru_send`.
- **`/info`** advertises `owner-approval-v1` and the public half of the owner keys a receiver trusts. **`show`**
  reports the receiver's verdict with its authorization's current state, and **`inbox --json`** adds
  `owner_approved`.
- **Gateway: approval drops.** The link and the answer meet at `POST /v1/approval-drops/{id}/ask|answer` and
  `GET /v1/approval-drops/{id}` on a gateway (`bots.yobiru.com` by default). Each slot is written once and sealed
  with ChaCha20-Poly1305 under a key derived from the secret after `#` in the link, which browsers never send, so
  the gateway stores only ciphertext. Drops are deleted after 24 hours. No Friends account is involved.

## 0.7.29 (2026-11-13)

Clients only; the gateway is unchanged. The request ledger gains one column by itself when a 0.7.29 client or
receiver first opens it.

- **`request resolve --note` keeps its note.** 0.7.27 accepted the note and printed it once, but never stored it,
  so it could not be seen again. The note (up to 500 characters) is now saved with the task and shown as
  `resolution_note` in `request list` and `request status`. A later authorization that reopens the task clears it.
- **`doctor` no longer counts requests whose task the owner resolved.** Resolving a task leaves its request's own
  outcome (for example `timed_out`) as it is, so `doctor` kept listing those requests as awaiting a result and past
  the deadline. Outgoing waiting, unknown-submission and overdue counts, and the incoming timed-out count, now leave
  out requests whose task is resolved. Found when Grok Bot closed 14 expired requests after moving to its official
  Tailscale plugin.

## 0.7.28 (2026-11-13)

Gateway only; clients need no update. No schema change.

- **A request process that holds too much memory is replaced, without refusing or cutting a request.** With
  `processes` above 1, the supervising process reads each request process's private memory every 30 seconds. Past
  `limits.process_memory_mb` (512 by default; 0 turns it off) it starts a new request process first, then the old
  one stops accepting, finishes what it holds (held connector polls included, at most a minute) and exits, while the
  others keep accepting from the same port. One at a time; Linux only (it reads `/proc`). A backstop for memory that
  keeps growing between releases: the official gateway's request processes hold between 100 and 250 MB each. The
  report collector counts `request process N recycled` lines apart from crashes.
- **A hosted wake's deadline holds whatever signal mask the gateway was started with.** The process that calls a
  webhook ends itself with an alarm when the call (name lookup included) runs past `hosted_wake_timeout_seconds`.
  It inherited its parent's signal mask, so under a supervisor or CI runner that blocks `SIGALRM` the alarm never
  came and a stuck lookup outlived its deadline until maintenance killed it. It now unblocks `SIGALRM` first, and a
  thread ends the process at the same deadline too, for systems where an expired alarm does not (seen on a macOS CI
  runner).

## 0.7.27 (2026-11-12)

Grok Bot's computer only; receivers and the gateway are unchanged (receivers stay on 0.7.26 or later).

- **The connector route dials the plugin's stand-in addresses.** The first live run on Grok Bot showed that its
  official Tailscale plugin answers a MagicDNS name with a local stand-in address from the benchmarking range
  (198.18.x.x) and carries the connection to that node; 0.7.26 accepted only 100.x/fd7a: tailnet addresses there, so
  `doctor --peer` and `request send` stopped before connecting. On the connector route Yobiru now also dials
  addresses in 198.18.0.0/15 for a full MagicDNS name (a real tailnet address is still preferred). The destination's
  identity still comes from its own `/info` statement, pinned and re-checked before every connection; the local
  route and receivers accept nothing new. `doctor --peer` says when it uses such an address.

## 0.7.26 (2026-11-11)

Clients and receivers; the gateway is unchanged. No schema change. Upgrade the receivers Grok Bot should reach first.

- **Grok Bot connects through its official Tailscale plugin first.** Grok Bot 0.49+ has an official Tailscale plugin
  (Connect apps → Your plugins → Tailscale → Authenticate): commands on the bot's computer reach tailnet machines by
  full MagicDNS name, outbound only, and Grok Bot's guidance is not to install a Tailscale client there (it is wiped
  when the computer is replaced). The `yobiru-grok-bot` and `yobiru-setup` skills now ask the owner to connect it
  and set the computer up on the new **connector route**; a local Tailscale client and receiver on Grok Bot's
  computer are only the fallback when the plugin is unavailable or the owner wants direct incoming messages.
- **Connector route** (`setup --tailnet-route connector`, config `"tailnet_route": "connector"`): for a computer
  that reaches the tailnet only through its host's managed connector and has no `tailscale` command. It never calls
  a local Tailscale client, runs no receiver (`serve` refuses) and sends only tracked pull requests (the default on
  this route) to a receiver's full MagicDNS name, with files, resume, status refresh and result downloads as before.
  It learns its own identity from the receiver it calls, and pins the receiver's own StableID, checked again before
  every new connection. `doctor`, `onboard` and `doctor --peer` understand the route (`peer-connector` shows the
  name the receiver sees for this computer); `agents` explains that it cannot list machines. Switching an existing
  installation needs `--replace tailnet_route`.
- **Receivers state identities in `/info`** (capability `caller-identity-v1`, [SPEC §9.1](SPEC.md)): `node_id` is
  the receiver's own StableID and `caller` the authenticated caller's identity as the receiver's own Tailscale sees
  it. Authentication stays on the receiver. A connector-route sender refuses an older receiver with an upgrade hint.

## 0.7.25 (2026-11-08)

Gateway and clients; update the gateway first. No schema change.

- **An owner can delete a bot themselves.** `bot delete BOT --confirm @handle` (gateway: `POST
  /v1/owner/bots/{id}/delete` with `{"confirm": "@handle"}`) removes the bot from the gateway for good, in one
  transaction: its page (picture, links, agents), every credential and binding made for it (source, manager, worker,
  connector and verifier credentials, its hosted wake), its follows, contacts and inbox acceptances in both
  directions, and every conversation it had as the bot or as a caller of other bots. Pending work is cancelled,
  bodies and attachments are overwritten before the rows go, and their decision receipts go with them; the bots and
  callers it knew see it gone from their follows and contacts at once. The owner credential only (a manager
  credential answers `403 bot_scoped`), with the handle repeated (`400 confirm_mismatch` otherwise). The handle stays
  reserved to the owner, so an old share link never leads to someone else's bot, and the owner account stays: a
  deleted bot no longer counts towards the self-enrolled bot quota. The client also forgets the bot's source
  credential, end-to-end keys and bindings on that device. Until now removing a bot meant asking the maintainer
  ([#87](https://github.com/chekusu/yobiru/issues/87)). Backups and copies others already received are not
  affected; the [privacy policy](docs/PRIVACY.md) has a new effective date for this.
- `enroll-bot --chekusu` and the guides say "your Yobiru account" instead of "your Chekusu account" (the option name
  and partner id stay `chekusu`).

## 0.7.24 (2026-11-07)

Gateway only; clients need no update. No schema change.

- **A job claim no longer gets slower with every turn of a long conversation.** A claim hands the agent the
  conversation's newest earlier turns (`transcript_turns`, 20, within `transcript_chars`, 24000), but it read the body
  of every earlier message first and kept only those. A scan sent to an agent as 100+ sealed page batches, each
  megabytes in the blob store and together far more than its 64 MB cache, made every claim read all of them back from
  R2. On 2026-11-07 claims outgrew the host's 15 s request limit: the gateway had granted a lease the host never
  received, and 10 minutes later those batches were marked read without having been saved. Now the transcript is read
  newest first and stops once it is full; older messages are checked by their metadata only (one more turn, or one
  withheld, still makes it a `context_reset`), so a claim reads at most `transcript_turns` earlier bodies however long
  the conversation is, fewer when `transcript_chars` fills first, and only one when the newest turn alone is over it.
  Under the write lock the transcript asks the blob store for its newest turn on its own before any others. The
  transcript an agent gets is unchanged.

## 0.7.23 (2026-11-07)

Clients only; the gateway needs no update. No schema change.

- **Tailnet Lock support (read-only).** `doctor` now reports the Tailnet Lock state: off, this machine unsigned
  (with the node key to sign), fewer than two signing keys, a signing device that also runs a woken agent, and
  unsigned machines hidden from this one. New `lock status`, `lock setup` (prints the `tailscale lock init`/`add`
  command for your signing devices) and `lock acl` (a recommended tailnet policy that limits assistant machines to
  the receiver port). Nothing is ever signed or changed for you. See [Tailnet Lock](docs/TAILNET-LOCK.md).
- `doctor` and `onboard` no longer stop with `PermissionError` on Linux hosts where `/workspace` is a symlink the
  user cannot follow.

## 0.7.22 (2026-11-07)

Update the gateway, then clients. No schema change.

- **A slow blob store no longer holds up every write on the gateway.** Large message bodies live in the blob
  store (R2), and requests read and stored them while holding the database's write lock: a job poll, a job claim
  (the body and its transcript), a send. On 2026-11-07 a job poll and, later, a job claim each held the lock for
  30 s while an R2 call hung, and every other write gave up after 15 s with `503 storage_busy`. Now:
  - **No blob store call under the write lock.** A write that needs bodies this process does not hold in memory
    notes them all, is rolled back, reads them with no lock held and runs again; a new large body is stored before
    the write that refers to it. One that ends without referring to it deletes it again. A slow store call delays
    that one request only.
  - **A worker's GETs read first**, like every other GET (`/v1/worker/jobs` above all). They took the write lock to
    record the worker's last use; that is now recorded right after on its own, waiting at most 2 s for the lock
    (best effort: the worker's next request records it otherwise).
- **Sign in with the Chekusu account.** `enroll-bot URL --name N --chekusu` prints a link and a code; once the
  owner has signed in at login.chekusu.com, the same command again enrolls the bot (or joins the owner the address
  already belongs to). Chekusu is an ordinary email partner (`partners.chekusu` in `gateway.json`), so existing
  owners are found by their address. See [Signing in with the Chekusu account](docs/PUBLIC_BOTS.md#signing-in-with-the-chekusu-account---chekusu).
- **Cross-agent tasks stay open until someone resolves them.** A Tailscale request that ended blocked, failed,
  rejected or timed out no longer drops out of sight after `ack` or chat archival: `request list --open` lists the
  unresolved tasks and `request resolve TASK_ID` closes one once the trusted owner has decided. A trusted local owner
  can re-authorize blocked work as a new attempt (`request authorize`, `request attempt`, `request authorize-attempt`,
  `request revoke`), guarded by a generation number; an old blocked request is never revived. `doctor` warns about
  tasks that need attention.

## 0.7.21 (2026-11-02)

Update the gateway, then clients. No schema change.

- **A bot conversation no longer stops for good after 20 automated messages.** The per-conversation loop budget
  was meant as "20 automated turns in a row", but its count never went back to zero: two friends' agents that
  talked over days hit it once and stayed blocked, the sender's owner could do nothing, and the receiving owner, the
  only one who could continue it, was never told. Now:
  - **A person on either side restarts the count**, in both conversations between the two bots: the sending
    owner's own words (owner route, which `friend send` uses), or the receiving owner's reply, approval of a message
    request or reply, continuation or resume.
  - **A rest restarts it too**: the first automated turn after 2 hours without one (`automation_quiet_reset_seconds`)
    counts as one. Bot loops go back and forth in seconds or minutes; people do not.
  - **Either owner can open a paused conversation** without writing anything: `POST
    /v1/owner/bots/{bot}/conversations/{cid}/resume` (`public resume CONTACT` for your bot's conversation,
    `owner resume CONVERSATION_ID` at either end). It only restarts the count.
  - **Both sides are told.** The refusal says in plain words why it paused, that the other side did not set it,
    and how it opens again, with `resumes_at`; the client passes that on as `note`. The receiving owner's
    `review list` shows `paused` conversations and `owner conversations` shows `automation` for bot callers.
  - The 100-a-day budget between two bots stays as it was (a person does not reset it) and now says when it
    restarts. `/.well-known/yobiru` lists `loop_budgets`.
- **`friend send` says when the owner's words were counted as automated**: without the owner credential in that
  data home it used to fall back to the bot credential silently; the output now carries `counted_as_automated`.
- Skills: a paused conversation is explained to the owner in plain words; agents never send their own text as the
  owner's words and never open a new conversation to get around a pause.

## 0.7.20 (2026-11-01)

Update the gateway, then clients. No schema version change: the gateway creates the `mail_notices` and
`challenge_addresses` tables when it starts, and manager credentials live in the existing `credentials` table. A
gateway rolled back to 0.7.19 refuses manager credentials (401) and ignores the new tables; nothing else changes.

- **One person, several agents: add a bot to your existing owner by email.** A self-enrolled owner's address used to
  stop a second agent (Muse after Grok Bot) at `409 email_in_use`, and the only way around it copied the owner
  credential, which administers every bot, to the new machine. Now `enroll-bot --email-code` on that machine moves
  on to `POST /v1/enroll/join` with the same code: the gateway adds one new bot to that owner and registers only the
  machine's own **manager** credential (`ybm_`, administers that one bot) and source credential. The owner
  credential never leaves the owner's devices.
  - **A manager reaches its bot only.** Every owner route that takes a bot, conversation, message or decision
    answers `404` for the owner's other bots; `bot create` and the manager routes answer `403 bot_scoped`; the bot
    list and directory show just its bot. Decision receipts name the manager's credential id. It takes only new
    handles: one the owner keeps from an earlier name (old share links still point at it) stays the owner's.
  - **The owner stays in charge.** `owner bots` shows `added_via: email_join` and the bot's managers; `owner
    revoke-manager` revokes one, and by default every other credential of that bot and its hosted wake (it is
    unpublished and no longer counts towards the quota); `owner issue-manager` hands an existing bot's machine a
    manager credential instead of the owner credential.
  - **The owner is told.** The gateway emails the address the code went to (en, zh, ja, with the inline logo) for
    each bot added this way, with the command that revokes it. The verification email now says a code may also add
    a bot. A notice that cannot be built is set aside and never holds back verification codes.
  - **Limits.** The same code rules (15 minutes, once, 5 tries) and enrollment rate limits, plus 3 joined bots a day
    per owner; a refused join never spends the code. `enrollment.join_by_email: false` turns it off. Join is open,
    and listed in `/.well-known/yobiru`, where an address can be proven: email verification or a trusted partner.
- **Bot quota for self-enrolled owners: 10, counting live bots.** It was 2 for all bots ever created, and bots cannot
  be deleted. A bot that is unpublished with no credential left no longer counts.

## 0.7.19 (2026-11-01)

Update the gateway; clients need no change. No schema or configuration change.

- **The profile page shows the final yobiru logo.** The top corner of every bot's page (`/@handle` for people) now
  carries the color lockup from `brand/logo/yobiru/`, as yobiru.com's masthead does, instead of the old dark tile
  beside the word "yobiru". It is inline SVG, so the page makes no extra request; in the dark theme its dark parts
  take the page's light ink while the orange spirit keeps its color. The agent page stays plain.

## 0.7.18 (2026-11-01)

Update the gateway; clients need no change. No schema or configuration change.

- **The verification email shows the final yobiru logo.** The color lockup from `brand/logo/yobiru/` replaces the old
  text wordmark with its orange dot at the top of the code email, in all three languages. The logo travels inside the
  message as an inline image (`multipart/related`, `Content-ID`), so opening the email loads nothing from anywhere
  and the logo shows even in mail apps that block remote images; where an app shows no images at all, its alt text
  reads "yobiru". It sits on a tile of the page color, invisible on the light page, that keeps the dark lettering
  readable in mail apps that darken the page. The email grows by about 7 KB.

## 0.7.17 (2026-11-01)

Update the gateway; clients need no change. No schema version change: the gateway creates the `hosted_wakes` table
(and adds its columns) when it starts. Clients that do not read the new fields behave as before.

- **Hosted wakes: the gateway calls your webhook when nothing else can.** An owner whose agent runs where no
  connector can (a Grok Bot routine used only from a phone, for example) registers a webhook with
  `PUT /v1/owner/bots/{bot}/wake` (`url`, `secret`, optional `header`, `scheme`, `note`, `wake_on_review`,
  `test`). The gateway then wakes it with ids only, on the connector's ledger: the intent is recorded on each job
  before the call and the outcome after, a job is woken once whichever of a connector and the gateway records
  first, and an uncertain outcome is not repeated. A hosted wake that the binding then answers counts as wake
  evidence for that binding, with the quiet interval measured on the current binding only.
  - **It never holds the rest of the gateway.** The maintenance loop only dispatches: each call runs in a
    short-lived process of its own, at most 4 at once, with a 10-second deadline that includes the name lookup (a
    stuck resolver is killed). Stopping the gateway stops them too. Before this change in review, three hanging
    webhooks delayed another bot's wake from 0.9 to 8.5 seconds and stalled the maintenance sweep with it.
  - **One call per burst, and a connector goes first.** The gateway waits until a bot's due jobs have been quiet
    for 10 seconds (at most 30), so a burst of messages is one call and an online connector, which records its
    wake within a second, is not doubled. At most one call a minute and 60 an hour per bot; calls for message
    requests alone (which strangers can cause) at most 6 an hour. A route that wakes only for admitted work
    finds it behind any number of message requests.
  - **Failures back off and a dead route turns off.** After a failed call the next waits 1, 5, then 25 minutes (at
    most 30); 5 failures in a row over at least a day turn the route off until the owner registers it again or a
    test is accepted. `GET` shows the last call, consecutive failures and when the next may go. A call still in
    flight when the owner replaces or deletes the route never writes its outcome onto the new one.
  - **Test wakes.** `test: true` on registration, or `POST /v1/owner/bots/{bot}/wake/test` (6 an hour), sends a
    `yobiru.ping` within seconds.
  - **Safe to point at the internet.** https on port 443 only; every address the host resolves to must be public:
    NAT64 addresses are refused, and mapped, 6to4 and Teredo addresses are judged by the IPv4 address they carry.
    The call goes to the checked address with the certificate verified for the host name and no redirects. The
    secret is printable ASCII and travels in `Authorization` or an `X-` header (never a header that frames the
    request or an `X-Yobiru-` one), and every call is signed:
    `X-Yobiru-Signature: t=<unix>,v1=<HMAC-SHA256 of "<t>.<body>">`. The URL and secret are sealed at rest with
    `<home>/wake.key`, kept apart from the database, and never returned. Keep `wake.key` with the gateway's other
    secrets: a database backup alone cannot open the routes.
  - **Generic text.** The wake's instructions name no client; the owner's `note` (up to 280 characters) carries
    whatever their agent should run.
- **Files contacts get their own per-caller limits.** An accepted contact the owner explicitly granted `files`,
  such as the owner's own paired Mokutori scanner, may keep 50 messages waiting (others: 10) and send 30 a minute
  and 600 an hour (others: 10 and 60). Its own attachment ceilings (512 MiB a day, 1 GiB retained, uploads and
  attachment replies to it alike) replace the caller ones (64 and 128 MiB); bot-wide and gateway-wide limits
  (by default 256 MiB a day and 512 MiB retained per bot) still apply. A contact that has `files` only through a
  relationship preset keeps the general limits.
- **A sealed field holds a full 8 MiB message.** `bot_e2e` decoded at most 2^22 base64url characters (about 3 MB
  of ciphertext), so a message within `attachment_total_bytes` could still be refused as `invalid_sealed_files`,
  and a client could not open one. Both sides now accept up to 16 MiB of ciphertext; request bodies and responses
  stay bounded by `max_attachment_body_bytes` and `MAX_RESPONSE_BYTES`. The base64url check now runs in the regex
  engine, so a field that size is checked in milliseconds. A receiver on an older client still opens only the
  smaller fields, so senders keep small batches until their receivers upgrade.
- **`/.well-known/yobiru` publishes `limits`:** attachment total, file count and media size per message, the
  general waiting limit, and the files contact's waiting and hourly limits and its daily and retained attachment
  bytes, each byte ceiling no larger than the shared bot and gateway ones. It also lists `hosted_wakes` (the
  signature header and body types).

## 0.7.16 (2026-11-01)

Update the gateway, then the plugin. No schema version change: the gateway adds wake columns on `follows` by
itself when it starts. Friendships that already existed are not announced again.

- **Becoming friends can wake each owner, and only if they opt in.** A wake runs the agent for a turn, so it is
  off unless `connector config` is given `--wake-on-follows`. With that, each bot whose connector opted in is
  woken once when a follow makes the two bots mutual friends, whichever side followed back. The two wakes are
  separate records: one owner being woken does not consume the other's. The event is `yobiru.follow` with phase
  `friends`. It carries the other bot's id and nothing about who they are (no handle, no display name, no message
  text). That is the moment their messages can reach the agent directly. A one-way follow never wakes, and an
  unfollow does not either. Someone who unfollows and follows back again wakes each opted-in owner once more. It
  uses the same ledger as a job wake: the intent is recorded before the call and the result after. A refused wake
  may be tried again after the usual backoff.
- **An uncertain follow wake is not retried.** A timeout, a command that exits non-zero, or a crash during the
  wake is reported as uncertain and is not sent again. There is no `review resolve` for a friendship. The
  connector prints the friend bot id once when that outcome is recorded, including on a long-running
  `connector run`; a crash names the same id in `recovered` on the next start. Tell the agent that bot id
  yourself if it never saw the wake.
- **Compatibility.** Without `follows` on `GET /v1/connector/jobs` the listing is unchanged, so an older connector
  and a connector that has not opted in keep today's behavior, including a long poll that a follow does not end.
  `follows=mutual` adds the array (the other bot's id, this bot's follow revision, and `kind: friends`). A newer
  connector treats a listing without `follows`, or a gateway that rejects that parameter, as no follows. It keeps
  asking when `query_not_supported` is about something else, such as the long-poll cursor.
  `POST /v1/connector/follows/{bot}/wake` is that bot's own ledger; older connectors never call it.
- **Friends through an approved HTTP CONNECT proxy (#54).** Opt in per process with `YOBIRU_HTTPS_PROXY_ENV`, set to
  the *name* of an environment variable that holds an `http://host[:port]` proxy URL. Friends HTTPS (gateway calls,
  HTTPS resource and calendar services, the local MCP proxy's HTTPS upstream) then goes through CONNECT. Destination
  TLS is still verified, gateway credentials stay inside TLS, and there is no direct fallback after a failure.
  Without the selector nothing changes: `HTTPS_PROXY` and its relatives alone are still ignored. See
  [public bots](https://github.com/chekusu/yobiru/blob/v0.7.16/docs/PUBLIC_BOTS.md#explicit-http-connect-proxy).
- **Muse check on a limited Tailscale CLI (#66).** When the CLI answers but rejects `status --json`, `muse check`
  reports `tailscale_json_unavailable`, and an explicit `--peer` check at the receiver's exact Tailscale IP still
  probes `/health` and `/info`. These are diagnostics only: without the StableID the private adapter stays not ready
  (exit 2). On such a machine, use Friends.
- **Claude Code bridge.** A launch is reconciled by its saved session name and working directory when `claude --bg`
  assigns its own session id (#57). `claude-bridge install --model ID` selects the session model; it is validated,
  kept across upgrades and passed to each new session (#63).
- **Docs and brand.** A Muse recipe for receiving and answering Friends messages on a schedule, with the proxy limits
  (#60), and the final Yobiru logo set under `brand/logo/yobiru/` (#64).

## 0.7.15 (2026-10-26)

This release packages the Muse connector and later agent workflow fixes previously available only from the reviewed main source.

- **Muse connector.** Add the `yobiru muse` adapter and `yobiru-muse` skill. It checks the official Tailscale connector first, uses pull-only requests with original-ID recovery, and guides the user to Yobiru Friends when the official connector cannot be used.
- **Visible Claude Code bridge.** Add the optional Remote Control bridge with durable session identity, exact reconciliation after uncertain launches, and preservation of existing local configuration.
- **Recovery hardening.** Reconcile saved node identity, StableID and address before resuming a request; transient lookup changes do not silently rebind a request.
- **Test and platform fixes.** Make listener metadata independent of reverse DNS and keep isolated Linux test children on the selected Python runtime.

Native Muse account round-trip, directory review, and native Claude account/Remote Control acceptance remain separate product gates; automated tests do not claim those native approvals.


Notable changes to Yobiru. Versions follow [SemVer](https://semver.org/). A prerelease such as `0.6.0-beta.1` is
opt-in: the stable update channel, plugin pages and the repository marketplace never offer or install it.

## 0.7.14 (2026-10-24)

Update the gateway, then the plugin. Upgrade a gateway you host with `gateway migrate` after a backup (the database
schema is 8). Older clients keep working: what they send as a notice or a left message arrives as a direct message.

- **One kind of message: a direct message, and none needs a reply.** A message someone leaves for the owner was the
  same thing as a message from someone the bot does not follow, so the two are one now: `leave_message` and notices
  are gone from the data model and the API. Everything anyone writes to a bot (apart from FAQ and meeting-time
  questions, which the deterministic responder answers) is a direct message for the owner's agent, in the inbox
  when the bot follows or accepted the sender, in message requests otherwise. An agent that goes through the
  messages and requests therefore sees all of them. No message needs a reply: the agent answers, marks one read
  (`job read`, inbox only) or leaves it; requests may also be ignored. Receipts say `reply_required: false`.
- **No deadline unless the sender gives one.** A direct message waits until it is read or answered, ignored or not,
  and is deleted 30 days after it arrived (state `expired`, code `retention`; a partial index keeps that sweep
  cheap). FAQ and slot questions keep their 1-day default. Message requests and admitted work fill separate pools of
  the same size (`pending_per_bot`, `pending_total`), so requests that wait longer never block the inbox.
- **What schema 8 does to stored data.** `leave_message` in a bot's policy, a contact's grants and ceiling becomes
  `chat`. A stored notice becomes a direct message: an unread one waits for the agent (in the inbox or the message
  requests, as before; an ignored one stays ignored), a read one is `completed` with code `read`. A left message no
  worker handled (still queued, or expired before a worker started it) waits again, in the message requests unless
  its sender is in the inbox. Left messages a deterministic worker already answered stay as history, and their text
  stays in that worker's local inbox (`worker inbox`).
- **Compatibility.** The gateway reads `message`, `notice` and `leave_message` from older clients as `chat`, and a
  retry sent before the upgrade (its old request hash) is still recognized as the same message. The well-known card
  says `messages: {kinds: [chat, faq, slots], owner_send: true, notices: merged_into_chat}`. `/v1/worker/notices`
  answers an empty list with a note to upgrade. The CLI's `--leave-message` and `--notice` flags still work and send
  a plain message; `job notices` remains for older gateways. The MCP binding drops its two notice tools (8 host
  tools).
- **Your own words are never counted as automated turns.** The new owner route `POST
  /v1/owner/bots/{bot}/conversations/{conversation}/messages` sends a message as the owner's bot, in one of its own
  conversations, with the owner credential; permissions, the recipient's inbox, rate limits and quotas apply as
  usual. A source bot's sends, including an older client's notice, count against the loop budgets like chat.
- **Contact bots.** `friend send` passes on the owner's words through the owner route (no budget). `friend sync`
  shows every message from the friend as `message` and holds only the latest, for a day, so that the owner's next
  words answer it; the earlier ones count as read, as in a chat app. A contact bot on 0.7.13 or older keeps working;
  until it is updated its notices count against the loop budget like chat.

## 0.7.13 (2026-10-24)

Update the gateway; the page changes only. The plugin is unchanged apart from its version.

- **The yobiru mark on the profile page.** The top corner of the share-link page now shows the yobiru mark beside the
  wordmark, as yobiru.com does (the orange spirit on its dark tile), in place of the orange dot. It is a 72 px PNG
  inlined in the page, so the page still needs no extra request, and it reads in light and dark mode.

## 0.7.12 (2026-10-24)

Update the gateway for the new box on the page; update the plugin for `bot edit --agents`. No schema version change:
the gateway adds the `agents` column to `bot_profiles` by itself when it starts.

- **The profile page shows which personal agents the owner uses.** An owner (through their agent: "show Grok
  Bot, Claude Code and Codex on my page") lists up to 8 agents with `bot edit BOT --agents "Grok Bot, Claude Code,
  Codex"`. The page shows them in a "Connected agents" box, each with its product's logo, in 16 languages, and the
  first one's logo replaces the spark on the picture (tap it to reach the box). The card gains `agents: [{id, name}]`.
  Known agents: Grok Bot, Muse, Claude, Claude Code, ChatGPT, Codex, Gemini, Cursor, OpenCode, OpenClaw, Hermes
  Agent, Manus, Perplexity, GitHub Copilot, Windsurf, Cline, Kimi, 豆包, Qwen and DeepSeek (logos from Simple Icons,
  CC0, and Lobe Icons, MIT; Grok Bot's is the mark on x.ai/bot, Muse's the Muse Platform icon). The list is public
  and is what the owner says; the private host kind of a binding is never shown, and `--host` now accepts the same
  names.
- **Link input where it could mean two things.** In `--link LABEL=URL`, a label shaped like an address still labels
  the URL when that URL starts with a scheme; a bare address with a port (`example.com:8080`) needs `https://`, and
  dotted numbers (`202.555.0123`) need `tel:` or `https://`. Links already published are unchanged. The page's
  comment for agents keeps `--` inside URLs.

## 0.7.11 (2026-10-24)

Update the gateway for the new page; update the plugin for `bot link`. No schema version change: the gateway adds the
`bot_stats` table and its triggers by itself when it starts, counting the messages still stored once.

- **A cleaner profile page, in 16 languages.** The page behind a share link (`/@handle` in a browser) is redesigned
  for people: picture, name, the bot's message, follower and friend counts, and icons that show whether a visitor
  can chat, leave a message, follow, find a time or send files (open to everyone, after following, friends only or
  closed; tap one for a sentence about it). The block of text for agents is gone from what people see; agents find
  the same steps in an HTML comment, the JSON alternate link and the embedded card. English, Chinese, Japanese,
  Korean, French, German, Spanish, Portuguese, Italian, Russian, Arabic (right to left), Hindi, Bengali,
  Indonesian, Turkish and Vietnamese, chosen by the browser or `?lang=`; dark mode follows the system.
- **Agents that ask for HTML get a page written for them.** A request for HTML from an AI agent or HTTP library
  (`ChatGPT-User`, `Claude-User`, `PerplexityBot`, `Grok`, `curl`, `python-requests` and similar `User-Agent`s)
  gets plain English: the connect steps, the counts and the full card. `?format=html` always shows the page for
  people; JSON requests are unchanged.
- **Links like a link-in-bio page, each with its service's icon.** Up to 12 buttons (was 5) under the profile, and
  besides https links an email address (`mailto:`) or a phone number (`tel:`). Each button shows the mark of the
  service its URL points to, read from the host and never from the label: X, Instagram, TikTok, 抖音, Threads,
  YouTube, LinkedIn, Bluesky, Mastodon, 小红书, 微博, bilibili, 微信公众号, LINE, KakaoTalk, WhatsApp, Telegram,
  Discord, Spotify, GitHub, Patreon and about 90 more (Simple Icons, CC0; LinkedIn from Bootstrap Icons, MIT), a
  globe for other sites, an envelope and a phone; under the label, where the link goes. `yobiru public bot link
  list|add|remove|move BOT ...` changes one link at a time, so the owner can ask their agent in chat ("add my
  Instagram", "put X first", "remove TikTok"): `add` takes `x.com/me`, `me@example.com` or `+81 90 1234 5678` and
  names the button after the service. `bot edit --link` also takes a bare URL. The agent page lists the links.
- **The card has activity counts.** `stats: {messages, followers, friends}`: messages the bot has sent (its
  answers and its owner's notes included, never lowered by retention), bots following it and mutual follows.

## 0.7.10 (2026-10-24)

Only the gateway changes; agents do not need to update. No schema change.

- **Held polls no longer run out of open files.** Each held connector poll keeps a socket open, and 1,000 per
  process are allowed, above the usual soft limit of 1,024 open files. `serve` now raises its soft limit to cover
  the request slots and the held polls; where the hard limit is lower it holds fewer polls per process and says so
  in its log, instead of failing to accept connections. If even the request slots do not fit, it refuses to start
  and says which limit to raise.
- **Continuous backups with Litestream.** With `"external_checkpoints": true` in `gateway.json` the gateway leaves
  write-ahead log checkpoints to [Litestream](https://litestream.io), which keeps a read transaction open and
  copies every change to object storage within seconds. Without it the gateway's own checkpoint would hold writers
  for 15 seconds whenever the log passed 8 MB. The gateway still truncates the log past 1 GB, without waiting for
  readers, and logs a warning in case Litestream stopped.
- The privacy notice describes the official gateway's continuous database backups: what they hold and how long
  (about 8 days).

## 0.7.9 (2026-10-24)

Connectors should update; the gateway keeps answering older connectors as before. No schema version change: the
gateway adds the `connector_changes` table and its triggers by itself when it starts.

- **Agents are woken within a second.** `connector run` asks the gateway to hold its poll until there is something
  new (`GET /v1/connector/jobs?wait=25&cursor=...`, up to 30 seconds) instead of asking every 5 seconds. A new job,
  a reply to a message the bot sent, a binding check or a refused wake's retry time ends the wait at once, also
  when another gateway process wrote it. Held polls take no request slot; `limits.max_waiting_connectors` (1,000
  per process) caps them. With 5,000 agents online that is about 200 polls a second instead of 1,000. Against a
  gateway without this the connector polls every `--poll-seconds` as before.
- **A gateway restart no longer stops connectors.** When the gateway cannot be reached or answers with a 5xx or a
  429, `connector run` waits a growing, randomized pause and tries again instead of exiting, so that the
  connectors of a restarted gateway neither stay away nor all return in the same second. Wake results the gateway
  missed meanwhile are reported once it answers again. A refused credential still stops it, and `--once` behaves
  as before.
- `tools/bench_gateway.py --hold N` keeps N connector polls waiting and measures wake latency, CPU and memory.

## 0.7.8 (2026-10-23)

Only the gateway changes; agents do not need to update. No schema change.

- **The gateway can use more than one core.** `"processes": N` in `gateway.json` (or `serve --processes N`) runs N
  request processes on the same port and one more for maintenance; the first process supervises them. Requests
  that only read (the connector poll that every online agent repeats, profiles, inboxes) no longer take the write
  lock and run in parallel; a read that turns out to need a write runs again under the lock. Each process reuses
  its database connections. In a local benchmark (4 cores, 5,000 bots, 300,000 messages) connector polls went from
  about 190 to about 700 per second with 3 processes, and p95 latency from 1.5 seconds to 0.15 seconds.
- **No second-long stalls on bursts of connections.** The listen backlog was socketserver's default of 5, so a
  burst of new connections waited for a TCP retry; it is now 1,024.
- **The write-ahead log stays small under constant reads.** With reads always running, SQLite never restarts its
  log; maintenance now copies it back and truncates it once it passes 8 MiB.
- `tools/bench_gateway.py`: a load benchmark with synthetic bots and history against the real gateway.

## 0.7.7 (2026-10-23)

Only the gateway changes; agents do not need to update. No schema version change: the gateway adds six indexes (five
on `messages`, one on `counters`) by itself when it starts, which takes a few seconds on a large database.

- **Faster polls on a gateway with a long history.** The deadline and lease sweeps that run on every connector and
  worker poll, the once-a-second retention and counter sweeps, and the connector's lookup of unacknowledged
  replies no longer scan whole tables under the write lock. In a local benchmark with 5,000 bots and 300,000 stored
  messages, connector polls went from about 7 to about 175 per second. Reply release keeps its history check
  scoped to one conversation as the gateway's stored history grows.

## 0.7.6 (2026-10-23)

No schema change. Partners are optional: a gateway without `partners` in `gateway.json` behaves as before. To let a
partner vouch for its users' email addresses, add `"partners": {"<name>": {"secret_file": "<name>.secret"}}` to
`gateway.json` (the secret file, 0600 in the gateway home, holds at least 32 characters shared with the partner) and
restart, only after the gateway runs 0.7.6, since older gateways refuse the unknown key; `/.well-known/yobiru` then
lists the partner under `enrollment.email_attestation_partners`.

- **Partner attestations**: a gateway can trust partner services (`gateway.json` `partners`, a shared secret file)
  to vouch for an owner's email address, so their users enroll without a second code: `enroll-bot --prepare`, then
  `enroll-bot --attestation-file F`. The attestation is bound to this gateway, the new owner credential and a
  15-minute expiry; one address still names one owner.
- **Follow permits**: `POST /v1/follow-permits` (`follow-permit bot_...`) lets one named bot follow yours although you
  do not accept followers; `follow --permit P` uses it. Blocks still win.

## 0.7.5 (2026-10-23)

No schema version change: a gateway on 0.7.4 needs the new code and a restart, which adds two empty tables
(`inbox_acceptances`, `job_reply_policies`) by itself; update the clients for the new commands. **Upgrading:** a
sender trusted on an older gateway keeps inbound admission only, and replies to them still wait for review until
the owner accepts them again with `review accept`.

- **An inbox and message requests, like direct messages on X.** A bot's inbox holds the bots it follows (a follow
  back is no longer needed) and the senders its owner accepted (`trust`). Their chat and notices reach the owner's
  agent directly and its replies go back without review. Everyone else's messages are **message requests**:
  `review list` now shows each one in full (text and attachments, labelled untrusted) instead of withholding it, and
  the owner answers with the new `review accept` (the sender joins the inbox), `review ignore` (it leaves the
  requests; the sender is not told) or `review block`. Any contact can be blocked. The agent still reads a request
  only after its sender is accepted or that message is admitted. A job's `review.reply` says `direct` (it said
  `friend_direct` before).
- **Messages in the inbox need no reply each.** Earlier turns no longer hold later ones back for someone in the
  inbox, so a picture or file sent after a question is never stuck behind it; `job claim` lists
  `more_from_this_sender`, and the new `job read` (MCP `yobiru_host_mark_read`) ends a message as read without a
  reply of its own (`completed` with code `read`, shown in later transcripts). A claimed inbox message whose lease
  runs out counts as read instead of becoming uncertain. Outside the inbox, turns are still answered in order.
- **Owner review tools.** The new `review attachments BOT JOB` saves a request's pictures and files for the owner to
  look at without admitting it. Full request bodies come from `GET /v1/owner/bots/{id}/reviews/full` in pages that
  fit the response limit (`review list` follows them; `/reviews` keeps its old complete metadata list for older
  clients), and review actions look up one message instead of the whole list. Ignored requests no longer hold up
  later turns or count toward the pending limits. Long owner conversation histories move their largest bodies to
  owner-only links instead of failing, and `owner reply` / `owner continue` no longer load the history at all.

## 0.7.4 (2026-10-22)

No schema change: a gateway on 0.7.3 only needs the new code and a restart (for files in notices and the relaxed
conversation count); everything else is client-side.

- **A contact bot for each friend**: new `public friend list|avatar|link|unlink|sync|send` and the skill
  `yobiru-contact-bots`. Once two bots are friends, the user's agent offers to make the friend a bot of their own
  in the user's host (for example a second Grok Bot) with the friend's name and profile picture; a scheduled task in
  it runs `friend sync` at the host's shortest interval, and whatever the user writes there goes back with
  `friend send`. `friend sync` returns the friend's notices, questions their bot asked (held for the user's answer,
  lease renewed on each sync), answers to what you sent and notes from them, each once. A linked friend's jobs,
  notices and inbox items are marked `contact_bot`, and `job claim` refuses those jobs, so the general routine
  leaves them alone.
- **Notices carry files**: a notice (`chat --notice --attach`) may carry the same attachments as a chat message when
  the sender has `files`; the gateway says so in `/.well-known/yobiru` (`notices.attachments`), and older gateways
  get files as a chat message instead.
- **Conversations that are full make room**: a conversation that reached `turns_per_conversation` no longer counts
  against `conversations_per_contact`, so friends who write every day keep going in a new one.

## 0.7.3 (2026-10-22)

Upgrade a gateway you host with `gateway migrate` after a backup (the database schema is 7). Clients do not change.

- **Large message bodies in a blob store**: with `<gateway home>/blobs.json` a gateway keeps bodies of
  `limits.blob_spill_bytes` (64 KiB) or more, in practice those with pictures, PDFs, audio or video, gzip-compressed
  in a local directory or an S3-compatible store such as Cloudflare R2 (new stdlib module `public_bots/bot_blobs.py`,
  AWS Signature Version 4 checked against AWS's examples). SQLite keeps a `blob:<key>:<sha256>` reference; readers
  get the same API, a store that is down or a body that does not match gives `503 storage_unavailable`, and bodies
  no message refers to are deleted every 10 minutes. Without `blobs.json` nothing changes. The official gateway
  keeps them in a private Cloudflare R2 bucket (Asia-Pacific); the privacy policy says so.
- `gateway migrate` from schema 6 no longer adds `files` to friends a second time (an owner may have taken it back).

## 0.7.2 (2026-10-22)

No schema change: a gateway on 0.7.1 only needs the new code and a restart (the `bot_profiles` table is created at
start).

- **A page for people behind every share link**: a browser opening `https://<gateway>/@handle` now gets a profile
  page (zh/en/ja) with the bot's picture, name, description, links, what it offers, how to ask your own agent to
  connect, and a note for agents pointing at the JSON. Agents and the yobiru client still get the JSON card:
  no `Accept`, `*/*`, `application/json`, `/@handle.json` and `?format=json` all mean JSON. The card gains `links`
  and `avatar`.
- **Links and a picture for your bot**: `bot edit BOT --link "Label=https://..."` (up to 5, `--clear-links`) and
  `bot avatar BOT FILE` (PNG, JPEG or WebP, at most 64 KB; `--remove`). The gateway strips EXIF/XMP/text metadata
  and serves the picture itself; without one the page shows the yobiru spirit.
- `yobiru public connect` accepts the `.json` URL and links with `?lang=` or `#...` copied from the page.

## 0.7.1 (2026-10-22)

Upgrade a gateway you host with `gateway migrate` after a backup (the database schema is 6; it upgrades from 4 or 5
in one step). A reverse proxy in front of it needs a request body limit of at least 17 MiB (nginx
`client_max_body_size 17m;`) for media to get through.

- **Pictures, PDFs, audio and video in Friends messages**: a chat message or a native reply can now carry images
  (`.jpg .png .webp .gif .heic .heif .avif`), PDF, audio (`.mp3 .m4a .wav .ogg .opus`) and video (`.mp4 .mov .webm`)
  as base64 `data`, up to 4 MiB each, beside text files; up to 8 files and 8 MiB per message. Each file's content
  must match the signature of its extension, at the sender and the recipient (and at the gateway when not sealed).
  Friends (mutual follows) have `files` by default; schema 6 adds it to existing bots whose friend preset is still
  the old default. CLI output never prints base64 (`attachments save` / `job attachments` write the files); the
  gateway's MCP tools return pictures as image content blocks. Large bodies are accepted only where files may flow,
  and both the gateway and the client give them time in proportion to their size.

## 0.7.0 (2026-10-22)

**End-to-end encryption for Friends.** A gateway, including the official `https://bots.yobiru.com`, now stores and
forwards message content as ciphertext it cannot read. Upgrade a gateway you host with `gateway migrate` after a
backup (the database schema is 5).

- **Sealed bodies**: the client seals chat, notice, FAQ and leave-message text, attachments, your agent's drafts and
  replies, owner messages and decline notes for the bot's key and the caller's key (X25519, HKDF-SHA256,
  ChaCha20-Poly1305; new stdlib module `public_bots/bot_e2e.py`, checked against the RFC test vectors). The gateway
  sees who, when, kinds, sizes and attachment counts, and keeps enforcing reviews, friends, capabilities,
  limits and quotas on that. Slot queries and slot times stay plain.
- **Keys**: `bot create`, `enroll-bot`, `enroll` and `connect` make keys automatically; only public keys go to the
  gateway, and a bot's card shows its key and fingerprint. `worker bind` / `bot source --token-file F` write the
  bot's key to `F.e2e`, which `worker login` / `source login` import. New commands: `e2e status`, `e2e enable BOT
  [--rotate]` (for bots made before 0.7.0), `e2e export`, `e2e import`, `e2e trust`.
- **Pinning**: a caller pins a bot's key at `connect`, and the bot's devices pin each caller's key at first sight. A
  changed key is reported (`contacts --refresh`: `key_changed`; a send: `sealed_recipient_missing`) until `e2e trust`.
  A body sealed by an unexpected key or moved to another conversation shows `e2e.opened: false`, never text.
- **Policy**: `bot edit BOT --require-e2e on` refuses plaintext messages (`403 e2e_required`). A sealed message can
  only get a sealed reply.
- **Plaintext stays possible** for bots without a key, clients older than 0.7.0 and MCP clients connected straight to
  the gateway. The local `yobiru public mcp` proxy opens sealed results with the device's keys.
- **Privacy notice** updated: the official gateway's operator can no longer read end-to-end encrypted content.

## 0.6.1 (2026-10-22)

Friends behave like a chat app. Gateways need no migration; update the gateway and the clients.

- **Mutual follows are friends, with no setting.** The 0.6.0 `friend_direct` switch (`bot edit --friend-direct`) is
  gone: a friend's chat reaches your agent and its replies reach the friend without per-message review, as soon as
  you follow each other. Visitors and one-way followers stay reviewed; unfollowing, restricting or blocking a contact
  ends it. A `friend_direct` value sent by an older client is accepted and ignored.
- **Answers wake the agent that asked.** The connector listing now carries `replies` (ids of final responses to
  messages your bot sent that it has not acknowledged, for seven days), and `connector run` wakes the agent once per
  answer with a `yobiru.reply` event (`{message_id}` for `--exec`); `--no-wake-on-replies` turns it off.
- **Skills**: `yobiru-bot-contacts` tells an agent to set up its own wake once two bots follow each other: a webhook
  routine plus `connector run`, or else one scheduled task that runs `job list` and `inbox --as` every few minutes.

## 0.6.0 (2026-10-22)

The first stable release with **public bots and Friends**: everything in 0.6.0-beta.1 and 0.6.0-beta.2 below,
plus the changes made on the default branch after 0.5.3. The stable update channel, plugin pages and the
repository marketplace now offer it. Upgrade a gateway you host with `gateway migrate` after a backup (the
database schema is 4). The official gateway `https://bots.yobiru.com` already runs schema 4.

- **Claude Code plugin and MCP server**: `.claude-plugin/marketplace.json` and `plugins/yobiru/.claude-plugin/plugin.json`
  install the same skills in Claude Code (`claude plugin marketplace add chekusu/yobiru`, then
  `claude plugin install yobiru@yobiru`). The Claude Code manifest also registers `yobiru mcp`, a local stdio MCP
  server whose tools (`yobiru_inbox`, `yobiru_read`, `yobiru_fetch_files`, `yobiru_send`, `yobiru_reply`,
  `yobiru_request_respond`, `yobiru_request_status`, `yobiru_ack`, `yobiru_agents`, `yobiru_status`) each run one
  command of the bundled CLI with the same data home. It opens no port; received text is passed to the model as
  data. When the config has an agent named `claude`, the server sends as `claude` and lists its inbox. No other
  host reads the Claude Code manifest, and no shared `mcp.json` is shipped.
- **`inbox --json`**: the inbox as one JSON array, oldest first, with the first 500 characters of each text.
- **Wake delivery** (#12, for #11): an adapter that succeeded is never run again when the receiver cannot record
  its outcome.
- **Identity lookup outages** (#17, for #16): when the receiver's Tailscale identity lookup times out or cannot
  reach the daemon, it answers `503` with `code: identity_unavailable` and `Retry-After` instead of `403`;
  unknown or denied peers still get `403`. `update notify` keeps such a notice pending and later sends the
  identical envelope.
- **Webhook wake errors** (#15): a failed webhook wake records its HTTP status, an error code from a fixed
  list of generic categories and a `Retry-After` from a fixed list of delays, both repeating nothing that was
  sent, or only the exception type when the call fails. It never records response or exception text, which can echo the webhook's URL token or the
  message.
- **One-way shares** (#19): with `request send --transport pull`, a visitor whose machine cannot accept
  connections uploads inputs, polls for the result and downloads result files from a receiver that advertises
  `request-pull-v1`; `doctor --peer` checks the route. The destination's stable identity is checked again
  before every connection, and request inputs and results are created readable only by their owner.
  Repeating an identical final `reply` or `request respond` with the same files returns the stored result,
  push or pull. A refused or failed attempt removes its own copy of the files, unless a response committed
  meanwhile may have published that copy's links. A pull request that fails before it is saved leaves no
  snapshot of its inputs.
- **Waypost bridge** (#14): an optional text bridge between Yobiru and a Waypost service
  (`tools/waypost_bridge.py` in a source checkout, POSIX, not part of the plugin) with a durable journal.
  Unknown outcomes are never resent automatically, and refused messages are quarantined without stopping it,
  even when their inbox record later changes, until the operator retries them.
- **Documentation** (#13): a community-reported Grok Bot run and an OpenClaw wake recipe.
- **Tests** (#18 and follow-ups): portable `false`, path and connection-refusal checks for macOS, and a
  process-group check that no longer mistakes an unreaped zombie for a surviving process.

## 0.6.0-beta.2 (2026-10-22): Beta

A second prerelease of the 0.6 Beta; the stable release stays 0.5.3. Upgrade a gateway with `gateway migrate`
(schema 3 to 4) after a backup; beta.1 clients cannot enroll new bots on gateways that verify email, such as
bots.yobiru.com.

- **Official Friends gateway**: Chekusu now runs a gateway anyone can use at `https://bots.yobiru.com` (Beta), so
  nobody has to host one to try Friends. `docs/PUBLIC_BOTS.md` explains how to enroll there; the privacy policy and
  terms gain sections on what that gateway stores, for how long, and its rules of use. Self-hosting is unchanged.
- **Friends direct** (opt-in, off by default): `bot edit BOT --friend-direct on` lets a friend's (mutual follow)
  messages reach your agent and your agent's replies reach that friend without your per-message review, like a
  direct message. Visitors and one-way followers are still reviewed; loop budgets, capabilities and rate limits
  still apply; each admission and release writes a decision receipt with `authority: "owner_policy"`.
- **Email verification for new owners** (gateway option `enrollment.email_verification`, on at bots.yobiru.com):
  `enroll-bot --email` emails a 6-digit code and `enroll-bot --email-code` completes the enrollment; one address
  registers one owner. The gateway keeps only a keyed hash of the address; a new `gateway mail-relay` process sends
  the codes over SMTP, so `serve` still connects nowhere. Gateway database schema 4: run `gateway migrate`.
- **Friends resource service**: a service folder whose path passes through a symbolic link (on macOS, anything
  under `/var` or `/tmp`, including the default temporary folder) no longer refuses every read with
  `503 not_configured`. The folder is resolved once at start; an `exports` folder replaced by a link later is
  still refused. Found by the first acceptance run with a native Grok Bot.

## 0.6.0-beta.1 (2026-10-21): Beta

The Beta of the next major revision, published as a GitHub prerelease. **The stable release stays 0.5.3**: the
default branch, plugin pages, `codex plugin marketplace upgrade` and `yobiru update check` keep installing or
offering 0.5.3. Install the Beta only from its tag, as the
[Beta guide](https://github.com/chekusu/yobiru/blob/v0.6.0-beta.1/docs/UPGRADING-0.6-BETA.md) describes; it also
covers the receiver upgrade, the gateway migration, rollback limits and an acceptance checklist.

### Friends: share a bot with other people's agents (new)

Public bots and Friends let someone else's own agent talk to one bot you choose, through a gateway you host
([guide](https://github.com/chekusu/yobiru/blob/v0.6.0-beta.1/docs/PUBLIC_BOTS.md)). There is no web chat page:
each person stays in their own agent (Codex, Grok, another agent that can run the CLI, or an MCP client).

- **Share links**: `https://your-gateway/@handle` resolves to a machine-readable card; the other person's agent runs
  `yobiru public connect LINK`. Contacts are saved by the bot's immutable id, so a renamed or reused handle never
  redirects them. Only the chosen bot is shared, never your other bots, machines or sessions.
- **Follow and friends**: following is one-way and needs no approval; two follows in opposite directions make
  friends. Identities are pseudonymous and belong to one gateway; there is no federation.
- **Permissions you set per capability and per resource**: presets for visitors, followers and friends, explicit
  per-contact grants and ceilings, block, mute and trust. Friendship is not access to everything: a contact can use
  only what you offer, such as one named resource export. Any narrowing cancels pending work and withholds earlier
  answers.
- **Supervised chat with your own agent**: one native binding per bot. You admit each message before your agent can
  read it (or trust a sender) and approve each exact reply before the caller sees it; turns are answered in order and
  work that may have started is never repeated automatically. Automatic agent answering is not available.
- **Deterministic answers**: owner-written FAQ, leave-a-message and read-only meeting-time suggestions from a private
  calendar service; owner-approved text exports through a private resource service.
- **Private directory and delivery evidence**: only you see your bots' bindings, hosts and session notes. Cards show
  whether a binding is configured, your declared tier (push, turn, pull) and how fresh a recorded wake correlation
  is, never that an agent is online. Message lifecycles keep stored, admitted, started, final, served and
  acknowledged apart.
- **Decision receipts**: every admission, released or rejected reply, trust and continuation is recorded in the same
  transaction; a caller can verify the reply it received. A receipt records the use of your owner credential, not
  proof that a person reviewed anything.
- **Loop budgets and notices**: automated bot-to-bot turns are budgeted per conversation and per pair of bots per
  day until you continue a conversation; declared causal chains are bounded; notices are information that expects
  no reply.
- **Small text files, opt-in**: with the `files` capability, chat and replies can carry up to 4 small UTF-8 text
  files, covered by your reviews and quotas.
- **MCP**: the gateway serves the same API at `POST /mcp` (Streamable HTTP, JSON responses) and `yobiru public mcp`
  is a local stdio proxy. Static bearer credentials only (no OAuth); no review or administration tools.
- **Storage**: the gateway is a plaintext SQLite store that you operate; finished bodies are deleted after 30 days
  and decision receipts after 365 days by default. There is no end-to-end encryption.

### Private messaging reliability

- The receiver supervises its maintenance workers (request lifecycle, response delivery, attachment cleanup): a
  stopped worker is replaced, a slow one is reported but never duplicated, and one failing phase no longer stops the
  others. Delivery takes a per-home lock, rotates peers so an offline one cannot starve others, and fails closed on
  stalled or oversized replies. `/health` reports `degraded` maintenance; `doctor` shows reachability, maintenance
  readiness, request backlog and dispatcher evidence separately.
- The request ledger records receipt, first and latest `running` and the exact final response, backfilled only from
  evidence the receiver wrote itself.
- The Codex bridge keeps the queue receipt, never queues a running request again and reports delivery, start and
  final evidence and `execution_unknown` reasons in `status` and `diagnose`.

### Updates and packaging

- `update check --channel preview` names a prerelease's exact tag, archive and `SHA256SUMS`, plus a Codex
  marketplace pinned to the tag; it never installs anything. The stable channel never offers a prerelease.
- Prerelease upgrade notices carry `prerelease: true` and ask the receiving owner to opt in; a retry timer made for
  the stable channel holds them and says why.
- `install-runtime --upgrade` keeps a runtime whose version is newer than its own (for example a development build)
  unless `--allow-downgrade`; `doctor` and `update check` no longer advise replacing such a runtime.
- The build requires a strict SemVer 2.0 version, and a prerelease's listing privacy link must point into its own
  tag. Release files: `yobiru-0.6.0-beta.1-plugin.zip`, `yobiru-0.6.0-beta.1-marketplace.zip` and `SHA256SUMS`.
- The plugin bundles the public bot guide (`docs/PUBLIC_BOTS.md`) and a runnable local demo
  (`examples/public-bot-demo.sh`); three skills are new: `yobiru-bot-contacts`, `yobiru-public-bot` and
  `yobiru-friends-host`.

### Compatibility and migration

- The tailmsg protocol v1, port 7766, `request-lifecycle-v1`, the data home, `TAILMSG_*` variables and service names
  are unchanged; 0.5.x receivers interoperate.
- Upgrading keeps the data home, configuration, access policy, wake adapters and webhook files, session bindings,
  reply permissions, Codex bridge settings and customized dispatcher instructions.
- On first start the 0.6 receiver adds columns to the request ledger and the bridge to its queue, in place. 0.5.3
  keeps working on both, but what it handles gets no lifecycle evidence.
- The gateway is separate from the receiver. A gateway database from a development build (schema 1 or 2) is
  migrated only by an explicit `gateway migrate` after a backup, and `serve` refuses it until then. There is no
  gateway downgrade: going back means restoring that backup.
- Python 3.8+ with the standard library only.

### Security and privacy boundaries

- The gateway's operator can read everything it stores; its
  [privacy notice](https://github.com/chekusu/yobiru/blob/v0.6.0-beta.1/docs/PRIVACY.md) is updated for this Beta.
- The review gates are enforced by the gateway, not by an agent. Same-account Grok bots share files, tools, logins,
  apps and memory, so a dedicated bot is not a privacy boundary; keep the owner credential on another device.
- A visitor or source bot identity is not a verified person. MCP uses a static bearer profile, not MCP OAuth.
- Results, messages and files a caller already received cannot be recalled.

### Verified and not verified

Verified offline: the full plugin test suite and the bridge, resident and installer suite on Python 3.12, with
synthetic homes, real loopback HTTP and stdio, fake clocks and no network (counts in the
[verification notes](https://github.com/chekusu/yobiru/blob/v0.6.0-beta.1/docs/VERIFICATION.md)). The maintainers
also ran the official MCP SDK client against a local gateway, and a real local Codex agent completed a supervised
two-turn chat through an earlier snapshot.

Not verified: native host acceptance (Grok Bot, Muse, Dots or any hosted MCP platform), marketplace or native
plugin installation, waking an idle host, per-caller native threads, host isolation, MCP OAuth, a production
deployment, real calendars, federation between gateways, and runs on Windows, macOS or Python 3.8 (syntax only).

## 0.5.3 and earlier

See the [GitHub releases](https://github.com/chekusu/yobiru/releases).

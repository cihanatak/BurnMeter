# Changelog

## [0.3.11] — 2026-12-31

### Fixed
- **A virus scanner no longer holds up every refresh.** Some scanners check a file when a
  program opens it after a change, and the program has to wait. With Kaspersky one 121 MB
  chat log took over 90 seconds each time, so every refresh waited that long while the chat
  was in use. Burnmeter now opens such a log once and keeps it open: refreshes of that log
  went from about 100 to 2 seconds. While it is being opened, that chat shows its last known
  figures and the header says "1 chat catching up"; everything else is up to date. The first
  time a slow log is found, one refresh still waits.

## [0.3.10] — 2026-12-30

### Fixed
- **Codex cost was about 28% too high with GPT-6.3 Astra.** The model came out after 0.3.9
  and was priced like GPT-6 Astra, with cached input at 2.5 times its real price. It has its
  own row now, as do GPT-6.2 Astra and Sol, GPT-6.2 Cyber and the law and healthcare
  variants. The next unlisted version of a model is priced like the newest one before it.
- **Long Codex prompts are priced as OpenAI bills them.** Above 272,000 input tokens the
  whole request costs about twice as much; Burnmeter used the short-prompt price for all of
  them. This covers GPT-5.4 to GPT-6.3.
- **Prices checked again on 30 December.** Claude Opus 5.6 and Sonnet 5.6 are no longer
  marked as estimates. GPT-5.6 Sol is $5 in and $30 out, GPT-6 Rosalind $10 and $50.
- **The Codex limit card names the limit you have.** Codex Pro now has one weekly limit;
  the card called it the 5-hour limit and showed a weekly limit at 0%. The card goes by the
  length Codex logs, shows only limits that exist, starts from 0 once a limit has reset, and
  names your plan. Limit alerts follow the same rules.
- **Codex totals say "last 90 days".** Codex chats you haven't used for 90 days are not
  read, but the cards said "all-time".
- **Model split adds up.** The total left out every model after the eighth, and Opus 5.5
  and Opus 5 had the same color.
- **"Your heaviest week" could be lower than this week.** It was never your heaviest, only
  a heavy one. It says so now.

### Changed
- **A refresh calculates faster on a big history, and leaves the computer alone.** With
  340,000 calls the calculation went from about 60 to 17 seconds, because `git log` runs
  once per repository instead of once per folder and chat names are kept between refreshes.
  Reading the logs, the other part of a refresh, takes as long as before. Burnmeter now rests
  at least 1.5 times as long as a refresh took, and refreshes run at low priority on Windows.
- **The first report of a new install comes sooner.** It reads the end of long logs instead
  of all of them, and the names of your newest chats first.
- **Tidier dashboard.** Menu labels, table numbers and times are no longer cut off; cards in
  a row end on one line; the needle no longer crosses the number; the menu fills the window
  at every zoom level and charts stay inside their cards on large monitors.
- **Updates can only be started on the computer Burnmeter runs on,** also when the
  dashboard is opened to the network with `--host`.
- The Windows app runs on Electron 45.8.3, with its browser security fixes.

## [0.3.9] — 2026-11-12

### Fixed
- **Codex logs that Codex has compressed are read again.** Since Codex 0.164, older
  session logs are stored as `rollout-*.jsonl.zst`. Burnmeter read only `.jsonl`, so most
  Codex history dropped out of the dashboard. Both forms are read now. On Python older
  than 3.14 this needs `backports.zstd`, which is installed with Burnmeter and is its one
  dependency. If a compressed log cannot be read, the footer says how many.
- **The gauge compares like with like.** "Your typical" and "your heavy" were the cost of
  a 5-hour block divided by five, whichever window the needle showed, so anyone who works
  in short bursts sat past the end of the dial. Each window (5 minutes to 48 hours) now
  has its own zones, measured the same way as the needle, from the times you were working
  in the last 90 days.
- **Burnmeter no longer guesses your plan.** The guess came from token counts and said
  "Max 20×" for almost everyone. Claude Code does not write the plan to its logs, so the
  Share card leaves the plan price for you to fill in, and a new install uses one starting
  scale until it has about a week of your own history. `--plan` takes `pro`, `max` or
  `ultra`.
- **Prices.** Added Claude Fable 5.2 and Mythos 5.2 ($8 in, $40 out per million tokens),
  which were priced as Fable 5.1, 25% too high. Every OpenAI model on OpenAI's price page
  has its own row (GPT-5 to GPT-6.1, `gpt-6.1-sol` included). Before, every id containing
  "codex" shared one price. A model that is not on the price page is priced like its
  nearest listed model and marked as an estimate.
- **Weekly pace counts calendar days.** It added up the last seven days that had any
  usage, so someone who works one day a week looked far below their usual. A week within
  25% of your usual now reads as a typical week.
- **A record dated in the future no longer takes over the current 5-hour block.** Records
  stamped more than five minutes ahead are left out.
- **A damaged cache file no longer stops the dashboard.** It is rebuilt. One malformed
  line in a Codex log no longer hides all Codex data. Log lines with a numeric or missing
  timestamp are kept; they were dropped or dated 1970.
- **Logs outside `~/.claude` and `~/.codex` are found.** Burnmeter reads
  `CLAUDE_CONFIG_DIR` (one folder or several), `~/.config/claude` and `CODEX_HOME`.

### Changed
- **Updating a pip install takes the published release.** The one-click update installed
  whatever was on the main branch and ignored a failure. It now installs the release it was
  told about from PyPI, falls back to that release's tag, and writes the reason to
  `~/.burnmeter/update_error.log` if neither works.

## [0.3.8] — 2026-11-01

### Added
- **Share your month.** A Share button in the top bar draws a card of your usage: what
  your tokens would have cost at API list prices, set against what your plan costs, with a
  bar per day. Pick the last 30 days, this month, last month or all time. Copy it, save it
  as a PNG or post it on X. It holds totals only (no project names, prompts or code).
  Nothing leaves your machine unless you click Post on X, which opens a draft post on
  x.com with the card's text.

### Changed
- **The license file is the plain AGPL-3.0 text**, so GitHub shows the license. The
  commercial-license notice moved to `LICENSING.md`. Pull requests now ask for a one-time
  CLA, and the tests run on Windows, macOS and Linux.

## [0.3.7] — 2026-11-01

### Added
- **The burn-rate gauge reads 12, 24 and 48 hours.** Its windows went from 5 minutes to
  6 hours; they now also cover the last half day, day and two days.

### Fixed
- **Burnmeter opens on your figures at once.** Every launch read what changed in your
  logs and rebuilt the report before showing anything: 45 s behind a loading card on the
  maker's PC. It now keeps its newest report on disk and opens on it in under a second,
  marked "as of 02:45 · updating…", until the fresh one is in (48 s on that PC). Until
  then the needle, today and this 5-hour block read "…", since they'd be from your last
  visit.
- **A fresh install shows something at once.** Burnmeter reads every log once after
  it's installed, and the page waited on that read: after 45 s it gave up and showed
  "failed to load: signal is aborted without reason" until the read was done, minutes
  later on a big history. It now opens on a loading screen that counts the logs and GB
  read and the time left, shows your last 24 hours while the rest is read, and fills in
  the totals, charts and older chats when it's done. On the maker's PC (7.9 GB of Claude
  Code logs): the loading screen in 4 s, the last 24 hours in 12–16 s, everything in
  about 2 min.
- **The first read is twice as fast.** Each log line was decoded four times, now once:
  the maker's 7.9 GB took 66 s to read instead of 145 s, with the same records.
- **Quitting during the first read keeps what was read.** It's saved every minute, so
  the next start goes on from there instead of starting over.
- **The statusline doesn't tie up the server during a first read.** Each call waited
  for the read to finish; the CLI now works it out itself until it's done.

## [0.3.6] — 2026-10-30

### Fixed
- **One-click update now runs the installer.** In 0.3.5 the Update button closed
  Burnmeter and nothing else happened. The update command reached Windows' cmd with
  its quotes escaped, so cmd could find neither the installer nor the app to reopen.
  The fix ships in this version, so 0.3.5 has to install 0.3.6 once by hand: run
  `BurnmeterSetup.exe` from this release. Updates from 0.3.6 on are one click.
- **The Chats page reaches every chat.** It stopped at 60 rows with no way to see the
  rest (60 of 195 on the maker's PC). It now shows 60 and a "Show all" button, and
  "Most $" ranks every chat, not only the newest 200. The table also fills the window:
  a later style rule held it to 320 px, about four rows. Costs of $10,000 and up are no
  longer cut off ("$10,4…").
- **The live card shows every chat that's running.** It had one row per model, so four
  chats on Opus 5.5 made one row, named after whichever chat wrote last and costed at
  all four. It's now "Live chats", with a row and a rate for each chat.
- **Chat titles are back on Windows.** The Claude desktop app moved its session list to
  `%LOCALAPPDATA%\Claude-Data`, so Chats, Recent activity and the live card showed
  folder names ("repo", "ClaudeWorkspace") instead of the titles in the app. Burnmeter
  reads the new place too.
- **Pro sync says why it stopped.** A refused push or pull used to fail silently. The
  Pro bar now shows when this device last synced, or why it couldn't: no Pro plan,
  an unverified email, the daily quota, the network, or a session that ended.
- **A killed server's build worker kept running** for minutes at 1.2–1.8 GB, and its
  temp files were never deleted. The worker now exits with its server.
- **The gauge's "your typical" label** read "ypical"; it now stays on the canvas.
- **The macOS release** gets its versioned dmg (`Burnmeter-0.3.6.dmg`) as well.

### Changed
- **Pro sync pushes only what changed.** It pushed every 60 s. It now checks every
  10 minutes, pushes a changed snapshot (and one every 6 hours), never twice within
  5 minutes, and doesn't pull while the window is hidden. The device name travels
  inside the encrypted snapshot only. "Online" means synced in the last 25 minutes.
- **Firebase gets a key derived from your Pro password, not the password.** An
  account made before 0.3.6 moves over at its next sign-in. Firebase then signs the
  account's other devices out, and they need 0.3.6 to sign back in.
- **Electron 45, with a hardened shell.** A splash shows while the server starts,
  the server is restarted if it stops, and navigation, permissions and page content
  are locked to the local dashboard. `npm audit` went from 18 findings to 0.

### Added
- **`firestore.rules`**, which keep sync to verified Pro accounts, cap a snapshot at
  256 KiB and allow one update per device every 5 minutes, with 50 tests that run on
  Google's rules engine. They take effect once deployed (`docs/FIRESTORE_RULES.md`).

## [0.3.5] — 2026-10-29

### Fixed
- **Claude 5.5 models were billed at older rates.** Opus 5.5 was priced as Opus 5,
  so its cache reads, the bulk of a Claude Code bill, cost 2.5x. Sonnet 5.5 cache
  reads cost 2x, and Haiku 5.5 was billed at Haiku 4.5 rates (10x). Model ids now
  match exactly. Haiku 5.5 prompts over 100K tokens bill at its higher tier, fast
  mode bills at 2x, and an unknown version is still flagged. On the maker's logs,
  October fell from $16,276 to $8,976.
- **Output tokens were under-counted by a third.** Claude Code logs a response's
  usage as it streams. Only the last line has the full count, and v0.3.4 kept the
  first. The lines of one response are now merged at their highest values. On the
  maker's logs, output tokens rose from 122.8M to 179.2M. With both fixes,
  all-time spend went from $42,141 to $35,447.
- **Days, weeks and months follow the local clock.** "Today" used to reset at UTC
  midnight, which is 03:00 at UTC+3, so it disagreed with the activity heatmap.
- **A device that stopped syncing kept adding to the fleet.** A Mac last synced in
  July still added its July burn rate, "today" and month to "All devices". An old
  snapshot now adds nothing to those three, and its card and chips show "—".
- **One-click update did nothing in the installed app.** It ran
  `burnmeter-server.exe -m burnmeter _update`, which exited at once, and the
  dashboard still said "✓ Updated" after 150 s. The app now downloads and runs the
  release installer for the version the dashboard offered. `/api/health` reports
  progress and failure, and a failed update can be retried from the pill.
- **Scanning another log tree wiped the shared parse cache.** This happened when
  running the tests or passing a second `--projects-dir`, and the next launch then
  re-read every log, which takes minutes on a big history. Entries for other trees
  are now kept, and an unchanged cache is not rewritten. The Codex cache works the
  same way.
- **Tool counts grew with uptime.** A build served from the parse cache added each
  multi-line response's tool calls again, which inflated the per-tool numbers and
  grew the cache file on every rebuild.
- **The Chats "goal" column showed "Tool loaded." or image notes.** Claude Code
  also logs request copies, meta lines and compaction summaries as user messages.
  The goal is now the first message the user typed. The model in use now comes
  first in the models column.
- **A forked or resumed session counted its tool errors twice.** Errors are now
  de-duplicated per tool call.
- **Cache savings** price each call at the rates it actually paid, including fast
  mode and Haiku 5.5's long prompts.
- **Smaller fixes:**
  - Model names keep their minor version ("Opus 5.5", not "Opus 5").
  - Model names and timestamps from synced devices are escaped before they reach
    the page.
  - The dashboard skips its charts instead of breaking when Chart.js can't load.
  - A log line stamped outside the OS clock's range no longer takes down the report.
  - The cache card counts cache writes as input, so its hit rate matches the rest
    of the dashboard. It read 100.0% next to 98.2% on the Insights page.
  - Chat costs and durations are no longer cut off: "$3,33…" now reads "$3,339",
    and a chat resumed over weeks shows its span in days.
  - The pace next to the burn gauge now uses the needle's own measure. It used to
    project a block's first minutes over all 5 hours, and could read "10.4×" next
    to a needle in the yellow.

### Changed
- **Charts work offline.** Chart.js 4.4.7 is now bundled, so the dashboard loads
  nothing from a CDN.
- **The statusline is instant while Burnmeter runs.** It asks the app instead of
  rebuilding the report: 0.5 s, against about 65 s on the maker's history. Without
  the app it reads only the last 26 hours, in about 9 s. It then blanks what
  26 hours can't show: the pace dot (⚪), "P90+", and the block when that day has
  no 5-hour pause. The line is now in English:
  `🟠 Opus 5.5 $4.20/h · block 4h24m · 0 err/24h · cache 97% · today $32`.
- The parse cache version was bumped, so the first launch after upgrading does one
  full re-read.

## [0.3.4] — 2026-09-06

### Fixed
- **Security — DNS rebinding.** `POST /api/update` treated a custom header as CSRF
  proof. That holds for ordinary cross-origin requests but not against DNS
  rebinding, where the browser makes an attacker's page same-origin and page JS
  can set any header — so a malicious tab could trigger an install and relaunch.
  The same gap left `/api/report`, `/api/records.csv`, `/api/sync/devices` and
  `/api/statusline` readable (project paths, branch names, chat titles, per-session
  cost, and for Pro users the decrypted cross-device snapshot). Every `/api/*`
  request now validates the `Host` header. Serving a LAN deliberately still works;
  `BURNMETER_ALLOWED_HOSTS` covers reverse proxies.
- **Pricing — missing OpenAI tiers.** `gpt-6-astra` was billed at GPT-5.5 rates
  (half its real cost) and the three GPT-5.6 tiers collapsed into one row, which
  reported `gpt-5.6-luna` at roughly 25x its actual price. `gpt-5.5-pro` and
  `gpt-5.4-nano` were also mispriced. Unresolved Codex turns no longer get a
  fabricated `gpt-5` id.
- **First run no longer grades absent data.** A fresh install showed a red
  "Cache hit 0.0% — low" verdict and an orange "Room to tighten per-unit
  efficiency" headline beside "No usage data yet". Zero usage now reads
  "Waiting for your first session".
- **Cost column could scroll out of view.** Long, space-free project names widened
  the projects/commits/models tables past their card. Names now ellipsize.

## [0.3.3] — 2026-09-06

### Fixed
- **1-hour cache writes were billed at the 5-minute rate.** Claude Code writes most
  of its prompt cache with the 1h TTL, which costs 2.0x input versus 1.25x, so real
  spend was under-reported (68.9% of writes in a heavy month). The parse cache
  version was bumped, so the first launch after upgrading does one full re-read.

## [0.3.2] — 2026-09-06

### Fixed
- **Sonnet 5 and Fable 5.1 were billed at their predecessors' rates.** Prices were
  looked up by family name, so a newer model in a known family inherited the older
  rate: Sonnet 5 was charged Sonnet 4.x rates (+50%) and Fable 5.1 cache reads were
  charged 4x. Price rows are now per version, verified against the providers' live
  pages.

### Added
- **Honest pricing coverage.** A model whose version isn't in the table is still
  costed at family rates, but the models card now names it, shows the spend
  involved, and dates the last price check. Models with no match are counted in
  tokens and excluded from cost — also named, instead of silently vanishing.

## [0.3.1] — 2026-07-10

### Fixed
- **Live data froze after long uptime.** One hung request could wedge the refresh
  loop indefinitely; the app looked alive while every number stood still until the
  user clicked something. Requests now time out, a stuck poll is taken over, and
  the app refreshes on wake-from-sleep, screen unlock, window focus and network
  reconnect. macOS: opted out of App Nap.
- Narrow-window topbar jitter (fixed-height header).

## [0.3.0] — 2026-07-08 — "Doors"

### Added
- **Chats view** — sessions by name, with cost and recency.
- **Alerts UI** — configure Slack / webhook / email destinations and send a test.
- **Insights** — anomalies and cost-per-commit.

### Fixed
- The Chats nav button silently did nothing (section list is now derived from the DOM).

## [0.2.1] — 2026-07-07

### Added
- Sidebar account chip (sign-in state, plan, devices).

### Fixed
- Black window on cold boot; instant first paint from cache.

## [0.2.0] — 2026-07-07 — Electron desktop app

### Changed
- **The Windows app is now an Electron shell** over the same local Python server:
  native window chrome, single instance, tray lifecycle, remembered window state,
  one-click NSIS installer. macOS remains the pip + pywebview build for now.

## [Unreleased] — 2026-05-30 (commercial transform)

### Added
- **Multi-agent**: OpenAI Codex source alongside Claude Code, with a header
  toggle (Claude Code ↔ Codex). Same dashboard, source-aware data + branding.
- **Modern dashboard** (Linear-anchored dark design system): hero binding-
  constraint ring, KPI strip with sparklines, plan-limit meters, cache-efficiency
  panel, burn-rate trend area chart, model donut, daily bars, per-project /
  per-model / recent-activity tables.
- **Burn-rate efficiency gauge** ("çok mu yakıyorsun?"): current $/hr against
  personal typical/busy/heavy reference zones + "Nx faster than your normal".
- **Codex rate-limit hero**: real per-device 5h + weekly `used_percent` from
  Codex session logs (the binding constraint on a flat-fee plan).
- **Real per-model pricing**: Opus/Sonnet/Haiku + GPT-5.5/5.4/mini/Codex.
- **Cache-efficiency metric**: real $ saved vs an un-cached run.
- **Per-project attribution** + multi-device (Syncthing) support.
- AGPL-3.0 license, README, PRICING, NAMING, CONTRIBUTING.

### Changed
- **RAM**: build now runs in a short-lived worker subprocess → server RSS
  **850 MB → ~30 MB** (bounded; OS reclaims transient parse memory). Zero
  analytics-logic change.
- Codex parser cache compacted (198 MB → 52 MB) via meta-hoisting + tuples;
  `UsageRecord` uses `__slots__`.

### Notes
- Rebranded ccmeter → **Burnmeter** — vendor-neutral (tracks Claude Code + OpenAI Codex, more agents planned). See NAMING.md.
- Costs are client-side estimates; for billing see your provider's console.

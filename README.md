# Blackjack trainer

Python 3.12+ blackjack decision training. The theory and exercises use independent,
infinite-deck draws. No third-party packages are required for terminal practice.

## Telegram bot

The bot provides long-polling startup, a main menu, saved table rules, reset/back
navigation, help, decision practice, and finite-shoe game simulation. EV-table
navigation is still pending. Practice and games use compact text cards with
suits, face ranks, and inline action buttons. Existing CLI modes remain available.

Use a Linux/WSL virtual environment (keep it separate from a Windows environment):

```bash
python3 -m venv .venv-bot-wsl
source .venv-bot-wsl/bin/activate
python -m pip install -e '.[telegram]'
python -m blackjack_trainer bot --check
```

`--check` initializes the estimation-cache database and builds the bot dispatcher
without contacting Telegram. All three environment variables below must be set,
including for `--check`; missing or empty values stop startup before storage is
initialized. On the server, keep code,
environment settings and runtime data in separate locations:

```text
/etc/blackjack-trainer/bot.env                   # Environment: token and paths
/var/lib/blackjack-trainer/users/                # User JSON documents
/var/cache/blackjack-trainer/estimations.sqlite3 # Estimation cache only
```

Copy `env.example` to `/etc/blackjack-trainer/bot.env`, set the token supplied by
BotFather and adjust both storage paths. This replaces the former TOML config
and separate token file. The variables are:

```dotenv
TELEGRAM_BOT_TOKEN=replace-with-your-bot-token
BLACKJACK_USERS_DIR=/var/lib/blackjack-trainer/users
BLACKJACK_CACHE_DB=/var/cache/blackjack-trainer/estimations.sqlite3
```

Use the file in your systemd service (adjust the user and installation paths):

```ini
[Service]
User=blackjack
WorkingDirectory=/opt/blackjack-trainer
EnvironmentFile=/etc/blackjack-trainer/bot.env
ExecStart=/opt/blackjack-trainer/.venv/bin/python -m blackjack_trainer bot
Restart=on-failure
```

systemd loads the file into the process environment; Python does not parse env
files and needs no dotenv library. The service user needs write access to the
JSON directory and the cache's parent directory (SQLite also creates sidecar
files). Restrict `bot.env`, for example root-owned mode `600` for a system-level
service; systemd reads it before starting the process. The application never
writes the token to JSON or SQLite, and `--check` never displays it.

Use absolute server paths, one assignment per line, without `export`. Quote paths
containing spaces. systemd does not expand `$VARIABLE` references inside values.
Relative paths resolve from the service's `WorkingDirectory`, not the env file's
directory. Both storage paths must be configured explicitly; there are no
fallback directories or CLI path overrides.

`BLACKJACK_CONFIG`, `TELEGRAM_BOT_TOKEN_FILE`, `--config`, and `--token-file` are
no longer supported. Move the token itself into `TELEGRAM_BOT_TOKEN` and move
storage paths into the variables above. For offline validation, run
`python -m blackjack_trainer bot --check` with the environment supplied by your
launcher; this reports the resolved storage paths and creates only the cache DB.
Keep runtime JSON private to the bot and run only one bot process against it.
Long polling does not require a public URL. Use Ctrl+C to stop a foreground run.

In a private bot chat, use `/start` or `/menu`, `/practice`, `/game`, `/settings`, `/help`, and `/cancel`.
Settings are paginated; choose a field, select a preset or send a custom value.
Successful edits save automatically. `/cancel` leaves the edit without changing
its value. Rules are defaults for future sessions; deck count affects only finite
gameplay. Insurance/even money are disabled and bankroll/bet amounts are not user
settings. English wording lives in `telegram/locales/en.json` for later translation.

### Telegram practice

Open Practice or `/practice`, then start a balanced or random session. Balanced
visits hard hands, soft hands, and pairs once in every three questions; random
uses independent infinite-deck card draws. The rule summary appears once when a
new session starts. Each question shows two player cards, one dealer upcard,
and its legal action buttons. Brief dealer-check context remains with each
relevant hand. Text labels include 10/J/Q/K and suits, stable when a question is
answered or resumed. All four ten-valued ranks retain value 10 in the estimator.
You can also type an action's English name. No chips or full hands are played out.

After answering, the bot displays the optimal action(s), every legal action's
EV as a percentage of the original wager, and the EV loss in percentage points.
Numerical ties are accepted. Action buttons and EV feedback use matching emoji
labels. It keeps the session's correct/answered counts, accuracy, and average EV
loss in saved state, without printing cumulative statistics on each question.
Next question advances only after an answer.

Questions and feedback use text messages with separate dealer and hand blocks.
Feedback and the next question update the current message when possible. Long
messages are split at Telegram's text limit, with controls on the final part.
Telegram modes generate no images and do not require Pillow. Resume restores the
saved question or feedback without revealing an answer before it is submitted.

The current question, revealed feedback, score, generator position and rules
snapshot are saved in the user's JSON document. Returning to the menu or
restarting the bot pauses practice; Practice resumes the same exercise or
feedback. New session opens balanced/random choices and explicitly resets the
session score. Settings changes apply when a new session starts; they do not
change the active question or session rules.

### Telegram game

Choose Play game or `/game` to create or resume a finite-shoe game. Open Settings
before starting to choose the table rules and deck count (1-8, default 6). A new game
uses your current settings; an existing game keeps its own rules. Insurance and
even money are disabled. A profile starts with $200 and each base-hand wager is
$10. The balance belongs to the profile and survives new games and restarts.
Between rounds, the Refill button adds $200 when the balance is below the minimum
bet; no new round can start until it is funded. Already-paid rounds can finish.
These developer parameters are not player settings.

Deal rounds with one to three base hands. Change the count between rounds; each
base hand has its own maximum split allowance. Both new hands receive one card
immediately after a split. Buttons offer only legal actions, including early
surrender decisions when enabled. Emoji bullets identify each hand and mark the
active hand; wagers appear on separate lines. Text scores show soft totals as
`7/17`. A single visible dealer card has no score.

Each round uses one table message. Setup, hole-card status, player actions, and
each dealer reveal/draw update that message in place. Its final version keeps
the latest public cards, totals, and wagers. Its header always shows
`Round | Bankroll | Shoe`, followed by the current player/dealer/result status.
A separate results message contains only dealer/player totals, each hand's
outcome and wager, the round net, bankroll, and next-round settings. It contains
no card ranks or suits. Totals, wagers, and the current bankroll may appear in
both messages; detailed outcomes and net results stay in the summary.
Changing next-round hand count edits the results message. Dealing the next
round creates a new table and leaves the previous round's final messages intact.
Unusually large hand lists use inline pagination within the same two messages.

The shoe header counts remaining cards before the cut point at each update.
The random 10-20% reserve is excluded; reaching the cut point finishes the round
before reshuffling. Dealer reveals and draws play back with asynchronous
one-second pauses in the table message. Split hands appear in two short stages;
the engine still saves both draws together. The updated table and its changed
buttons are delivered in the same edit. Dealer play is followed by the separate results and
bankroll message. Other users remain
able to use the bot while one player's dealer animation runs.

Each accepted action atomically saves the complete game in that user's JSON:
shoe order, draw position, cut point, RNG state, private dealer card, split hands,
wagers, bankroll, results, and transactions. State is loaded on demand, not kept
in a long-lived game cache. Delivered setup/table/results message IDs are saved
alongside the game, allowing typed actions and resume to edit the same messages.
Receipt updates preserve the business revision, and late receipts are rejected.
Deleted or uneditable messages are replaced and their new IDs are saved.
Completion is saved before playback, so reopening
`/game` after a restart or interrupted delivery resumes the saved game without
drawing again or paying twice. Menu navigation preserves the game. Starting a
replacement game requires choosing New game and confirming Start; it replaces
the shoe and game state while carrying over the profile's available bankroll.

The bot reuses the CLI's generator and grading functions. Cache misses run in a
bounded pool of two processes; identical in-flight calculations share work and
completed action EVs are reused from SQLite across users/restarts. The event
loop remains available to other users. Solutions are not shown before an answer.
Stale/duplicate buttons cannot grade twice or skip questions. A calculation or
failed atomic save leaves the previous saved session available to retry/resume.

An example layout (both storage paths must be configured explicitly) is:

```text
data/
  users/<telegram-user-id>.json   # Settings, navigation, pending edit, practice state
  cache/estimations.sqlite3       # Reusable estimation results only
```

User documents are loaded on demand, updated under a per-user lock, and written
as complete snapshots using a flushed temporary file and atomic replacement.
No user/session state is stored in SQL or kept in a long-lived in-memory cache.
Pending settings edits survive a restart. Buttons contain a document revision;
duplicate/stale presses refresh the screen instead of reapplying a change.
Corrupt or unsupported JSON files are reported without silently resetting them.
Schema version 5 uses explicit enum strings, arrays, exact payout fractions,
decimal strings for profile/game money, and data-only game message receipts.
Documents from versions 1-4 are read without resetting them; existing game
balances initialize the profile balance. The next accepted update writes
version 5. Private shoe/dealer data
stays in user JSON and is never included in public game messages or action buttons.
SQLite continues to store only cached estimations. Game snapshots also retain
card draw indices and a private face-assignment seed, so displayed ranks follow
the same cards through splits and restarts. Face assignment uses a separate
permutation from the game's numeric RNG. Earlier game snapshots are migrated
on load without changing the shoe, bankroll, or RNG state.

Telegram practice uses the asynchronous SQLite estimation cache; existing
theory/CLI calculations continue using their current in-memory caches. Other
bot modes can reuse results by kind, normalized rules, request, and engine version.
Deck count is excluded because theoretical estimates use infinite decks. Cache
numeric results separately from request-specific display rules, and increment
`ESTIMATION_ENGINE_VERSION` when numerical behavior changes. Back up user/state
JSON; estimation-cache data can be regenerated.

## Offline card-image previews

No live bot, token, or database is required to inspect the card renderer:

```bash
python -m pip install -e '.[rendering]'
python -m blackjack_trainer render-cards --player A,6 --dealer 10 --output data/previews/practice-soft.png
python -m blackjack_trainer render-cards --player 8,8 --dealer 'A,?' --output data/previews/pair-and-back.png
python -m blackjack_trainer render-cards --player 8,3 --player 8,10 --dealer '6,?' --output data/previews/split-hands.png
```

Repeat `--player` for additional hands (up to 12). Use `A` or `11` for an ace and
`?` for a face-down card; other values are 2-10. This standalone preview shows
numeric card values. It suppresses a dealer total for a single upcard or a hidden
card. Soft player totals retain the `7/17` notation.

The renderer draws cream card faces on a green table and uses Pillow's bundled
font, requiring no external card-image set or OS-specific font files. It produces
1080-pixel-wide PNGs with adaptive layouts, fitted long labels, and bounded font
and card-face caches. `CardRow`, `CardTable`, and `render_card_table` live in
`presentation/card_png.py` independently of game logic and Telegram. The
`rendering` installation extra supplies Pillow for this standalone command.
The Telegram extra supplies aiogram, and the bot sends text only. Ordinary text
CLI use still requires no optional dependencies.

## Run in Linux / WSL

From the project directory:

```bash
PYTHONPATH=src python3 -m blackjack_trainer
```

For this Windows checkout, the WSL directory is:

```bash
cd "/mnt/c/My Documents/University/Python/pmd_blackjack_bot"
PYTHONPATH=src python3 -m blackjack_trainer --questions 20 --mode balanced
```

Balanced mode visits hard hands, soft hands, and pairs once in every three
exercises. Random mode draws card values with infinite-deck probabilities and
omits player naturals. A seed makes the generated situations reproducible:

```bash
PYTHONPATH=src python3 -m blackjack_trainer --mode random --questions 10 --seed 42
```

Each exercise shows two player cards, one dealer upcard, and the legal actions.
Enter an action number or its full name. After answering, you see the optimal
action(s), all action EVs, and the EV lost by your choice. Numerically tied optimal
actions are accepted. Enter `q` to quit; EOF and Ctrl+C also finish cleanly.

Before practice, a settings menu starts from `DEFAULT_RULES`. Select a setting's
number, enter a new value, then press Enter or `s` to start. Use `r` to reset or
`q` to cancel. The menu supports dealer procedure/soft 17, blackjack-loss policy,
payout, doubling, splitting, and surrender rules. Edits are validated and apply
only to the new session; preferences are not yet saved between launches.
Deck count, insurance, and even money are not part of this theoretical practice.

Skip the menu for scripts or to use defaults immediately:

```bash
PYTHONPATH=src python3 -m blackjack_trainer practice --defaults --questions 10
```

The CLI prints the active rules before the first exercise. An ace is
shown as `A`; all ten-value ranks are shown as `10`. Peek games assume a negative
dealer check at normal player decisions. Early-surrender timing is handled by
the theory engine. There are no pictures, wagers to manage, or hand play-outs.

Session progress currently lives in memory and resets when the process exits.
The practice service returns structured exercise/feedback data, separate from
CLI formatting, so a future Telegram adapter can reuse it. Exercises have IDs;
stale answers are rejected, and repeated identical submissions do not count twice.

## Finite-shoe game simulator

```bash
PYTHONPATH=src python3 -m blackjack_trainer game
PYTHONPATH=src python3 -m blackjack_trainer game --defaults --seed 42 --rounds 10
PYTHONPATH=src python3 -m blackjack_trainer game --defaults --hands 3
```

The game settings menu includes deck count (default 6) and the existing dealer,
payout, doubling, splitting, and surrender rules. Insurance and even money are
always disabled. Settings affect this game session only.

Start with $200 and place a fixed $10 bet per base hand each round. Play 1–3
base hands against one dealer; the default is 1. Before dealing, enter `hands 2`
or `hands 3` (or `hands 1` to return to one hand). The count remains selected
until changed between rounds; `--hands N` sets the initial count. It cannot be
changed during a round.

Each base hand has its own `Maximum split hands` allowance. Three base hands
with a limit of four can produce twelve hands; every base and split hand has
its own wager. Multi-hand output identifies each hand's base position. Initial
cards are dealt in two passes: one per base hand, dealer upcard, a second per
base hand, then the dealer's hole card if applicable. Player decisions proceed
left to right. Naturals finish automatically while other hands keep playing.
Early surrender is chosen independently for each eligible base hand before
the common dealer peek. Dealer-blackjack liability tracks one original wager
per base hand, including its split descendants.

Legal doubles/splits
require enough available money to cover their additional wagers. Between rounds,
use `refill` when the bankroll is below $10 to add $200, preserving any remainder.
If the bankroll is at least $10 but cannot fund all selected base hands, choose
fewer hands before dealing; no bets or cards are taken for the rejected round.
Money is accounted with Decimal and payouts round to cents using ROUND_HALF_UP.
These developer-controlled amounts live in `game/models.py`'s `GameEconomy`;
they are not editable in the player menu.

Press Enter to deal, then enter an action number/name. Early surrender has an
explicit continue/surrender choice before a dealer peek. Dealer hole cards stay
hidden until settlement. After each split, both new hands immediately receive
one card, left hand first. Player decisions then proceed left to right.
Results show each wager, return, and net.

The CLI pauses one second between action updates, dealer hole-card revelation,
and each dealer draw. Each dealer update shows its score (for example 7/17).
The shoe count appears once at the beginning of each round, before that round's
cards are dealt, and counts only cards before the cut point (excluding the
reserve). It is not repeated during draws or bankroll updates.
After dealer play it pauses before displaying the
result, then again before the final bankroll. A completed negative hole-card
check is announced without revealing the card. Only visible cards contribute to
the displayed score. Dealer totals appear only when at least two cards are
visible; an upcard alone has no total label. Delays live in the CLI; the
engine/service return immutable dealer events that a Telegram adapter can replay
asynchronously without blocking other users.

With `NO_HOLE_CARD`, a player blackjack waits for the dealer's second card when
the upcard is an Ace or 10. The CLI announces whether the dealer has blackjack;
both blackjacks push. With an upcard from 2 to 9, dealer blackjack is impossible:
the CLI shows the upcard and explains the immediate payout without another draw.

The shoe is finite. Each shuffle selects a cut point leaving 10-20% of the cards.
Reaching it finishes the current round using the reserve, then shuffles before
the next round. If the physical shoe actually runs out during a required draw,
the entire round is voided, all committed wagers refunded, and a shuffle queued.

`q`, EOF, or Ctrl+C exits. An unfinished round is reported as unfinished with its
wagers still committed; CLI game sessions are in memory and are not saved
when the process exits. `--rounds N` optionally ends after N rounds. The existing
practice/theory modes remain infinite-deck exercises, separate from gameplay.

The game engine and session service contain no terminal or Telegram code.
Adapters receive immutable public views, and submit actions with session/round
IDs and an expected version. Per-session locks and version checks reject stale
or duplicate actions. A storage interface and transaction ledger are provided;
future durable/multi-process adapters must persist game/shoe/RNG state and use
equivalent atomic updates.

## CLI EV tables

Run the dedicated command from the project directory:

```bash
PYTHONPATH=src python3 -m blackjack_trainer tables
PYTHONPATH=src python3 -m blackjack_trainer tables --kind hard
PYTHONPATH=src python3 -m blackjack_trainer tables --kind soft
PYTHONPATH=src python3 -m blackjack_trainer tables --kind pairs
PYTHONPATH=src python3 -m blackjack_trainer tables --defaults --format json > tables.json
```

The settings menu appears before estimation. Press Enter or `s` to estimate with
the selected rules; `r` restores defaults and `q` cancels. Changes affect this
estimation only. Use `--defaults` to skip the menu.

The default text output shows three separate tables, EV percentages rounded to
two decimals, optimal-action abbreviations, the selected rules, and a legend.
Cell backgrounds identify actions (stand green, hit blue, double yellow, split
purple, surrender red). Tied actions are all listed. Narrow terminals split the
dealer columns into panels. Color is automatic for terminals, disabled when
redirected or `NO_COLOR` is set; override with `--color always` or `--color never`.
Use `--width 80` to choose a layout width explicitly.

`--format json` keeps the unrounded rules/row/cell export. Settings prompts go to
stderr, so stdout can be redirected safely. For noninteractive export, also pass
`--defaults`. Payout ratios are numerator/denominator objects. The estimator
remains separate from rendering, for reuse in a future Telegram adapter.
Use `tables --help` for all options.
The original practice command still works, or use the explicit `practice` command.

The same estimation is available through Python:

```python
from blackjack_trainer.rules import DEFAULT_RULES
from blackjack_trainer.theory.tables import TableKind, estimate_table, estimate_tables

tables = estimate_tables(DEFAULT_RULES)
cell = tables.pairs.get_cell((6, 6), 6)
print(cell.best_action, cell.best_ev, cell.ev_percent, cell.best_actions)

hard = estimate_table(TableKind.HARD, DEFAULT_RULES)
hard_11_vs_ace = hard.get_cell(11, 11)
```

Hard rows are initial two-card totals 4–20 with splitting excluded. Soft rows are
A,2–A,9; pair rows are 2,2–A,A and include splitting. Each table has ten dealer
columns (2–10,A). Cells retain all legal action EVs, the best EV, its percentage,
and tied optimal actions. EV percentages are net return per original wager,
not chances of winning. The Python data model is not rounded or rendered. Tables retain their
rules snapshot and use an in-memory cache; no disk cache is written.

## Run checks

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

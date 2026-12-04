# HearthAI

A companion app for **Hearthstone on Linux** (Battle.net through Steam/Proton or Wine). It runs in the
background and serves a web panel (made for a second monitor) at **http://127.0.0.1:47390/** with:

- **Live advice** at your mulligan, at the start of each turn and at every Discover or Choose One, from an AI
  you're already signed in to (the Codex, Claude Code or Antigravity CLI; no API key). A turn comes as numbered
  steps in the order to click them, with **DO / WHY / WATCH / NEXT**.
- **Three advice styles:** *Learning* adds a short lesson to every answer, *Normal*, and *Expert* keeps it
  short. Auto advice can be switched off entirely and asked for with one button.
- **A quick read of the board, no AI needed:** lethal (Taunts, Divine Shield, armor, Windfury, burn in hand),
  value trades, what the opponent's board hits you for next turn, and the opponent's likely meta deck.
- **The board as card pictures**, a **deck tracker** with draw odds, and a **pop-out mini panel** that stays
  on top of fullscreen Hearthstone.
- **Match history** with records by deck, opponent deck and class, a turn-by-turn timeline of every game, how
  often you followed the advice, and AI game reviews whose lessons go into later advice.
- **Meta decks** from HSReplay.net priced in *your* collection, a **deck builder** with an AI build from the
  cards you own, your **collection** with pack pulls, and **gold & rewards** with quest tips and an AI plan.

It works in every normal Hearthstone mode: Ranked and Casual (Standard, Wild, Twist, Classic), Arena, Tavern
Brawl, Practice vs AI and Friendly games. The AI is told the mode's rules, and the opponent is matched to meta
decks only where that means something. Battlegrounds and Mercenaries are separate games: HearthAI recognises them
and stays quiet instead of giving wrong advice.

It only reads: Hearthstone's log files and, for your collection and wallet, the game's memory (the way deck
trackers do). It never clicks, types or changes anything in the game.

![Live tab: the AI's numbered turn plan with card names linked and the advised cards, both heroes, their hand as card backs, the board and your hand, with their deck, your past games against this player and the deck tracker alongside](docs/images/live.jpg)

> HearthAI is an unofficial fan project, not affiliated with or endorsed by Blizzard Entertainment.
> Hearthstone® is a trademark of Blizzard Entertainment, Inc.

## Quick start

```sh
git clone https://github.com/EvalAlan/HearthAI.git
cd HearthAI
python3 -m hearthai setup      # turns on the logs HearthAI needs; restart Hearthstone afterwards
python3 -m hearthai --open     # panel at http://127.0.0.1:47390/
```

You need:

1. **Linux** with Hearthstone installed through Battle.net in Steam (Proton) or a Wine prefix.
2. **Python 3.12+** (standard library only).
3. For AI advice, one of these CLIs installed and logged in:
   - [Codex CLI](https://github.com/openai/codex) (`codex login`, uses a ChatGPT subscription), the default;
   - [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`, uses a Claude subscription);
   - Google Antigravity's CLI (`agy`, uses your Google account; Gemini by default).

   Without any of them, run with `--provider none`: everything except the AI answers still works.

`setup` writes `log.config` in Hearthstone's settings folder (`AppData/Local/Blizzard/Hearthstone` inside the
Wine prefix), the same file deck trackers use. Hearthstone reads it at start, so restart the game once.

## What each tab does

| Tab | What you get |
| --- | --- |
| **Live** | Between games, a home screen: rewards track, open quests, your form and last game, and your last review, playbook highlights and the strong meta decks you can play without crafting. In a game: both heroes (health, armor, mana crystals, hero power, weapon, secrets), both boards and your hand as card pictures, with playable cards in green and the cards the AI suggests in gold. Mulligans and Discover-style choices show as a Decision. Advice in four lines, **DO / WHY / WATCH / NEXT**, with a full turn as numbered steps; the AI is told your deck's game plan, the opponent's likely deck and the matchup win rate. Turns with nothing to play, and choices with one option, are answered without an AI call. Card names in the advice are links (hover or click for the card). Also the quick read, **their deck** (archetype, your record against it, the cards still to come), **you've played them before** (your record and past games against this player), the deck tracker with draw odds, a folded turn-by-turn game log, and earlier advice. |
| **History** | Record overall, last 10, ranked, going first vs second, today, streak and average game length; insights; a 30-day chart and activity calendar; records by deck, opponent deck, opponent class, game length, mulligan and mode; how often you played what the advice named and how those games went; **your playbook**: every review's lesson is kept and, every 5 reviews, the AI rewrites a short playbook (PLAY / MATCHUPS / DECKS) from them plus your advice-following, concession and record numbers, and only the lines that apply go into later advice, deck builds and reviews (Update now, Start over, Review unreviewed games); concessions sorted by how lost the game really was; the advice you went against; a searchable game list with CSV export. Each game opens with a health chart, a turn-by-turn timeline of both players' plays, attacks and targets, the advice for each turn and whether you followed it, and an AI review. Games cut off by Hearthstone closing are kept as unfinished, and a game you reconnect to is joined back into one entry. |
| **Decks** | Every deck you have in Hearthstone (and ones you've played since changed), with cover art, record and dust to finish; filter by name, format, class or played only. A deck opens with its record and first/second split, the decklist as card pictures (copies you don't own dimmed), missing cards, curve and card types, its AI game plan, your record against each opponent deck and class (plus its archetype's HSReplay matchups), **card performance** (win rate in games you played each card vs games you didn't, compared within similar game lengths, marked likely real / maybe / probably noise), mulligan keeps, versions with +/− changes, the cards you face most and recent games. **✨ Ask AI to review** uses all of that; **Edit a copy in the deck builder**, **Copy deck code** and **Save as image** (a PNG of the list). **Deck ideas** lists strong meta decks within your dust. |
| **Collection** | **What to craft next** (the strong Standard meta decks you're closest to, and the best-value crafts shared by several of them), **which packs to buy** (expected cards you need per pack, with duplicate protection), extra copies you can disenchant, cards and copies owned, dust, set completion with the dust to finish each set, a card browser, and the cards each pack gave you. |
| **Meta decks** | Deck tiles with cover art; HSReplay.net archetypes (Bronze to Gold, current patch) for Standard and Wild with win rate vs the field, play rate, how much you own and the dust to build, sorted "best for you", with your own record with and against each, and **✨ Ask AI what to play** using all of it plus your playbook. A deck's detail shows its best and worst matchups and what you're missing; open it in the builder or copy its code. |
| **Gold & rewards** | Gold, dust, packs and Battlegrounds tokens; the rewards track level and XP; every quest with its progress, XP and which of your ready decks count for it; timers for the next daily and weekly quests; which expansion's packs help most; and an AI plan for quest order and what to spend gold on. |
| **Deck builder** | Every card, filtered by class, format, cost, type, rarity, set and what you own, with the mana curve, rule checks, the dust your missing cards cost, deck code import and export, and your in-game decks. **✨ AI build** makes a deck from your collection (class, strategy, a dust budget); **AI review** checks one. |
| **Everywhere** | **⌕ Search** (top bar) finds pages, actions, your decks, meta decks and any card. Click any card for the **card inspector**: picture, text, flavor, legality, copies owned, your record when you played it and when opponents did, and which of your decks run it (right-click opens it in the builder). |
| **Settings** | Advice triggers and style, the AI provider, model and effort, your player notes (added to every question), the Standard sets, the pop-out, buttons to turn on logging and refresh card data, meta decks, the collection and the wallet, and card-picture downloads ahead of time. |

**Pop out** opens a narrow **mini panel** as an overlay that stays on top of Hearthstone, even fullscreen:
the advice, any choice, both heroes, the boards as text, danger and lethal warnings, and your hand. Drag it by
its bar (◀ ▶ change screens), ◐ makes it see-through, × hides it. Bind `hearthai overlay` to a key to hide and
show it. Settings can make it a normal window instead.

| Mini panel in a game | A decision: Deathwing, Worldbreaker's first pick |
| --- | --- |
| <img src="docs/images/mini-game.jpg" width="330" alt="Mini panel in a game: the numbered turn plan with linked card names and the advised cards, both heroes, both boards as text and the hand"> | <img src="docs/images/decision.jpg" width="480" alt="A Choose One decision: the AI picks Dragon's Reign and explains why, with the four options shown as cards and the pick highlighted in gold"> |

## Screenshots

| | |
| --- | --- |
| ![Home between games: rewards track, quests, your form with recent results, a lesson from your playbook and what's ready to play](docs/images/home.jpg) | ![History: records, insights, your playbook, the 30-day chart, activity calendar, advice you went against, concessions and records by deck, opponent deck and class](docs/images/history.jpg) |
| **Home** between games | **History** |
| ![Match detail: result, length, mulligan, health chart, a turn-by-turn timeline of both players and the advice for each turn with how much of it you followed](docs/images/match.jpg) | ![Gold and rewards: wallet, rewards track, quests with tips, and the AI plan](docs/images/gold.jpg) |
| **Match detail**: health chart, timeline and advice followed | **Gold & rewards** |
| ![Meta decks: deck tiles with cover art, win rate vs the field, play rate, how much you own, the dust to build and key cards, and Ask AI which deck to build](docs/images/meta.jpg) | ![Deck builder: card search with copies owned, and Herald Shaman with its curve and list](docs/images/builder.jpg) |
| **Meta decks** priced in your collection | **Deck builder** |
| ![Collection: what to craft next (the closest strong meta decks and the best-value crafts), which packs to buy, and set completion](docs/images/collection.jpg) | ![Decks: your decks with cover art and records, deck ideas, and Herald Shaman open with its decklist by card type, curve, game plan and record by opponent deck](docs/images/decks.jpg) |
| **Collection**: what to craft and which packs to buy | **Decks** |

BattleTags are hidden and gold, dust, records and win rates are blurred in these screenshots (the panel's
`?anon` mode).

## Autostart

```sh
cp contrib/hearthai ~/.local/bin/ && chmod +x ~/.local/bin/hearthai   # set HEARTHAI_DIR inside
cp contrib/hearthai.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now hearthai
```

## Pop out details

On Wayland compositors with layer-shell (COSMIC, KDE, Hyprland, Sway; not GNOME) the mini panel (`/?mini`) is
an always-on-top overlay that never takes the keyboard, so it stays above fullscreen Hearthstone. Where you
leave it is saved in `~/.local/state/hearthai/overlay.json`. Settings → Panel picks overlay or normal window,
and the screen it first opens on.

It needs GTK 4, gtk4-layer-shell and WebKitGTK 6 (Arch: `gtk4-layer-shell webkitgtk-6.0`). Without them Pop
out opens a small browser window. `hearthai overlay` opens it, or hides and shows it. It runs in its own user
unit, `hearthai-overlay`, so restarting HearthAI leaves it open; close it with
`systemctl --user stop hearthai-overlay`.

## Data and privacy

- Meta decks come from HSReplay.net's public deck statistics, fetched at most every 12 hours when you open the tab.
- Card data and card pictures come from [HearthstoneJSON](https://hearthstonejson.com) (only card ids are sent).
- Game history is stored in `~/.local/share/hearthai/hearthai.db`; prompts and answers in
  `~/.local/state/hearthai/advice.jsonl`. Nothing is uploaded except the AI questions, which go to the provider
  you picked.
- `knowledge/*.md` (except `*.example.md`) is added to every AI question; see `knowledge/player.example.md`.
- The collection and the Gold & rewards data are read from Hearthstone's memory with `process_vm_readv`
  (read-only; nothing is written or injected), every 5 minutes while the game runs.
- Hearthstone's `Net.log` contains login tokens. HearthAI reads only the dust balance lines from it; don't share
  your Logs folder.
- Add `?anon` to the panel's address to blur BattleTags, gold, dust and records before taking screenshots.

## Development

```sh
python3 -m unittest discover -s tests
python3 -m hearthai --logs tests/fixtures --provider none --port 47391   # replay a log folder
python3 tools/replay.py tests/fixtures/<game>.log [--prompts]           # which AI questions a game would ask
python3 tools/evaluate.py tests/fixtures/<game>.log "Turn 4"            # ask them again with the current prompts
```

Panel addresses for links and screenshots: `?tab=<name>`, `?match=<game key>`, `?meta=<deck name>`,
`?build=<saved deck>`, `?mini` (the pop-out), `?static` (one fetch instead of live updates) and `?anon`.

## License

MIT; see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

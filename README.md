# Hermes memory map

A walkable map of what Hermes remembers, and when it looked. Plain Python 3, nothing to install.

![The memory map: a central scroll labelled "The prompt", ringed by islands of memory entries and skill groups, with a strip of past sessions along the bottom](screenshot.png)

*From a demo profile. Pointed at your own `~/.hermes`, it reads yours.*

```bash
python3 hermes_memory_map.py
```

Opens `http://127.0.0.1:8791` (Ctrl+C in the terminal stops it).

## What you are looking at

- **The scroll in the middle** is the prompt. Hermes has no index and no lazy loading: every
  entry of `MEMORY.md` and `USER.md` is in the system prompt of every session, in full, under a
  hard character budget. That budget is what the whole design is built around.
- **Islands** are the two stores and one per skill group. You and Notes are always lit, because
  they are always in the prompt.
- **A skill is the only thing that loads on demand.** Its one-line description rides in every
  session; the body loads only when the agent opens it. So for a skill, light means past
  sessions opened the body and a wider pool means more of them did. Dark means none has.
- **The bottom strip** is every session that touched memory. Click one to replay what it opened
  (yellow) and wrote (blue), in order.
- **Checkup** separates what is *broken* — a store over budget, a memory entry pointing at a
  skill that is shelved or gone, a skill with no description — from what is merely *worth a look*.

Leave it open while Hermes works in another session: the map re-reads every 4 seconds, and a
memory or skill touched just now flares up with a "Just now" line.

## Getting around

| | |
|---|---|
| Click an island / a memory or skill | fly in / read it |
| Drag, scroll | pan, zoom |
| Arrow keys or WASD | walk to the next thing |
| <kbd>/</kbd> | search memories, skills, and full text |
| <kbd>L</kbd> | show every link between a memory entry and a skill it names |
| <kbd>Space</kbd> | pause or play a replay |
| <kbd>Esc</kbd> | back out |

Every memory and skill has its own address (`#local-tts`), so the Back button works.

## Good to know

- It reads `~/.hermes` (or `$HERMES_HOME`) and **never writes to it**. **Open file** hands a
  file to your own editor; that is the one way anything changes, it is its own POST, and it is
  confined to the Hermes home.
- Nothing leaves the machine. The page shows private notes and session titles, so mind that when
  sharing your screen.
- "Never opened" means "not in the session history `state.db` still holds". Hermes sends the whole
  description index every session, so an unopened skill is not an unused one.
- Session history comes from `state.db`. Reading it is read-only and safe while Hermes is running.
- `--home` points at another Hermes home or profile, `--db` at another `state.db`, `--port`
  changes the port, `--no-open` skips the browser tab, and `--dump` prints the whole state as JSON
  and exits (that is how the data layer was checked).
- Art is drawn in code — no sprite sheets, no fonts, no CDN. Nothing breaks offline.

## What it usually finds

On a real profile, three things dominate: the store is nearly full, most skills have never been
opened, and a few memory entries are carrying detail that belongs in a skill. The checkup states
each one with the arithmetic, so you can decide rather than guess.

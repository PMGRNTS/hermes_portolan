#!/usr/bin/env python3
"""A walkable map of what Hermes remembers, and when it looked.

    python3 hermes_memory_map.py            # opens http://127.0.0.1:8791

Plain Python 3, no dependencies. Reads four things and never writes to any of them:

  * the curated memory stores: memories/MEMORY.md and memories/USER.md, one entry
    per § block, each under a character budget it is never allowed to exceed
  * the skills tree, where the one-line description loads every session and the body
    only loads when the agent opens it
  * state.db, for which past session opened, wrote or swept what
  * config.yaml, for the two character limits

Everything stays on this machine; the server only listens on 127.0.0.1.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "index.html")

# Hermes joins memory entries with this, and only this, on disk.
DELIMITER = "\n§\n"
DEFAULT_LIMITS = {"memory": 2200, "user": 1375}
STORE_FILES = {"memory": "MEMORY.md", "user": "USER.md"}
SKIP_SKILL_DIRS = {".archive", ".hub", ".locks", "node_modules", "__pycache__"}
BUNDLED = ("references", "templates", "scripts", "assets")
NAMED_SUBDIRS = ("references", "templates")   # the folders the agent must be told to open
DESC_MAX = 60                                  # skill_manage accepts no longer a description
FILE_LINK = re.compile(r"\]\(([^)\s]+?\.(?:md|py|sh|js|ts|ya?ml|json|toml|txt))\)")
PROCEDURE = re.compile(r"(^|\n)\s*(?:\d+[.)]\s|run:|test[s]?:|step \d|pitfalls?\b|procedure\b|checklist\b)"
                       r"|→\s*skill|->\s*skill", re.I)


# ---------------------------------------------------------------- where things live

def hermes_home(explicit=None):
    """$HERMES_HOME (a profile's own home), else ~/.hermes."""
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    env = os.environ.get("HERMES_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.expanduser("~/.hermes")


def iso(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def norm(text):
    """Words only, lowercased: the form entries and descriptions are compared in."""
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def dated(path):
    try:
        return iso(os.stat(path).st_mtime)
    except OSError:
        return None


def parse_frontmatter(text):
    """(meta, body). Deliberately shallow: only the top-level scalars and [lists] matter."""
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not kv:
            continue
        key, val = kv.group(1), kv.group(2).strip()
        if val.startswith("[") and val.endswith("]"):
            meta[key] = [v.strip().strip("\"'") for v in val[1:-1].split(",") if v.strip()]
        elif len(val) > 1 and val[0] == val[-1] and val[0] in "\"'":
            meta[key] = val[1:-1]
        else:
            meta[key] = val
    return meta, text[m.end():]


def preview(text, width=64):
    """A Hermes entry has no title, so its first phrase stands in for one."""
    flat = re.sub(r"\s+", " ", text).strip()
    for cut in (flat.find(". "), flat.find(": "), flat.find(" — ")):
        if 8 <= cut <= width:
            return flat[:cut].rstrip(".:;,")
    if len(flat) <= width:
        return flat.rstrip(".:;,")
    return flat[:width].rsplit(" ", 1)[0] + "…"


# ---------------------------------------------------------------- the memory stores

def load_limits(home):
    """The two character budgets straight from config.yaml (regex: no yaml dependency)."""
    limits, enabled = dict(DEFAULT_LIMITS), {"memory": True, "user": True}
    try:
        with open(os.path.join(home, "config.yaml"), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return limits, enabled
    for key, target in (("memory_char_limit", "memory"), ("user_char_limit", "user")):
        m = re.search(rf"^\s+{key}:\s*(\d+)", text, re.M)
        if m:
            limits[target] = int(m.group(1))
    for key, target in (("memory_enabled", "memory"), ("user_profile_enabled", "user")):
        m = re.search(rf"^\s+{key}:\s*(true|false)", text, re.M)
        if m:
            enabled[target] = m.group(1) == "true"
    return limits, enabled


def load_stores(home):
    """Each store's entries in file order, with its budget arithmetic."""
    limits, enabled = load_limits(home)
    folder = os.path.join(home, "memories")
    entries, stores = [], []

    for target in ("memory", "user"):
        name = STORE_FILES[target]
        path = os.path.join(folder, name)
        raw, exists, error = "", os.path.isfile(path), None
        if exists:
            try:
                with open(path, encoding="utf-8-sig") as fh:
                    raw = fh.read()
            except (OSError, UnicodeDecodeError) as exc:
                error = f"{type(exc).__name__}: {exc}"
        raw = raw.replace("\r\n", "\n").replace("\r", "\n")
        texts = [t.strip() for t in raw.split(DELIMITER) if t.strip()]
        chars = len(DELIMITER.join(texts))
        stores.append({
            "target": target, "file": name, "path": path, "exists": exists, "error": error,
            "title": "USER PROFILE" if target == "user" else "MEMORY",
            "limit": limits[target], "chars": chars, "count": len(texts),
            "enabled": bool(enabled.get(target, True)),
            "drift": any(len(t) > limits[target] for t in texts),
            "headroom": limits[target] - chars,
            "pct": round(100 * chars / limits[target]) if limits[target] else 0,
        })
        for i, text in enumerate(texts):
            entries.append({
                "id": f"{target[0]}{i}", "target": target, "index": i, "text": text,
                "chars": len(text), "title": preview(text),
                "share": (len(text) / limits[target]) if limits[target] else 0,
                "oversized": len(text) > limits[target],
                "modified": dated(path),
                "procedural": bool(PROCEDURE.search(text)),
                "words": sorted(norm(text)),
            })
    return stores, entries, folder


# ---------------------------------------------------------------- skills

def load_skills(home):
    """Every skill on disk: its one-liner, its body, and its bundled files."""
    root = os.path.join(home, "skills")
    skills, shelved, links, bundles = [], [], [], {}
    if not os.path.isdir(root):
        return skills, shelved, root

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_SKILL_DIRS]
        if "SKILL.md" not in filenames:
            continue
        dirnames[:] = []                    # a skill's own subfolders hold no skills
        rel = os.path.relpath(dirpath, root)
        try:
            with open(os.path.join(dirpath, "SKILL.md"), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        meta, body = parse_frontmatter(text)
        name = meta.get("name") or os.path.basename(dirpath)
        category = os.path.dirname(rel)

        # Only links the SKILL.md actually makes count: prose that happens to name a
        # path (a project's own scripts/run_tests.sh) is not a bundled file.
        for tgt in dict.fromkeys(FILE_LINK.findall(body)):
            links.append({"path": tgt.split("#")[0], "from": name,
                          "exists": os.path.isfile(os.path.join(dirpath, tgt.split("#")[0]))})

        files = []
        for sub in BUNDLED:
            base = os.path.join(dirpath, sub)
            for sdp, _, sf in os.walk(base):
                for f in sorted(sf):
                    if not f.startswith("."):
                        p = os.path.join(sdp, f)
                        files.append({"path": os.path.relpath(p, dirpath).replace(os.sep, "/"),
                                      "bytes": os.path.getsize(p)})
        # Files the agent would never know to open: one line deep in the two
        # folders a reader is supposed to be sent into.
        named = {f["path"] for f in files
                 if f["path"].count("/") == 1 and f["path"].split("/")[0] in NAMED_SUBDIRS}
        bundles[name] = sorted(p for p in named
                               if p not in body and os.path.basename(p) not in body)

        desc = (meta.get("description") or "").strip()
        skills.append({
            "id": name, "name": name, "dir": dirpath, "rel": rel,
            "file": os.path.join(dirpath, "SKILL.md"), "category": category or "loose",
            "group": (category.split(os.sep)[0] if category else "loose"),
            "description": desc, "body": body.strip(), "bytes": len(text.encode()),
            "modified": dated(os.path.join(dirpath, "SKILL.md")),
            "tags": meta.get("tags") or [], "version": meta.get("version") or "",
            "platforms": meta.get("platforms") or [], "typed": "description" in meta,
            "files": files, "unlinked": bundles[name], "archived": False,
            "procedural": False, "words": sorted(norm(desc + " " + name)),
        })

    archive = os.path.join(root, ".archive")
    for name in sorted(os.listdir(archive)) if os.path.isdir(archive) else []:
        d = os.path.join(archive, name)
        if not os.path.isdir(d):
            continue
        f, text, meta, body = os.path.join(d, "SKILL.md"), "", {}, ""
        if os.path.isfile(f):
            with open(f, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            meta, body = parse_frontmatter(text)
        real = meta.get("name") or name
        shelved.append({
            "id": real, "name": real, "dir": d, "rel": ".archive/" + name, "file": f,
            "category": "shelved", "group": "shelved",
            "description": (meta.get("description") or "").strip(), "body": body.strip(),
            "bytes": len(text.encode()), "modified": dated(f) if os.path.isfile(f) else None,
            "tags": meta.get("tags") or [], "version": meta.get("version") or "",
            "platforms": [], "typed": "description" in meta, "files": [], "unlinked": [],
            "archived": True, "procedural": False,
            "words": sorted(norm((meta.get("description") or "") + " " + real)),
        })
    return skills, shelved, root


# ---------------------------------------------------------------- state.db

class Sessions:
    """Past sessions and the memory or skill calls inside them. Read-only, always."""

    def __init__(self, db_path):
        self.db_path = db_path
        self.error = None if os.path.isfile(db_path) else f"no state.db at {db_path}"

    def load(self):
        """{"sessions": [...], "prompts": {hash: prompt}, "error": str|None}; never raises."""
        if self.error:
            return {"sessions": [], "prompts": {}, "error": self.error}
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
            con.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            return {"sessions": [], "prompts": {}, "error": f"state.db unreadable: {exc}"}
        try:
            sessions = self.rows(con)
            prompts = {}
            try:
                for r in con.execute("select hash, prompt from system_prompts"):
                    prompts[r["hash"]] = r["prompt"]
            except sqlite3.Error:
                pass
            return {"sessions": sessions, "prompts": prompts, "error": None}
        except sqlite3.Error as exc:
            return {"sessions": [], "prompts": {}, "error": f"state.db query failed: {exc}"}
        finally:
            con.close()

    def rows(self, con):
        out = {}
        for r in con.execute(
            "select id, title, source, started_at, ended_at, message_count, tool_call_count, "
            "cwd, model, system_prompt_hash from sessions where COALESCE(archived,0)=0"
        ):
            if r["started_at"] is None:
                continue
            out[r["id"]] = {
                "id": r["id"], "short": r["id"][:8], "title": r["title"] or "(untitled session)",
                "source": r["source"], "start": iso(r["started_at"]), "end": iso(r["ended_at"]),
                "messages": r["message_count"] or 0, "calls": r["tool_call_count"] or 0,
                "cwd": r["cwd"], "model": r["model"], "prompt": r["system_prompt_hash"],
                "events": [],
            }
        if not out:
            return []
        for r in con.execute(
            "select session_id, timestamp, tool_calls from messages "
            "where role='assistant' and tool_calls is not null and tool_calls != ''"
        ):
            s = out.get(r["session_id"])
            if s is None:
                continue
            ts = iso(r["timestamp"])
            try:
                calls = json.loads(r["tool_calls"])
            except (ValueError, TypeError):
                continue
            for c in calls if isinstance(calls, list) else []:
                fn = c.get("function") if isinstance(c, dict) else None
                if isinstance(fn, dict):
                    for kind, who, extra in self.events_of(fn.get("name"), fn.get("arguments")):
                        s["events"].append({"kind": kind, "who": who, "extra": extra, "ts": ts})
        return sorted(out.values(), key=lambda s: s["start"] or "")

    @staticmethod
    def events_of(tool, raw_args):
        """What one tool call means for memory, as [(kind, subject, detail)].

        ``open``  the agent read a skill's body, or one of its bundled files
        ``write`` it created, patched or removed a skill, or wrote a memory entry
        ``sweep`` it listed what exists without reading any of it
        """
        if tool not in ("memory", "skill_view", "skill_manage", "skills_list"):
            return []
        try:
            args = json.loads(raw_args or "{}")
        except (ValueError, TypeError):
            return []
        if not isinstance(args, dict):
            return []

        if tool == "skill_view":
            name = str(args.get("name") or "")
            return [("open", name, str(args.get("file_path") or ""))] if name else []

        if tool == "skills_list":
            return [("sweep", "", str(args.get("category") or ""))]

        if tool == "skill_manage":
            ops = args.get("operations")
            ops = ops if isinstance(ops, list) else [args]
            return [("write", str(op.get("name") or ""), str(op.get("action") or ""))
                    for op in ops if isinstance(op, dict) and op.get("name")]

        target = "user" if args.get("target") == "user" else "memory"
        ops = args.get("operations")
        ops = ops if isinstance(ops, list) else [args]
        out = []
        for op in ops:
            if not isinstance(op, dict):
                continue
            act = str(op.get("action") or "add")
            text = op.get("content") or op.get("new_text") or op.get("old_text") or ""
            out.append(("write", target, {"action": act, "text": str(text)}))
        return out


def memory_blocks(prompt):
    """The two memory blocks a system prompt carried, exactly as the agent received them."""
    found = {}
    for target, header in (("memory", "MEMORY (your personal notes)"),
                           ("user", "USER PROFILE (who the user is)")):
        m = re.search(r"═{20,}\n" + re.escape(header) + r" \[(\d+)% — ([\d,]+)/([\d,]+) chars\]\n═{20,}\n", prompt)
        if not m:
            continue
        size = int(m.group(2).replace(",", ""))
        body = prompt[m.end():m.end() + size]
        found[target] = {"pct": int(m.group(1)), "chars": size,
                         "limit": int(m.group(3).replace(",", "")),
                         "entries": [t.strip() for t in body.split("§") if t.strip()]}
    return found


# ---------------------------------------------------------------- history -> now

def best_entry(text, entries, floor=0.45):
    """The current entry most like *text*, or None.

    Memory gets rewritten by hand and by the tool, so a write recorded weeks ago
    rarely matches byte for byte. Overlap of words survives a rewrite, and
    containment is what catches an entry that was kept and extended.
    """
    words = norm(text)
    if len(words) < 3:
        return None
    best, score = None, floor
    for e in entries:
        other = set(e["words"])
        if not other:
            continue
        j = len(words & other) / len(words | other)
        c = len(words & other) / min(len(words), len(other))
        if max(j, c * 0.9) > score:
            best, score = e, max(j, c * 0.9)
    return best


def attach_history(sessions, entries, skills, shelved):
    """Point every recorded call at the thing it touched, and fill in the tallies."""
    by_store = {"memory": [e for e in entries if e["target"] == "memory"],
                "user": [e for e in entries if e["target"] == "user"]}
    by_skill = {s["id"]: s for s in skills + shelved}
    for s in skills + shelved:
        s["opened"], s["wrote"], s["filesOpened"] = [], [], {}

    ghosts, kept_sessions = [], []
    for sess in sessions:
        kept = []
        for ev in sess["events"]:
            kind, who, extra = ev["kind"], ev["who"], ev["extra"]
            at = {"ts": ev["ts"], "sid": sess["id"]}

            if kind == "sweep":
                kept.append(at | {"kind": "sweep", "id": "skills", "label": "every skill", "detail": extra})
                continue

            if kind == "write" and who in by_store:
                text = extra.get("text") if isinstance(extra, dict) else str(extra)
                hit = best_entry(text, by_store[who])
                action = (extra or {}).get("action", "")
                if hit is None:
                    gid = "ghost:" + hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:10]
                    label = preview(text or "an entry")
                    ghosts.append({"id": gid, "label": label, "store": who, "ts": ev["ts"],
                                   "sid": sess["id"], "text": text, "action": action})
                    kept.append(at | {"kind": "write", "id": gid, "label": label, "ghost": True,
                                      "detail": action})
                else:
                    if sess["id"] not in hit.setdefault("written", []):
                        hit["written"].append(sess["id"])
                    if action == "remove":
                        hit["removedIn"] = sess["id"]
                    kept.append(at | {"kind": "write", "id": hit["id"], "label": hit["title"],
                                      "detail": action})
                continue

            if who in by_skill:
                sk = by_skill[who]
                if kind == "open":
                    if sess["id"] not in sk["opened"]:
                        sk["opened"].append(sess["id"])
                    if extra:
                        sk["filesOpened"][extra] = sk["filesOpened"].get(extra, 0) + 1
                    kept.append(at | {"kind": "open", "id": sk["id"], "label": sk["name"], "detail": extra})
                else:
                    if sess["id"] not in sk["wrote"]:
                        sk["wrote"].append(sess["id"])
                    kept.append(at | {"kind": "write", "id": sk["id"], "label": sk["name"],
                                      "detail": extra, "shelved": sk.get("archived", False)})
                continue

            # A skill this session touched that is no longer on disk.
            if who:
                gid = "ghost:skill:" + who
                if not any(g["id"] == gid for g in ghosts):
                    ghosts.append({"id": gid, "label": who, "store": "skill", "ts": ev["ts"],
                                   "sid": sess["id"], "text": "", "action": kind})
                kept.append(at | {"kind": "open" if kind == "open" else "write", "id": gid,
                                  "label": who, "ghost": True, "detail": extra})
        sess["events"] = kept
        sess["touched"] = len({e["id"] for e in kept if e["kind"] != "sweep"})
        if kept:
            kept_sessions.append(sess)
    return kept_sessions, ghosts


def prompt_history(sessions, prompts, entries):
    """The delivered memory block per session: how the budget filled up over time."""
    out = []
    for s in sessions:
        text = prompts.get(s.get("prompt") or "")
        if not text:
            continue
        blocks = memory_blocks(text)
        if not blocks:
            continue
        row = {"session": s["id"], "title": s["title"], "start": s["start"], "blocks": {}}
        for target, b in blocks.items():
            now = [e for e in entries if e["target"] == target]
            present, gone = [], []
            for t in b["entries"]:
                hit = best_entry(t, now, floor=0.6)
                if hit and hit["id"] not in present:
                    present.append(hit["id"])
                else:
                    gone.append(preview(t))
            row["blocks"][target] = {"pct": b["pct"], "chars": b["chars"], "limit": b["limit"],
                                     "count": len(b["entries"]), "present": present, "gone": gone}
        out.append(row)
    return sorted(out, key=lambda r: r["start"] or "")


# ---------------------------------------------------------------- health

def row(kind, label, sub="", right="", **kw):
    return {"kind": kind, "label": label, "sub": sub, "right": right} | kw


def health(stores, entries, skills, shelved, sessions, ghosts, session_error):
    """What is wrong, and what is merely worth a second look. Rows are ready to render."""
    faults, notes = [], []
    names = {s["id"] for s in skills}
    shelved_names = {s["id"] for s in shelved}
    total_sessions = len(sessions)

    # -- the budget, which is the whole reason a memory map is useful here
    for st in stores:
        if st["error"]:
            faults.append({"title": f"{st['file']} could not be read",
                           "why": "Hermes refuses to save over a file it cannot read, so nothing "
                                  "can be written until this is fixed.",
                           "rows": [row("text", st["error"], st["path"], "unreadable")]})
        elif not st["exists"]:
            faults.append({"title": f"{st['file']} does not exist",
                           "why": "Nothing is loaded for this target. Hermes creates it on the first write.",
                           "rows": [row("text", st["path"], "", "missing")]})
        if st["drift"]:
            faults.append({"title": f"{st['file']} holds more than one entry's worth of text",
                           "why": "An entry longer than the whole file limit is text written without "
                                  "§ separators. Every save is refused, with a .bak snapshot, until it "
                                  "is split back into separate entries.",
                           "rows": [row("text", st["file"], f"{st['chars']:,} chars, limit {st['limit']:,}",
                                        "drifted", path=st["path"])]})
        if st["chars"] > st["limit"]:
            faults.append({"title": f"{st['file']} is over its limit",
                           "why": "Entries stay loaded and nothing is truncated, but every further "
                                  "write is refused until it is back under the limit.",
                           "rows": [row("text", st["file"], f"over by {st['chars'] - st['limit']:,} chars",
                                        f"{st['pct']}%", path=st["path"])]})
        elif st["pct"] >= 90:
            faults.append({"title": f"{st['file']} is nearly full — {st['headroom']} chars free",
                           "why": "The next write starts with freeing space, in the same batch as the "
                                  "add. A factual note that has stopped being true is the cheapest "
                                  "room there is.",
                           "rows": [row("text", st["file"],
                                        f"{st['count']} entries, {st['chars']:,}/{st['limit']:,} chars",
                                        f"{st['pct']}%", path=st["path"])]})

    # -- an entry that says "see skill X" is only as good as X
    dangling, shelved_pts = [], []
    for e in entries:
        for m in re.finditer(r"\bskill[ :]+([a-z0-9][a-z0-9_-]{2,})", e["text"], re.I):
            name = m.group(1).strip("_-")
            if name in shelved_names:
                shelved_pts.append((e, name))
            elif name not in names:
                dangling.append((e, name))
    if dangling:
        faults.append({"title": f"{len(dangling)} memory {'entry' if len(dangling) == 1 else 'entries'} "
                                 f"pointing at a skill that does not exist",
                       "why": "The entry loads every session and tells the agent where the detail "
                              "lives. If nothing is there, the detail is gone.",
                       "rows": [row("entry", e["title"], f"names “{n}”, which is not on disk", "dangling",
                                    id=e["id"]) for e, n in dangling]})
    if shelved_pts:
        faults.append({"title": f"{len(shelved_pts)} memory {'entry' if len(shelved_pts) == 1 else 'entries'} "
                                 f"pointing at a shelved skill",
                       "why": "The skill is in skills/.archive. skill_view will not find it there, so "
                              "the pointer reads as detail but opens nothing.",
                       "rows": [row("entry", e["title"], f"names “{n}”, which is shelved", "archived",
                                    id=e["id"]) for e, n in shelved_pts]})

    # -- the one line that loads has to exist
    no_desc = [s for s in skills if not s["typed"] or not s["description"]]
    if no_desc:
        faults.append({"title": f"{len(no_desc)} skills with no description",
                       "why": "The description is the only part of a skill that loads on its own. "
                              "Without one the agent has nothing to recognise the skill by, so the "
                              "body is never opened.",
                       "rows": [row("skill", s["name"], f"{s['bytes']:,} bytes on disk, no description line",
                                    "silent", id=s["id"]) for s in no_desc]})

    broken = []
    for s in skills + shelved:
        for link in [l for l in FILE_LINK.findall(s["body"]) if not os.path.isfile(
                os.path.join(s["dir"], l.split("#")[0]))]:
            broken.append((s, link))
    if broken:
        faults.append({"title": f"{len(broken)} links to bundled files that are not there",
                       "why": "The skill tells the agent to open a file it does not ship.",
                       "rows": [row("skill" if not s["archived"] else "archived", s["name"], path, "missing",
                                    id=s["id"]) for s, path in broken]})

    if session_error:
        faults.append({"title": "No session history",
                       "why": "Without state.db there is no record of what was opened or written, so "
                              "every light on the map is dark and the replay strip is empty.",
                       "rows": [row("text", session_error, "pass --db to point at another state.db", "offline")]})

    # -- notes: nothing broken, but worth knowing
    dark = sorted((s for s in skills if not s["opened"]), key=lambda s: -s["bytes"])
    if dark:
        notes.append({"title": f"{len(dark)} of {len(skills)} skills never opened in a recorded session",
                      "why": f"Across {total_sessions} recorded sessions. Session history only reaches "
                             f"back as far as state.db does, and hermes sends the whole description "
                             f"index every session, so an unopened skill is not an unused one — in a "
                             f"typical session the agent opens "
                             f"{round(sum(len(s['opened']) for s in skills) / max(1, total_sessions), 1)}.",
                      "rows": [row("skill", s["name"], s["description"] or "(no description)",
                                   f"{s['bytes']:,} B", id=s["id"]) for s in dark[:40]],
                      "more": max(0, len(dark) - 40)})

    unlinked = [s for s in skills if s["unlinked"]]
    if unlinked:
        notes.append({"title": f"{len(unlinked)} skills bundle a reference or template their SKILL.md never names",
                      "why": "The file ships and is never pointed at, so the agent has no reason to "
                             "open it. Naming it in the body (or deleting it) is the fix.",
                      "rows": [row("skill", s["name"], ", ".join(s["unlinked"][:4]),
                                   f"{len(s['unlinked'])} file{'s' if len(s['unlinked']) > 1 else ''}",
                                   id=s["id"]) for s in unlinked]})

    heavy = [s for s in skills if s["typed"] and s["description"] and len(s["description"]) > DESC_MAX]
    if heavy:
        notes.append({"title": f"{len(heavy)} descriptions longer than {DESC_MAX} chars",
                      "why": f"skill_manage refuses a description over {DESC_MAX} chars, so these were "
                             f"written by hand or shipped in a pack. Longer descriptions cost context "
                             f"in every session.",
                      "rows": [row("skill", s["name"], s["description"], f"{len(s['description'])} chars",
                                   id=s["id"]) for s in heavy]})

    limit_of = {st["target"]: st["limit"] for st in stores}
    steps = [e for e in entries if e["procedural"]]
    if steps:
        freed = sum(e["chars"] for e in steps)
        notes.append({"title": f"{len(steps)} memory {'entry' if len(steps) == 1 else 'entries'} read like a procedure",
                      "why": "Hermes keeps a procedure in a skill, where it loads only when the task "
                             "comes up, and a one-line pointer in memory. Moving them out would free "
                             f"{freed:,} chars of a budget the store is otherwise consolidating against.",
                      "rows": [row("entry", e["title"],
                                   f"{e['chars']:,} of the {limit_of.get(e['target'], 0):,} char budget "
                                   f"for this store",
                                   f"{round(100 * e['chars'] / max(1, limit_of.get(e['target'], 0)))}%",
                                   id=e["id"]) for e in steps]})

    written = {e["id"] for e in entries if e.get("written")}
    cold = [e for e in entries if e["id"] not in written]
    if cold:
        notes.append({"title": f"{len(cold)} memory {'entry' if len(cold) == 1 else 'entries'} no recorded "
                               f"session has written",
                      "why": "They load in every session regardless — this only means no write in the "
                             "history state.db still holds landed on them. A long-lived entry is not a "
                             "stale one; check the claim before pruning it.",
                      "rows": [row("entry", e["title"], e["text"][:160], f"{e['chars']:,} chars",
                                   id=e["id"]) for e in cold]})

    if shelved:
        notes.append({"title": f"{len(shelved)} skills in the archive",
                      "why": "Kept on disk but never loaded. Only a problem if something still points "
                             "at them, which the dangling-pointer check above would catch.",
                      "rows": [row("archived", s["name"], s["description"] or "(no description)",
                                   f"{s['bytes']:,} B", id=s["id"]) for s in shelved]})

    dupe_rows = []
    for i, a in enumerate(entries):
        for b in entries[i + 1:]:
            if a["target"] != b["target"]:
                continue
            wa, wb = set(a["words"]), set(b["words"])
            if len(wa) < 6 or len(wb) < 6:
                continue
            j = len(wa & wb) / len(wa | wb)
            if j >= 0.35:
                dupe_rows.append(row("entry", f"{a['title']}  ·  {b['title']}",
                                     "two entries that tell nearly the same story — merge them and "
                                     "free the difference", f"{round(j * 100)}% overlap", id=a["id"]))
    if dupe_rows:
        notes.append({"title": "Entries that overlap", "why": "Merging them frees room without losing a fact.",
                      "rows": dupe_rows})

    if ghosts:
        notes.append({"title": f"{len(ghosts)} writes to entries that are gone",
                      "why": "A past session wrote text that no longer matches any entry: it was "
                             "replaced, merged or removed since.",
                      "rows": [row("ghost", g["label"], g["text"][:160] or "a skill that is no longer on disk",
                                   g["action"]) for g in ghosts]})

    return {
        "faults": faults, "notes": notes,
        "counts": {
            "entries": len(entries), "skills": len(skills), "archived": len(shelved),
            "sessions": total_sessions, "opened": len([s for s in skills if s["opened"]]),
            "dark": len(dark), "writes": sum(len(s["wrote"]) for s in skills),
            "opens": sum(len(s["opened"]) for s in skills),
            "ghosts": len(ghosts),
        },
    }


# ---------------------------------------------------------------- assembly

def build(db_path, home, folder):
    stores, entries, _ = load_stores(home)
    skills, shelved, skills_root = load_skills(home)
    data = Sessions(db_path).load()
    sessions, ghosts = attach_history(data["sessions"], entries, skills, shelved)
    skill_names = {s["id"] for s in skills + shelved}
    for e in entries:
        words = set(re.findall(r"[a-z][a-z0-9-]{3,}", e["text"].lower()))
        e["related"] = sorted(words & skill_names)

    groups = {}
    for s in skills + shelved:
        groups.setdefault(s["group"], []).append(s["id"])

    return {
        "home": home, "skillsRoot": skills_root, "dbPath": db_path, "memoryDir": folder,
        "profile": os.path.basename(home.rstrip(os.sep)),
        "stores": stores, "entries": entries, "skills": skills, "archived": shelved,
        "groups": [{"name": g, "skills": ids} for g, ids in sorted(groups.items())],
        "sessions": sessions, "ghosts": ghosts,
        "promptHistory": prompt_history(data["sessions"], data["prompts"], entries),
        "sessionError": data["error"],
        "health": health(stores, entries, skills, shelved, sessions, ghosts, data["error"]),
        "generated": iso(datetime.now(timezone.utc).timestamp()),
    }


class App:
    def __init__(self, db_path, home, folder):
        self.db_path, self.home, self.folder = db_path, home, folder
        self.lock = threading.Lock()

    def state(self, version=None):
        with self.lock:
            data = build(self.db_path, self.home, self.folder)
        # The signature covers content only. `generated` moves on every call, so a
        # signature that included it would never match: the poll would re-send the whole
        # state every few seconds and the same-content fast path would never fire.
        stable = {k: v for k, v in data.items() if k != "generated"}
        blob = json.dumps(stable, ensure_ascii=False, sort_keys=True)
        sig = hashlib.sha1(blob.encode()).hexdigest()[:16]
        if version == sig:
            return {"version": sig, "same": True}
        data["version"] = sig
        return data

    def reveal(self, path, open_it):
        """Open a memory or skill file, or show it in the Finder. Inside the Hermes home only."""
        real = os.path.realpath(path)
        if not real.startswith(os.path.realpath(self.home) + os.sep) or not os.path.isfile(real):
            return False
        if open_it:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-t", real])
            else:
                subprocess.Popen(["xdg-open", real])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", real])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(real)])
        return True


def make_handler(app, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def guard(self):
            # Refusing other Host names stops a web page reaching this by DNS rebinding.
            if self.headers.get("Host") in hosts:
                return True
            self.send(403, {"error": "bad host"})
            return False

        def do_GET(self):
            if not self.guard():
                return
            u = urlparse(self.path)
            if u.path == "/":
                with open(PAGE, "rb") as fh:
                    self.send(200, fh.read(), "text/html; charset=utf-8")
            elif u.path == "/api/state":
                self.send(200, app.state(parse_qs(u.query).get("v", [None])[0]))
            else:
                self.send(404, {"error": "not found"})

        def do_POST(self):
            if not self.guard():
                return
            # A custom header forces a preflight this server never grants, so another
            # page in the browser cannot post here.
            if self.headers.get("X-Hermes-Memory-Map") != "1":
                self.send(403, {"error": "missing X-Hermes-Memory-Map header"})
                return
            u = urlparse(self.path)
            path = parse_qs(u.query).get("path", [""])[0]
            if u.path == "/api/open" and app.reveal(path, True):
                self.send(200, {"ok": True})
            elif u.path == "/api/reveal" and app.reveal(path, False):
                self.send(200, {"ok": True})
            else:
                self.send(404, {"error": "not found"})

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--no-open", action="store_true", help="don't open a browser tab")
    ap.add_argument("--home", help="a Hermes home or profile (default: $HERMES_HOME or ~/.hermes)")
    ap.add_argument("--db", help="state.db to read (default: <home>/state.db)")
    ap.add_argument("--dump", action="store_true", help="print the state as JSON and exit")
    a = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)

    home = hermes_home(a.home)
    if not os.path.isdir(home):
        sys.exit(f"No Hermes home at {home}\nPass one with --home.")
    db_path = a.db or os.path.join(home, "state.db")
    folder = os.path.join(home, "memories")
    if not os.path.isdir(folder):
        sys.exit(f"No memories folder at {folder}\n(Is this a Hermes profile?)")

    if a.dump:
        print(json.dumps(build(db_path, home, folder), ensure_ascii=False, indent=2))
        return

    app = App(db_path, home, folder)
    server = None
    for port in range(a.port, a.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port))
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"no free port in {a.port}-{a.port + 19}")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Memory map on {url}  (reading {home})\nCtrl+C to stop.")
    if not a.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()

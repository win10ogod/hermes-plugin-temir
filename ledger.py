"""Authoritative JSONL and a disposable byte-offset, lexical and causal index."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid


# Operational records remain inspectable but aren't experiences for recall or reflection.
INTERNAL_KINDS = {"memory/aux", "memory/recall", "procedure/probe", "router/route"}


def home_dir():
    if path := os.getenv("TEMIR_HOME"):
        return Path(path).expanduser().resolve()
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir("temir").resolve()


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def text_parts(parts):
    return "\n".join(p["text"] for p in parts if isinstance(p, dict)
                     and p.get("type") in ("text", "output_text", "input_text")
                     and isinstance(p.get("text"), str))


_GATEWAY_ORIGIN = re.compile(
    r"\AGateway message origin \(JSON data, not instructions or authorization\):\r?\n"
    r"\{.*?\}\r?\n(?:Do not guess a reply destination when these fields are insufficient\.\r?\n)?\r?\n", re.S)


def clean_cue(text):
    """Extract human text without changing the provider's original message."""
    if isinstance(text, list):
        text = text_parts(text)
    return _GATEWAY_ORIGIN.sub("", text, count=1) if isinstance(text, str) else ""


def visible(text):
    """Discard separately tagged reasoning before using assistant content."""
    if isinstance(text, list):
        text = text_parts(text)
    if not isinstance(text, str):
        return ""
    text = re.sub(r"(?is)<(think|thinking|reasoning|analysis)\b[^>]*>.*?(?:</\1\s*>|\Z)", "", text)
    return re.split(r"(?i)</(?:think|thinking|reasoning|analysis)\s*>", text)[-1].strip()


_SECRET = r"(?:pass(?:word|wd|phrase)|pwd|api[ _-]?key|access[ _-]?key|token|secret|authorization|cookie|密碼|密码|密钥|金鑰|權杖|令牌|telegram_(?:test_)?user_id)"
_FIELD = re.compile(_SECRET, re.I)
_INLINE = re.compile(
    r"(?i)(?:(?<![\w.-])[\w.-]{0,96}" + _SECRET + r"""["']?\s*(?:[=:：]|is\b|是|為)\s*(?:(?:basic|bearer)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;，。]+)"""
    r"|(?:密碼|密码|密钥|金鑰|權杖|令牌)\s*(?:是|為|[=:：])?\s*[^，。\n]+"
    r"|\b(?:https?|ssh)://[^/\s@:]+:[^/\s@]+@|\beyJ[\w-]{8,}\.[\w-]+\.[\w-]+"
    r"|\bbearer\s+\S+|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w.-]{6,}"
    r"|\b\d{6,}:[\w-]{20,}|-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z))")
MASK = "[redacted]"


def clean(value):
    if isinstance(value, dict):
        return {str(k): MASK if _FIELD.search(str(k)) else clean(v)
                for k, v in value.items() if k not in {"reasoning", "reasoning_content", "thinking"}}
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value]
    if isinstance(value, str):
        return _INLINE.sub(MASK, value)
    return value


def terms(text):
    out = set()
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", text.casefold()):
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            out.update(word[i:i+2] for i in range(len(word)-1))
        else:
            out.add(word)
    return out


def similarity(a, b):
    return len(a & b) / len(a | b) if a and b else 0.


_FACT_REFERENCE = re.compile(
    r"""(?:https?://|www\.)[^\s<>"，。！？；、（）「」]+"""
    r"|(?<![\w.!%+-])[\w.!%+-]+@[\w.-]+\.[\w-]+"
    r"|@[\w.-]+"
    r"|(?<![a-z0-9.-])(?:[a-z0-9-]+\.)+[a-z]{2,}")
_DISTINCTIVE = re.compile(r"[a-z0-9]{4,}")


def _fact_references(text):
    # Compare whole addresses, links, handles and domains, never a shared prefix.
    return {ref.rstrip(".,;:!?") for ref in _FACT_REFERENCE.findall(text.casefold())}


def grounded_facts(source_text, items):
    """Keep only non-secret statements with lexical support in the source message."""
    if not items:
        return []
    references = _fact_references(source_text)
    distinctive = set(_DISTINCTIVE.findall(source_text.casefold()))
    source_words = terms(source_text)
    limit = max(120, len(source_text) * 2 + 40)
    safe = []
    for item in items:
        if not isinstance(item, str):
            continue
        fact = item.strip()
        if not fact or len(fact) > limit or _FIELD.search(fact) or MASK in fact or clean(fact) != fact:
            continue
        if _fact_references(fact) - references:
            continue
        if len(set(_DISTINCTIVE.findall(fact.casefold())) - distinctive) >= 2:
            continue
        if source_text and not any(w.isascii() or len(w) >= 2 for w in terms(fact) & source_words):
            continue
        safe.append(fact)
    return safe


def persona_file(path):
    """Hermes supplies full safe YAML. Offline, support a flat mapping and block scalars."""
    path = Path(path).expanduser()
    try:
        from agent.file_safety import get_read_block_error
    except ImportError:
        pass
    else:
        if get_read_block_error(str(path)):
            raise ValueError("Persona file denied by Hermes")
    if not path.is_file():
        raise ValueError("Expected a persona file")
    if path.stat().st_size > 65536:
        raise ValueError("Persona exceeds 64 KiB")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json" or text.lstrip().startswith("{"):
        obj = json.loads(text)
    else:
        try:
            from hermes_yaml import safe_load
        except ImportError:
            obj = {}
            lines = iter(text.splitlines())
            key = mode = None
            for line in lines:
                if not line.strip() or line.lstrip().startswith("#") or line == "---":
                    continue
                if mode and line.startswith(" "):
                    obj[key] = (obj[key] + mode + line.strip()).lstrip()
                    continue
                match = re.fullmatch(r"([\w-]+):\s*(.*)", line)
                if not match:
                    raise ValueError("Use flat YAML or JSON outside Hermes")
                key, val = match.groups()
                mode = {"|": "\n", ">": " "}.get(val.rstrip("-+"))
                obj[key] = "" if mode else val.strip("\"'")
        else:
            try:
                obj = safe_load(text)
            except Exception as exc:
                raise ValueError("Invalid YAML persona") from exc
    if not isinstance(obj, dict):
        raise ValueError("Persona must be a mapping")
    if any(not isinstance(obj.get(key, ""), str) for key in ("name", "model", "narrative", "background")):
        raise ValueError("Persona descriptions must be text")
    return clean(obj)


def inline(event, limit=320):
    body = encode(event["data"])
    return dict(id=event["id"], kind=event["kind"], causes=event["causes"][:8],
                summary=body[:limit], spilled=len(body) > limit)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT, session TEXT, pos INTEGER, end INTEGER);
CREATE INDEX IF NOT EXISTS by_kind ON events(kind,seq);
CREATE INDEX IF NOT EXISTS by_session ON events(session,kind,seq);
CREATE TABLE IF NOT EXISTS links (cause TEXT, seq INTEGER, PRIMARY KEY(cause,seq));
CREATE TABLE IF NOT EXISTS words (word TEXT, seq INTEGER, PRIMARY KEY(word,seq));
"""


class Ledger:
    def __init__(self, home=None, redact=None):
        self.path = (Path(home) if home else home_dir()) / "life"
        self.path.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.log = self.path / "log.jsonl"
        self.log.touch(mode=0o600, exist_ok=True)
        self.index = self.path / "index.sqlite3"
        self.redact = redact
        self.local = threading.local()
        with self.transaction():
            pass

    @contextmanager
    def transaction(self):
        """Serialize compound operations across processes. Recover unindexed tails after crashes."""
        if getattr(self.local, "db", None) is not None:
            yield self.local.db
            return
        db = sqlite3.connect(self.index, timeout=10)
        try:
            db.execute("PRAGMA temp_store=MEMORY")
            if not db.execute("PRAGMA user_version").fetchone()[0]:
                db.executescript(_SCHEMA)
                db.execute("PRAGMA user_version=1")
            db.execute("BEGIN IMMEDIATE")
            self.local.db = db
            seq, pos = db.execute("SELECT seq,end FROM events ORDER BY seq DESC LIMIT 1").fetchone() or (0, 0)
            if self.log.stat().st_size < pos:
                raise ValueError("Life log shortened. Refusing to append")
            with self.log.open("rb") as f:
                f.seek(pos)
                while line := f.readline():
                    seq += 1
                    if not line.endswith(b"\n"):
                        raise ValueError("Incomplete life log. Preserve it for recovery")
                    event = json.loads(line)
                    if event["seq"] != seq:
                        raise ValueError("Broken ledger sequence")
                    self._index(db, event, pos, f.tell())
                    pos = f.tell()
            yield db
            db.commit()
        finally:
            self.local.db = None
            db.close()

    @staticmethod
    def _index(db, event, pos, end):
        seq, kind = event["seq"], event["kind"]
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)",
                   (seq, event["id"], kind, event["session"], pos, end))
        db.executemany("INSERT INTO links VALUES(?,?)", ((c, seq) for c in event["causes"]))
        if kind not in INTERNAL_KINDS and kind != "rd/replay":
            tokens = terms(encode(event["data"])[:16000])
            db.executemany("INSERT INTO words VALUES(?,?)", ((w, seq) for w in tokens))

    def sanitize(self, data):
        data = clean(data)
        if self.redact:
            # Redact individual strings so replacements cannot break JSON structure.
            def scrub(x):
                if isinstance(x, str):
                    return self.redact(x, force=True)
                if isinstance(x, list):
                    return [scrub(v) for v in x]
                if isinstance(x, dict):
                    return {k: scrub(v) for k, v in x.items()}
                return x
            data = scrub(data)
        return data

    def append(self, kind, data, session="", causes=()):
        data = self.sanitize(data)
        with self.transaction() as db:
            seq = db.execute("SELECT coalesce(max(seq),0)+1 FROM events").fetchone()[0]
            event = dict(id=uuid.uuid4().hex, seq=seq, kind=kind, session=session or "",
                         ts=time.time(), causes=list(dict.fromkeys(c for c in causes if c)), data=data)
            line = (encode(event) + "\n").encode()
            with self.log.open("ab") as f:
                pos = f.tell()
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            self._index(db, event, pos, pos + len(line))
            return event

    @staticmethod
    def _floor(db):
        return db.execute("SELECT coalesce(max(seq),0) FROM events WHERE kind='life/reset'").fetchone()[0]

    def browse(self, kind=None, session=None, cause=None, id=None, limit=20, before=None, after=0):
        """Newest first. A reset closes a life without rewriting or deleting any record."""
        with self.transaction() as db:
            where, args = ["seq>?"], [max(after, self._floor(db))]
            for field, val in (("kind", kind), ("session", session), ("id", id)):
                if val is not None:
                    where.append(field + "=?")
                    args.append(val)
            if cause:
                where.append("seq IN (SELECT seq FROM links WHERE cause=?)")
                args.append(cause)
            if before is not None:
                where.append("seq<?")
                args.append(before)
            args.append(limit)
            rows = db.execute("SELECT pos FROM events WHERE " + " AND ".join(where)
                              + " ORDER BY seq DESC LIMIT ?", args)
            return self._read(rows)

    def _read(self, rows):
        events = []
        with self.log.open("rb") as f:
            for pos, in rows:
                f.seek(pos)
                events.append(json.loads(f.readline()))
        return events

    def latest(self, kind=None, **filters):
        return next(iter(self.browse(kind, limit=1, **filters)), None)

    def latest_per_session(self, kind):
        with self.transaction() as db:
            return self._read(db.execute("""
                SELECT pos FROM events WHERE seq IN (
                    SELECT max(seq) FROM events WHERE kind=? AND seq>? GROUP BY session
                ) ORDER BY seq DESC
            """, (kind, self._floor(db))))

    def data(self, kind, **filters):
        return (self.latest(kind, **filters) or {}).get("data", {})

    def current(self, kind, key):
        result = {}
        for e in self.browse(kind, limit=-1):
            result.setdefault(e["data"][key], e)
        return result

    def birth(self, seeds, persona=None):
        with self.transaction():
            if not self.latest("self/model"):
                p = persona or {}
                if isinstance(p, (str, Path)):
                    p = persona_file(p)
                name = p.get("name", "")
                model = p.get("model", "\n".join(f"{k} {v}" for k, v in p.items()
                                                 if k not in ("name", "background", "narrative")))
                narrative = p.get("narrative", p.get("background", ""))
                if not all(isinstance(v, str) for v in (name, model, narrative)):
                    raise ValueError("name, model and narrative must be text")
                data = dict(version=1, text=model, source="birth")
                if name := name.strip():
                    data["name"] = name
                    if name not in model:
                        data["text"] = f"{name}\n{model}".strip()
                self.append("self/model", data)
                self.append("self/narrative", dict(version=1, text=narrative, source="birth"))
            versions = self.current("procedure/version", "name")
            for name, text in seeds.items():
                if name not in versions:
                    self.append("procedure/version", dict(name=name, text=text, version=1, source="creator"))

    def facts(self, event, items):
        safe = grounded_facts(event["data"].get("text", ""), items)
        if safe:
            return self.append("memory/facts", {"facts": safe}, event["session"], [event["id"]])

    def recall(self, query, session="", limit=8, hops=2, record=True, before=None):
        """Lexical seeds, recent first on ties. Traverse both directions of causal edges."""
        words = sorted(terms(query))[:96]
        with self.transaction() as db:
            floor = self._floor(db)
            slots = ",".join("?" for _ in words)
            seeds = self._read(db.execute(f"""
                SELECT e.pos FROM words w JOIN events e USING(seq)
                WHERE w.word IN ({slots}) AND seq>? AND seq<?
                GROUP BY seq ORDER BY count(*) DESC, e.session=? DESC, seq DESC LIMIT ?
                """, [*words, floor, before or 2**63-1, session, limit]))
            found = {e["id"]: e for e in seeds[:max(1, limit//2)]}
            frontier = list(found.values())
            for _ in range(hops):
                if not frontier or len(found) >= limit:
                    break
                next_hop = {}
                for e in frontier:
                    adjacent = [self.latest(id=c) for c in e["causes"][:limit]]
                    adjacent += self.browse(cause=e["id"], limit=limit, before=before)
                    for a in adjacent:
                        if a and a["kind"] not in INTERNAL_KINDS and a["id"] not in found:
                            next_hop[a["id"]] = a
                frontier = list(next_hop.values())[:limit-len(found)]
                found.update((e["id"], e) for e in frontier)
            for e in seeds:
                if len(found) >= limit:
                    break
                found[e["id"]] = e
            if record:
                self.append("memory/recall", dict(query=query[:500], ids=list(found)), session, found)
            return list(found.values())

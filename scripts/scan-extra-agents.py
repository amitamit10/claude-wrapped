#!/usr/bin/env python3
"""Scan non-Claude-Code local agents and optional VPS Hermes DB for Wrapped."""

import argparse
import glob
import json
import os
import re
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

GAP_CAP_MS = 10 * 60 * 1000

CATEGORIES = [
    ("Building apps & sites", re.compile(r"\b(build|app|website|site|landing page|component|frontend|front-end|react|next\.?js|ui|page|feature|implement|dashboard|game|prototype|mvp|extension)\b", re.I)),
    ("Fixing bugs", re.compile(r"\b(bug|bugs|error|errors|fix|fixing|broken|crash|crashing|failing|fails|doesn'?t work|not working|issue|traceback|exception|stack trace|debug)\b", re.I)),
    ("Automation & agents", re.compile(r"\b(automate|automation|workflow|n8n|zapier|make\.com|agent|agents|cron|schedule|scheduled|webhook|integration|mcp|pipeline|bot|scrape|scraper)\b", re.I)),
    ("Writing & content", re.compile(r"\b(write|writing|rewrite|script|post|linkedin|email|copy|blog|article|caption|newsletter|youtube|outline|tweet|thread|hook|title|description|proposal)\b", re.I)),
    ("Data & analysis", re.compile(r"\b(data|analy[sz]e|analysis|csv|spreadsheet|sheet|excel|chart|report|metrics|sql|database|numbers|stats|dashboard|forecast)\b", re.I)),
    ("Research & learning", re.compile(r"\b(research|explain|what is|how does|how do|learn|compare|summari[sz]e|understand|teach|why does|find out)\b", re.I)),
    ("Design & media", re.compile(r"\b(design|logo|thumbnail|image|images|video|animation|animate|color|font|style|brand|branding|figma|render|edit|photo|music)\b", re.I)),
    ("DevOps & setup", re.compile(r"\b(deploy|deployment|install|setup|set up|config|configure|server|docker|git|github|vercel|netlify|env|ssh|vps|aws|domain|dns|ci)\b", re.I)),
    ("Refactoring & cleanup", re.compile(r"\b(refactor|clean ?up|organi[sz]e|rename|simplify|restructure|reorgani[sz]e|migrate|migration|tidy)\b", re.I)),
    ("Testing & review", re.compile(r"\b(test|tests|testing|review|audit|verify|check|qa|lint|coverage)\b", re.I)),
]

LANGS = {
    "ts": "TypeScript", "tsx": "TypeScript", "js": "JavaScript", "jsx": "JavaScript", "mjs": "JavaScript", "cjs": "JavaScript",
    "py": "Python", "ipynb": "Python", "rb": "Ruby", "go": "Go", "rs": "Rust", "java": "Java", "kt": "Kotlin", "swift": "Swift",
    "c": "C", "h": "C", "cpp": "C++", "cc": "C++", "hpp": "C++", "cs": "C#", "php": "PHP", "scala": "Scala", "dart": "Dart",
    "lua": "Lua", "r": "R", "jl": "Julia", "ex": "Elixir", "exs": "Elixir", "sol": "Solidity", "zig": "Zig", "vue": "Vue", "svelte": "Svelte",
    "html": "HTML", "htm": "HTML", "css": "CSS", "scss": "CSS", "sass": "CSS", "less": "CSS",
    "md": "Markdown", "mdx": "Markdown", "txt": "Plain text", "rst": "Plain text",
    "json": "JSON", "jsonl": "JSON", "yaml": "YAML", "yml": "YAML", "toml": "TOML", "xml": "XML", "csv": "CSV", "tsv": "CSV",
    "sql": "SQL", "sh": "Shell", "bash": "Shell", "zsh": "Shell", "ps1": "PowerShell", "bat": "Shell", "dockerfile": "Docker",
    "svg": "SVG", "tf": "Terraform", "prisma": "Prisma", "graphql": "GraphQL", "gql": "GraphQL",
}

RE_PLEASE = re.compile(r"\b(please|pls|plz)\b")
RE_THANKS = re.compile(r"\b(thank you|thanks|thx|ty|appreciate it)\b")
RE_SORRY = re.compile(r"\b(sorry|my bad|apologies)\b")
RE_SWEARS = re.compile(r"\b(wtf|wth|ffs|fuck\w*|shit\w*|damn\w*|goddamn|ugh+|bruh)\b")
RE_PUSHBACK = re.compile(r"\b(that'?s wrong|still (not|broken|doesn'?t|isn'?t)|not what i (asked|wanted)|doesn'?t work|try again|you broke|nope)\b")
RE_WOW = re.compile(r"\b(wow|amazing|incredible|perfect|beautiful|love it|nailed it|awesome|insane)\b")
RE_ABS_RIGHT = re.compile(r"absolutely right", re.I)
RE_GREAT_Q = re.compile(r"great question", re.I)
RE_GIT_COMMIT = re.compile(r"\bgit\b[^\n]*\bcommit\b")
RE_GIT_PUSH = re.compile(r"\bgit\b[^\n]*\bpush\b")
RE_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)


def word_count(s: str) -> int:
    return len(s.split()) if s else 0


def categorize(text: str) -> str:
    if not text:
        return "Everything else"
    low = text.lower()
    best_name, best = None, 0
    for name, rx in CATEGORIES:
        cnt = len(rx.findall(low))
        if cnt > best:
            best, best_name = cnt, name
    return best_name or "Everything else"


def project_name(cwd: str | None) -> str | None:
    if not cwd:
        return None
    root = re.split(r"[\\/]\.claude[\\/]worktrees[\\/]", cwd)[0]
    root = root.rstrip("/\\")
    if not root:
        return None
    base = os.path.basename(root)
    cleaned = re.sub(r"[-_][0-9a-f]{6,}$", "", base, flags=re.I)
    return cleaned or base or None


def parse_ts(val) -> int | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if val <= 0:
            return None
        return int(val * 1000) if val < 1e11 else int(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if s.isdigit():
            return parse_ts(int(s))
        try:
            s_norm = s.replace("Z", "+00:00")
            if "." in s_norm and "+" in s_norm:
                head, tail = s_norm.split("+", 1)
                main, frac = head.split(".", 1)
                s_norm = f"{main}.{frac[:6]}+{tail}"
            dt = datetime.fromisoformat(s_norm)
            return int(dt.timestamp() * 1000)
        except Exception:
            return None
    return None


def local_dt(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000.0)


def day_key(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"


def js_weekday(dt: datetime) -> int:
    return (dt.weekday() + 1) % 7


class Collector:
    def __init__(self, year: int):
        self.year = year
        self.year_start_ms = int(datetime(year, 1, 1, 0, 0, 0).timestamp() * 1000)
        self.year_end_ms = int(datetime(year + 1, 1, 1, 0, 0, 0).timestamp() * 1000)
        self.agg = {
            "files": 0, "bytes": 0, "subagentFiles": 0,
            "models": {},
            "tools": {}, "skills": {}, "slash": {}, "mcp": {}, "agentTypes": {}, "langs": {},
            "hours": [0] * 24, "weekdays": [0] * 7,
            "days": {},
            "sessions": [],
            "prompts": 0, "promptWords": 0, "slashPrompts": 0,
            "please": 0, "thanks": 0, "sorry": 0, "swears": 0, "pushback": 0,
            "allCaps": 0, "questions": 0, "wow": 0,
            "interrupts": 0, "absolutelyRight": 0, "greatQuestion": 0,
            "claudeWords": 0, "assistantTurns": 0,
            "gitCommits": 0, "gitPushes": 0, "webSearches": 0, "webFetches": 0,
            "subagentsSpawned": 0, "todoUpdates": 0,
            "linesWritten": 0, "filesTouched": 0,
            "entrypoints": {}, "versions": {},
            "firstPrompt": None, "longestPrompt": None,
        }
        self.minutes = set()
        self.file_set = set()
        self.sources = {}

    def src(self, key: str, name: str):
        if key not in self.sources:
            self.sources[key] = {
                "id": key, "name": name,
                "sessions": 0, "prompts": 0, "replies": 0,
                "activeMs": 0, "tokens": 0, "subagents": 0,
            }
        return self.sources[key]

    def day(self, dk: str):
        d = self.agg["days"].get(dk)
        if d is None:
            d = {"prompts": 0, "msgs": 0, "minutes": 0.0, "tokens": 0, "sessions": 0}
            self.agg["days"][dk] = d
        return d

    def inc(self, bucket: str, key: str, n: int = 1):
        if not key:
            return
        d = self.agg[bucket]
        d[key] = d.get(key, 0) + n

    def add_model_tokens(self, model: str, inp=0, out=0, cr=0, cw=0, msgs=0, dk=None, src_obj=None):
        model = (model or "unknown").strip()
        if not model or model == "<synthetic>":
            return 0
        mm = self.agg["models"].get(model)
        if mm is None:
            mm = {"msgs": 0, "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
            self.agg["models"][model] = mm
        mm["msgs"] += msgs
        mm["input"] += max(0, int(inp or 0))
        mm["output"] += max(0, int(out or 0))
        mm["cacheRead"] += max(0, int(cr or 0))
        mm["cacheWrite"] += max(0, int(cw or 0))
        tok = max(0, int(inp or 0)) + max(0, int(out or 0)) + max(0, int(cr or 0)) + max(0, int(cw or 0))
        if dk:
            self.day(dk)["tokens"] += tok
        if src_obj is not None:
            src_obj["tokens"] += tok
        return tok

    def mark_minutes(self, start_ms: int, end_ms: int):
        a = max(0, (start_ms - self.year_start_ms) // 60000)
        b = min(367 * 1440 - 1, (end_ms - self.year_start_ms) // 60000)
        for i in range(a, b + 1):
            self.minutes.add(i)

    def in_year(self, ts_ms: int | None) -> bool:
        return ts_ms is not None and self.year_start_ms <= ts_ms < self.year_end_ms

    def score_prompt(self, prompt: str, ts_ms: int, proj: str | None, src_obj=None):
        t = (prompt or "").strip()
        if not t:
            return 0
        dt = local_dt(ts_ms)
        dk = day_key(dt)
        words = word_count(t)
        A = self.agg
        A["prompts"] += 1
        A["promptWords"] += words
        self.day(dk)["prompts"] += 1
        A["hours"][dt.hour] += 1
        A["weekdays"][js_weekday(dt)] += 1
        if src_obj is not None:
            src_obj["prompts"] += 1

        low = t.lower()
        if RE_PLEASE.search(low): A["please"] += 1
        if RE_THANKS.search(low): A["thanks"] += 1
        if RE_SORRY.search(low): A["sorry"] += 1
        if RE_SWEARS.search(low): A["swears"] += 1
        if RE_PUSHBACK.search(low): A["pushback"] += 1
        if RE_WOW.search(low): A["wow"] += 1
        if "?" in t: A["questions"] += 1
        letters = re.sub(r"[^A-Za-z]", "", t)
        if len(letters) >= 12 and sum(1 for ch in letters if ch.isupper()) / len(letters) > 0.75:
            A["allCaps"] += 1

        snippet = re.sub(r"\s+", " ", t)[:160]
        if A["firstPrompt"] is None or ts_ms < A["firstPrompt"]["ts"]:
            A["firstPrompt"] = {"ts": ts_ms, "text": snippet, "project": proj}
        if A["longestPrompt"] is None or words > A["longestPrompt"]["words"]:
            A["longestPrompt"] = {"ts": ts_ms, "words": words}
        return words

    def score_reply(self, text: str):
        if not text:
            return
        self.agg["claudeWords"] += word_count(text)
        if RE_ABS_RIGHT.search(text): self.agg["absolutelyRight"] += 1
        if RE_GREAT_Q.search(text): self.agg["greatQuestion"] += 1

    def record_lang_file(self, fp: str | None, weight: int = 1, is_write: bool = False):
        if not fp or not isinstance(fp, str):
            return
        base = os.path.basename(fp).lower()
        ext = "dockerfile" if base == "dockerfile" else (base.rsplit(".", 1)[-1] if "." in base else "")
        lang = LANGS.get(ext)
        if lang:
            self.inc("langs", lang, weight)
        if is_write and len(self.file_set) < 200000:
            self.file_set.add(fp)

    def record_cmd(self, cmd: str | None):
        if not cmd or not isinstance(cmd, str):
            return
        if RE_GIT_COMMIT.search(cmd): self.agg["gitCommits"] += 1
        if RE_GIT_PUSH.search(cmd): self.agg["gitPushes"] += 1

    def finalize_session(self, proj: str | None, cwd: str | None, start_ms: int, end_ms: int,
                         active_ms: int, prompts: int, msgs: int, tokens: int, entry: str,
                         text_buf: str, days_set: set, src_obj=None):
        if not start_ms or (prompts == 0 and msgs == 0):
            return
        for dk in days_set:
            self.day(dk)["sessions"] += 1
        sd = local_dt(start_ms)
        self.agg["sessions"].append({
            "project": proj or "unknown",
            "cwd": cwd,
            "start": start_ms,
            "end": end_ms,
            "activeMin": round(active_ms / 60000),
            "prompts": prompts,
            "msgs": msgs,
            "tokens": tokens,
            "entry": entry,
            "cat": categorize(text_buf),
            "weekday": js_weekday(sd),
        })
        if src_obj is not None and prompts > 0:
            src_obj["sessions"] += 1
            src_obj["activeMs"] += active_ms


def merge_collector(dst: Collector, src_c: Collector):
    A, B = dst.agg, src_c.agg
    for k, v in B.items():
        if isinstance(v, (int, float)):
            A[k] = A.get(k, 0) + v
        elif k == "sessions":
            A[k].extend(v)
        elif isinstance(v, list):
            A[k] = [x + y for x, y in zip(A[k], v)]
        elif k == "firstPrompt":
            if v and (A[k] is None or v["ts"] < A[k]["ts"]):
                A[k] = v
        elif k == "longestPrompt":
            if v and (A[k] is None or v["words"] > A[k]["words"]):
                A[k] = v
        elif isinstance(v, dict):
            bucket = A.setdefault(k, {})
            for kk, vv in v.items():
                if isinstance(vv, (int, float)):
                    bucket[kk] = bucket.get(kk, 0) + vv
                elif isinstance(vv, dict):
                    sub = bucket.setdefault(kk, {})
                    for sk, sv in vv.items():
                        sub[sk] = sub.get(sk, 0) + sv
    dst.minutes |= src_c.minutes
    if len(dst.file_set) < 200000:
        dst.file_set |= src_c.file_set
    for sk, sv in src_c.sources.items():
        d = dst.src(sk, sv["name"])
        for f in ("sessions", "prompts", "replies", "activeMs", "tokens", "subagents"):
            d[f] += sv[f]


def iter_codex_lines(path: str):
    if path.endswith(".zst"):
        p = subprocess.Popen(["zstd", "-dcq", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        assert p.stdout is not None
        for raw in p.stdout:
            yield raw.decode("utf-8", "replace")
        p.wait()
    else:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                yield line


def map_codex_tool(name: str) -> str:
    n = (name or "unknown").strip()
    if n.startswith("mcp__"):
        return n
    low = n.lower()
    if low in ("exec_command", "shell", "shell_command", "write_stdin"):
        return "Bash"
    if low == "exec":
        return "js"
    if low == "apply_patch":
        return "Edit"
    if low == "read_file":
        return "Read"
    if low == "write_file":
        return "Write"
    if low in ("web_search", "web_search_call"):
        return "WebSearch"
    if low in ("spawn_agent", "agent"):
        return "Agent"
    return n


def parse_one_codex_file(fp: str, year: int):
    try:
        st = os.stat(fp)
    except OSError:
        return None
    if datetime.fromtimestamp(st.st_mtime).year < year:
        return None

    C = Collector(year)
    src = C.src("codex", "Codex")
    C.agg["files"] += 1
    C.agg["bytes"] += st.st_size

    is_sub = False
    fork_meta_ts_str = None
    cwd = None
    model = "codex"
    start_ms = 0
    end_ms = 0
    last_ms = 0
    active_ms = 0
    s_prompts = 0
    s_msgs = 0
    s_tokens = 0
    text_buf = ""
    text_prompts = 0
    days_set = set()
    prev_tot = {"input": 0, "cached": 0, "output": 0, "cw": 0}
    last_prompt_sig = None
    fallback_user_prompts = []
    clean_prompt_sigs = set()

    def touch(ts_ms: int | None, kind: str | None):
        nonlocal start_ms, end_ms, last_ms, active_ms
        if not C.in_year(ts_ms):
            return False
        assert ts_ms is not None
        dt = local_dt(ts_ms)
        dk = day_key(dt)
        if not start_ms or ts_ms < start_ms:
            start_ms = ts_ms
        if ts_ms > end_ms:
            end_ms = ts_ms
        if last_ms and ts_ms > last_ms:
            add = min(ts_ms - last_ms, GAP_CAP_MS)
            active_ms += add
            if not is_sub:
                C.day(dk)["minutes"] += add / 60000.0
                C.mark_minutes(ts_ms - add, ts_ms)
        if ts_ms > last_ms:
            last_ms = ts_ms
        if not is_sub and kind:
            days_set.add(dk)
        return True

    for line in iter_codex_lines(fp):
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        p = o.get("payload")
        if not isinstance(p, dict):
            p = {}
        raw_ts = o.get("timestamp")
        ts_ms = parse_ts(raw_ts)

        if t == "session_meta":
            if not cwd and p.get("cwd"):
                cwd = p.get("cwd")
            if p.get("forked_from_id"):
                fork_meta_ts_str = raw_ts
            meta_src = p.get("source")
            if meta_src == "subagent" or (isinstance(meta_src, dict) and "subagent" in meta_src):
                is_sub = True
                C.agg["subagentFiles"] += 1
                C.agg["subagentsSpawned"] += 1
                src["subagents"] += 1
            if not fork_meta_ts_str:
                touch(ts_ms, None)
            continue

        if t == "turn_context":
            if p.get("cwd"):
                cwd = p["cwd"]
            if p.get("model"):
                model = p["model"]
            if fork_meta_ts_str and raw_ts == fork_meta_ts_str:
                continue
            touch(ts_ms, None)
            continue

        if fork_meta_ts_str and raw_ts == fork_meta_ts_str:
            if t == "event_msg":
                pt = p.get("type")
                if pt == "thread_settings_applied":
                    ts_m = (p.get("thread_settings") or {}).get("model")
                    if ts_m:
                        model = ts_m
                elif pt == "token_count":
                    tot = (p.get("info") or {}).get("total_token_usage")
                    if isinstance(tot, dict):
                        prev_tot = {
                            "input": int(tot.get("input_tokens") or 0),
                            "cached": int(tot.get("cached_input_tokens") or 0),
                            "output": int(tot.get("output_tokens") or 0),
                            "cw": int(tot.get("cache_write_input_tokens") or 0),
                        }
            continue

        if t == "event_msg":
            pt = p.get("type")
            if pt == "thread_settings_applied":
                ts_m = (p.get("thread_settings") or {}).get("model")
                if ts_m:
                    model = ts_m
            elif pt == "turn_aborted":
                if C.in_year(ts_ms):
                    C.agg["interrupts"] += 1
            elif pt == "token_count":
                in_year = touch(ts_ms, "msg")
                info = p.get("info") or {}
                tot = info.get("total_token_usage")
                last = info.get("last_token_usage")
                di = dc = do = dcw = 0
                if isinstance(tot, dict) and (tot.get("input_tokens") or tot.get("output_tokens") or tot.get("cached_input_tokens")):
                    ti = int(tot.get("input_tokens") or 0)
                    tc = int(tot.get("cached_input_tokens") or 0)
                    to = int(tot.get("output_tokens") or 0)
                    tcw = int(tot.get("cache_write_input_tokens") or 0)
                    if ti == prev_tot["input"] and tc == prev_tot["cached"] and to == prev_tot["output"] and tcw == prev_tot["cw"]:
                        continue
                    if ti >= prev_tot["input"] and to >= prev_tot["output"]:
                        di = ti - prev_tot["input"]
                        dc = tc - prev_tot["cached"]
                        do = to - prev_tot["output"]
                        dcw = tcw - prev_tot["cw"]
                    elif isinstance(last, dict):
                        di = int(last.get("input_tokens") or 0)
                        dc = int(last.get("cached_input_tokens") or 0)
                        do = int(last.get("output_tokens") or 0)
                        dcw = int(last.get("cache_write_input_tokens") or 0)
                    prev_tot = {"input": ti, "cached": tc, "output": to, "cw": tcw}
                elif isinstance(last, dict):
                    di = int(last.get("input_tokens") or 0)
                    dc = int(last.get("cached_input_tokens") or 0)
                    do = int(last.get("output_tokens") or 0)
                    dcw = int(last.get("cache_write_input_tokens") or 0)
                if not in_year:
                    continue
                uncached = max(0, di - max(0, dc))
                if uncached or do or dc or dcw:
                    dk = day_key(local_dt(ts_ms))
                    tok = C.add_model_tokens(model, uncached, do, max(0, dc), max(0, dcw), msgs=1, dk=dk, src_obj=src)
                    s_tokens += tok
                    if not is_sub:
                        C.agg["assistantTurns"] += 1
                        s_msgs += 1
                        C.day(dk)["msgs"] += 1
                        src["replies"] += 1
            elif pt in ("user_message", "item_completed") and not is_sub:
                utext = None
                if pt == "user_message":
                    utext = p.get("message")
                else:
                    item = p.get("item") or {}
                    if item.get("type") == "UserMessage":
                        parts = [c.get("text", "") for c in (item.get("content") or []) if isinstance(c, dict) and c.get("type") == "text"]
                        utext = "\n".join(parts)
                if utext and utext.strip() and touch(ts_ms, "prompt"):
                    sig = (ts_ms // 5000, utext.strip()[:80])
                    clean_prompt_sigs.add(sig)
                    if sig != last_prompt_sig:
                        last_prompt_sig = sig
                        proj = project_name(cwd)
                        C.score_prompt(utext, ts_ms, proj, src)
                        s_prompts += 1
                        if text_prompts < 3:
                            text_buf += " " + utext[:1500]
                            text_prompts += 1
            elif pt == "agent_message":
                if touch(ts_ms, "msg"):
                    C.score_reply(p.get("message") or "")
        elif t == "response_item":
            pt = p.get("type")
            if pt == "message":
                role = p.get("role")
                if role == "assistant":
                    if touch(ts_ms, "msg"):
                        for b in (p.get("content") or []):
                            if isinstance(b, dict) and isinstance(b.get("text"), str):
                                C.score_reply(b["text"])
                elif role == "user" and not is_sub:
                    parts = [b.get("text", "") for b in (p.get("content") or []) if isinstance(b, dict) and isinstance(b.get("text"), str)]
                    raw_u = "\n".join(parts).strip()
                    if raw_u and not raw_u.startswith("<") and not raw_u.startswith("# AGENTS.md") and not raw_u.startswith("# Files mentioned by the user:") and not raw_u.startswith("**Update Todos**"):
                        fallback_user_prompts.append((ts_ms, raw_u))
            elif pt in ("function_call", "custom_tool_call"):
                if not touch(ts_ms, "msg"):
                    continue
                raw_name = p.get("name") or "unknown"
                tname = map_codex_tool(raw_name)
                if tname.startswith("mcp__"):
                    srv = tname.split("__")[1] if "__" in tname else "mcp"
                    C.inc("mcp", srv)
                    C.inc("tools", "MCP")
                else:
                    C.inc("tools", tname)
                if tname == "Agent":
                    C.agg["subagentsSpawned"] += 1
                    C.inc("agentTypes", "codex-subagent")
                arg_str = p.get("arguments") or p.get("input") or ""
                if isinstance(arg_str, str) and arg_str:
                    if tname == "Bash":
                        try:
                            aj = json.loads(arg_str)
                            C.record_cmd(aj.get("cmd") or aj.get("command"))
                        except Exception:
                            C.record_cmd(arg_str)
                    elif tname == "Edit":
                        for m in RE_PATCH_FILE.finditer(arg_str):
                            C.record_lang_file(m.group(1).strip(), weight=3, is_write=True)
                        C.agg["linesWritten"] += sum(1 for ln in arg_str.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
                    elif tname in ("Read", "Write"):
                        try:
                            aj = json.loads(arg_str)
                            fp_arg = aj.get("file_path") or aj.get("path")
                            C.record_lang_file(fp_arg, weight=(1 if tname == "Read" else 3), is_write=(tname != "Read"))
                        except Exception:
                            pass
            elif pt == "web_search_call":
                if touch(ts_ms, "msg"):
                    C.agg["webSearches"] += 1
                    C.inc("tools", "WebSearch")

    if fallback_user_prompts and not is_sub:
        proj = project_name(cwd)
        seen_fb = set()
        for ts_ms, raw_u in fallback_user_prompts:
            if not C.in_year(ts_ms):
                continue
            sig = (ts_ms // 5000, raw_u[:80])
            if sig in clean_prompt_sigs or sig in seen_fb:
                continue
            seen_fb.add(sig)
            if touch(ts_ms, "prompt"):
                C.score_prompt(raw_u, ts_ms, proj, src)
                s_prompts += 1
                if text_prompts < 3:
                    text_buf += " " + raw_u[:1500]
                    text_prompts += 1

    if not is_sub and start_ms:
        C.finalize_session(project_name(cwd), cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, s_tokens, "codex", text_buf, days_set, src)
    return C


def scan_codex(C: Collector):
    codex_dir = os.path.expanduser("~/.codex")
    files = sorted(
        glob.glob(os.path.join(codex_dir, "sessions", "**", "*.jsonl*"), recursive=True)
        + glob.glob(os.path.join(codex_dir, "archived_sessions", "*.jsonl*"))
    )
    if not files:
        return
    seen_sids = set()
    unique_files = []
    for fp in files:
        bn = os.path.basename(fp).split(".")[0]
        sid_guess = bn.split("rollout-")[-1]
        if sid_guess in seen_sids:
            continue
        seen_sids.add(sid_guess)
        unique_files.append(fp)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for res in pool.map(lambda f: parse_one_codex_file(f, C.year), unique_files):
            if res is not None:
                merge_collector(C, res)


def map_opencode_tool(name: str) -> str:
    n = (name or "unknown").strip()
    low = n.lower()
    mapping = {
        "read": "Read", "edit": "Edit", "write": "Write", "multiedit": "Edit",
        "bash": "Bash", "shell": "Bash", "grep": "Grep", "glob": "Glob",
        "list": "LS", "ls": "LS", "skill": "Skill", "task": "Agent",
        "webfetch": "WebFetch", "websearch": "WebSearch", "todowrite": "TodoWrite",
    }
    if low in mapping:
        return mapping[low]
    if low.startswith("mcp__") or "__" in low:
        return "MCP"
    return n


def scan_opencode(C: Collector, db_path=None, src_key="opencode", src_name="OpenCode"):
    db_path = db_path or os.path.expanduser("~/.local/share/opencode/opencode.db")
    if not os.path.exists(db_path):
        return
    src = C.src(src_key, src_name)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    C.agg["files"] += 1
    try:
        C.agg["bytes"] += os.path.getsize(db_path)
    except OSError:
        pass

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    session_table = "session_v2" if "session_v2" in tables else "session"
    sessions = conn.execute(
        "SELECT id, parent_id, directory, model, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write, time_created, time_updated FROM " + session_table
    ).fetchall()

    msgs_by_sid = {}
    if "session_message" in tables:
        for sid, mtype, tcreated, data_str in conn.execute(
            "SELECT session_id, type, time_created, data FROM session_message ORDER BY time_created ASC"
        ):
            msgs_by_sid.setdefault(sid, []).append((mtype, tcreated, data_str))

    # Older OpenCode versions store messages separately. Only add IDs absent
    # from the newer table: the two tables normally contain the same records.
    if "message" in tables:
        where = " WHERE NOT EXISTS (SELECT 1 FROM session_message s WHERE s.id=m.id)" if "session_message" in tables else ""
        legacy = conn.execute("SELECT m.id, m.session_id, m.time_created, m.data FROM message m" + where).fetchall()
        legacy_ids = {r[0] for r in legacy}
        parts_by_id = {}
        if legacy_ids and "part" in tables:
            for mid, part_str in conn.execute("SELECT message_id, data FROM part"):
                if mid in legacy_ids:
                    try:
                        parts_by_id.setdefault(mid, []).append(json.loads(part_str))
                    except (ValueError, TypeError):
                        pass
        for mid, sid, tcreated, data_str in legacy:
            try:
                data = json.loads(data_str)
                role = data.get("role")
            except (ValueError, TypeError, AttributeError):
                continue
            if role in ("user", "assistant"):
                if not data.get("content") and parts_by_id.get(mid):
                    data["content"] = parts_by_id[mid]
                msgs_by_sid.setdefault(sid, []).append((role, tcreated, json.dumps(data)))
    for rows in msgs_by_sid.values():
        rows.sort(key=lambda row: row[1] or 0)

    for sid, parent_id, directory, s_model, s_in, s_out, s_reas, s_cr, s_cw, t_created, t_updated in sessions:
        is_sub = parent_id is not None
        if is_sub:
            C.agg["subagentFiles"] += 1
            C.agg["subagentsSpawned"] += 1
            src["subagents"] += 1

        cwd = directory
        proj = project_name(cwd)
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = s_msgs = s_tokens = msg_tokens_seen = 0
        text_buf = ""
        text_prompts = 0
        days_set = set()

        def touch(ts_ms: int | None, kind: str | None):
            nonlocal start_ms, end_ms, last_ms, active_ms
            if not C.in_year(ts_ms):
                return False
            assert ts_ms is not None
            dt = local_dt(ts_ms)
            dk = day_key(dt)
            if not start_ms or ts_ms < start_ms:
                start_ms = ts_ms
            if ts_ms > end_ms:
                end_ms = ts_ms
            if last_ms and ts_ms > last_ms:
                add = min(ts_ms - last_ms, GAP_CAP_MS)
                active_ms += add
                if not is_sub:
                    C.day(dk)["minutes"] += add / 60000.0
                    C.mark_minutes(ts_ms - add, ts_ms)
            if ts_ms > last_ms:
                last_ms = ts_ms
            if not is_sub and kind:
                days_set.add(dk)
            return True

        for mtype, tcreated, data_str in msgs_by_sid.get(sid, []):
            ts_ms = parse_ts(tcreated)
            try:
                d = json.loads(data_str) if data_str else {}
            except Exception:
                d = {}

            if mtype == "user" and not is_sub:
                txt = d.get("text") or ""
                if not txt and isinstance(d.get("content"), list):
                    txt = "\n".join(b.get("text", "") for b in d["content"] if isinstance(b, dict) and b.get("type") == "text")
                if txt.strip() and touch(ts_ms, "prompt"):
                    C.score_prompt(txt, ts_ms, proj, src)
                    s_prompts += 1
                    if text_prompts < 3:
                        text_buf += " " + txt[:1500]
                        text_prompts += 1
            elif mtype == "assistant":
                if not touch(ts_ms, "msg"):
                    continue
                dk = day_key(local_dt(ts_ms))
                m_obj = d.get("model") or {}
                m_id = m_obj.get("id") or d.get("modelID") or "opencode"
                tok_obj = d.get("tokens") or {}
                inp = int(tok_obj.get("input") or 0)
                out = int(tok_obj.get("output") or 0) + int(tok_obj.get("reasoning") or 0)
                cache = tok_obj.get("cache") or {}
                cr = int(cache.get("read") or 0)
                cw = int(cache.get("write") or 0)
                tok = C.add_model_tokens(m_id, inp, out, cr, cw, msgs=1, dk=dk, src_obj=src)
                s_tokens += tok
                msg_tokens_seen += tok
                if not is_sub:
                    C.agg["assistantTurns"] += 1
                    s_msgs += 1
                    C.day(dk)["msgs"] += 1
                    src["replies"] += 1

                for b in (d.get("content") or []):
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "text" and isinstance(b.get("text"), str):
                        C.score_reply(b["text"])
                    elif bt == "tool":
                        raw_t = b.get("name") or b.get("tool") or "unknown"
                        tname = map_opencode_tool(raw_t)
                        C.inc("tools", tname)
                        if tname == "WebSearch": C.agg["webSearches"] += 1
                        if tname == "WebFetch": C.agg["webFetches"] += 1
                        if tname == "TodoWrite": C.agg["todoUpdates"] += 1
                        if tname == "Agent":
                            C.agg["subagentsSpawned"] += 1
                            C.inc("agentTypes", "opencode-subagent")
                        inp_obj = (b.get("state") or {}).get("input") or {}
                        if isinstance(inp_obj, dict):
                            if tname == "Skill" and inp_obj.get("name"):
                                C.inc("skills", str(inp_obj["name"]).lstrip("/"))
                            if tname == "Bash":
                                C.record_cmd(inp_obj.get("command") or inp_obj.get("cmd"))
                            fp_arg = inp_obj.get("filePath") or inp_obj.get("file_path") or inp_obj.get("path")
                            if isinstance(fp_arg, str) and tname in ("Read", "Edit", "Write"):
                                C.record_lang_file(fp_arg, weight=(1 if tname == "Read" else 3), is_write=(tname != "Read"))
                            if tname == "Write" and isinstance(inp_obj.get("content"), str):
                                C.agg["linesWritten"] += inp_obj["content"].count("\n") + 1
                            if tname == "Edit" and isinstance(inp_obj.get("newString") or inp_obj.get("new_string"), str):
                                C.agg["linesWritten"] += (inp_obj.get("newString") or inp_obj.get("new_string")).count("\n") + 1

        sess_tot = int(s_in or 0) + int(s_out or 0) + int(s_reas or 0) + int(s_cr or 0) + int(s_cw or 0)
        ts_fb = parse_ts(t_created)
        # Session totals cannot be split across years when message usage is absent.
        if msg_tokens_seen == 0 and sess_tot > 0 and C.in_year(ts_fb) and C.in_year(parse_ts(t_updated)):
            m_fb = "opencode"
            if s_model:
                try:
                    mj = json.loads(s_model) if isinstance(s_model, str) else s_model
                    if isinstance(mj, dict):
                        m_fb = mj.get("id") or mj.get("modelID") or m_fb
                except Exception:
                    m_fb = str(s_model)
            dk = day_key(local_dt(ts_fb))
            tok = C.add_model_tokens(m_fb, s_in or 0, (s_out or 0) + (s_reas or 0), s_cr or 0, s_cw or 0, msgs=1, dk=dk, src_obj=src)
            s_tokens += tok

        if not is_sub and start_ms:
            C.finalize_session(proj, cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, s_tokens, "opencode", text_buf, days_set, src)
    conn.close()


def map_hermes_tool(name: str) -> str:
    n = (name or "unknown").strip()
    low = n.lower()
    mapping = {
        "terminal": "Bash", "execute_code": "Bash",
        "read_file": "Read", "write_file": "Write", "patch": "Edit",
        "search_files": "Grep", "web_search": "WebSearch", "web_extract": "WebFetch",
        "skill_view": "Skill", "delegate_task": "Agent", "todo_list": "TodoWrite",
    }
    if low in mapping:
        return mapping[low]
    if low.startswith("mcp_") or low.startswith("mcp__"):
        return "MCP"
    return n


def scan_hermes_db(C: Collector, db_path: str, src_key: str, src_name: str):
    if not db_path or not os.path.exists(db_path):
        return
    src = C.src(src_key, src_name)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    C.agg["files"] += 1
    try:
        C.agg["bytes"] += os.path.getsize(db_path)
    except OSError:
        pass

    sessions = conn.execute(
        "SELECT id, source, parent_session_id, model, started_at, ended_at, message_count, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cwd FROM sessions"
    ).fetchall()
    sess_map = {r[0]: r for r in sessions}

    smu_rows = conn.execute(
        "SELECT session_id, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens, api_call_count, first_seen FROM session_model_usage"
    ).fetchall()
    smu_sids = set()
    for sid, model, inp, out, cr, cw, reas, calls, first_seen in smu_rows:
        smu_sids.add(sid)
        srow = sess_map.get(sid)
        ts_ms = parse_ts(first_seen) or (parse_ts(srow[4]) if srow else None)
        if not C.in_year(ts_ms):
            continue
        dk = day_key(local_dt(ts_ms))
        # Hermes canonical usage includes reasoning in output_tokens already.
        C.add_model_tokens(model or (srow[3] if srow else "hermes"), inp or 0, out or 0, cr or 0, cw or 0, msgs=max(1, int(calls or 1)), dk=dk, src_obj=src)

    for sid, s_source, parent_sid, s_model, started_at, ended_at, msg_cnt, s_in, s_out, s_cr, s_cw, cwd in sessions:
        if sid not in smu_sids and ((s_in or 0) + (s_out or 0) + (s_cr or 0) + (s_cw or 0)) > 0:
            ts_ms = parse_ts(started_at)
            if C.in_year(ts_ms):
                dk = day_key(local_dt(ts_ms))
                C.add_model_tokens(s_model or "hermes", s_in or 0, s_out or 0, s_cr or 0, s_cw or 0, msgs=1, dk=dk, src_obj=src)

    msgs_by_sid = {}
    for sid, role, content, tool_calls, tool_name, ts in conn.execute(
        "SELECT session_id, role, content, tool_calls, tool_name, timestamp FROM messages ORDER BY timestamp ASC"
    ):
        msgs_by_sid.setdefault(sid, []).append((role, content, tool_calls, tool_name, ts))

    for sid, s_source, parent_sid, s_model, started_at, ended_at, msg_cnt, s_in, s_out, s_cr, s_cw, cwd in sessions:
        rows = msgs_by_sid.get(sid)
        if not rows:
            continue
        # Only source == 'subagent' is a subagent; gateway/tui sessions set parent_session_id on rotation/continuation.
        is_sub = (s_source == "subagent")
        is_cron = (s_source == "cron")
        if is_sub:
            C.agg["subagentFiles"] += 1
            C.agg["subagentsSpawned"] += 1
            src["subagents"] += 1

        proj = project_name(cwd) or (f"hermes-{s_source}" if s_source else "hermes")
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = s_msgs = 0
        text_buf = ""
        text_prompts = 0
        days_set = set()

        def touch(ts_ms: int | None, kind: str | None):
            nonlocal start_ms, end_ms, last_ms, active_ms
            if not C.in_year(ts_ms):
                return False
            assert ts_ms is not None
            dt = local_dt(ts_ms)
            dk = day_key(dt)
            if not start_ms or ts_ms < start_ms:
                start_ms = ts_ms
            if ts_ms > end_ms:
                end_ms = ts_ms
            if last_ms and ts_ms > last_ms:
                add = min(ts_ms - last_ms, GAP_CAP_MS)
                active_ms += add
                if not is_sub and not is_cron:
                    C.day(dk)["minutes"] += add / 60000.0
                    C.mark_minutes(ts_ms - add, ts_ms)
            if ts_ms > last_ms:
                last_ms = ts_ms
            if not is_sub and not is_cron and kind:
                days_set.add(dk)
            return True

        for role, content, tool_calls, tool_name, ts in rows:
            ts_ms = parse_ts(ts)
            if role == "user" and not is_sub and not is_cron:
                if content and content.strip() and touch(ts_ms, "prompt"):
                    C.score_prompt(content, ts_ms, proj, src)
                    s_prompts += 1
                    if text_prompts < 3:
                        text_buf += " " + content[:1500]
                        text_prompts += 1
            elif role == "assistant":
                if not touch(ts_ms, "msg"):
                    continue
                dk = day_key(local_dt(ts_ms))
                if content:
                    C.score_reply(content)
                if not is_sub:
                    C.agg["assistantTurns"] += 1
                    s_msgs += 1
                    C.day(dk)["msgs"] += 1
                    src["replies"] += 1
                if tool_calls:
                    try:
                        tcs = json.loads(tool_calls)
                        for tc in tcs if isinstance(tcs, list) else []:
                            fn = tc.get("function") or {}
                            raw_n = fn.get("name") or tc.get("name") or ""
                            tname = map_hermes_tool(raw_n)
                            args_raw = fn.get("arguments") or "{}"
                            try:
                                aj = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
                            except Exception:
                                aj = {}
                            if isinstance(aj, dict):
                                if raw_n == "skill_view" and aj.get("name"):
                                    C.inc("skills", str(aj["name"]).lstrip("/"))
                                if tname == "Bash":
                                    C.record_cmd(aj.get("command") or aj.get("code"))
                                fp_arg = aj.get("path") or aj.get("file_path")
                                if isinstance(fp_arg, str) and tname in ("Read", "Edit", "Write"):
                                    C.record_lang_file(fp_arg, weight=(1 if tname == "Read" else 3), is_write=(tname != "Read"))
                                if tname == "Write" and isinstance(aj.get("content"), str):
                                    C.agg["linesWritten"] += aj["content"].count("\n") + 1
                                if tname == "Edit" and isinstance(aj.get("patch"), str):
                                    C.agg["linesWritten"] += sum(1 for ln in aj["patch"].splitlines() if ln.startswith("+") and not ln.startswith("+++"))
                    except Exception:
                        pass
            elif role == "tool":
                if not touch(ts_ms, "msg"):
                    continue
                tname = map_hermes_tool(tool_name or "unknown")
                C.inc("tools", tname)
                if tname == "WebSearch": C.agg["webSearches"] += 1
                if tname == "WebFetch": C.agg["webFetches"] += 1
                if tname == "TodoWrite": C.agg["todoUpdates"] += 1
                if tname == "Agent":
                    C.agg["subagentsSpawned"] += 1
                    C.inc("agentTypes", "hermes-subagent")

        if not is_sub and not is_cron and start_ms:
            s_tok = int(s_in or 0) + int(s_out or 0) + int(s_cr or 0) + int(s_cw or 0)
            C.finalize_session(proj, cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, s_tok, f"hermes-{s_source}", text_buf, days_set, src)
    conn.close()


def scan_t3(C: Collector):
    db_path = os.path.expanduser("~/.t3/userdata/statev2.sqlite")
    if not os.path.exists(db_path):
        return set()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    target_providers = ("antigravity",)
    proj_roots = {r[0]: r[1] for r in conn.execute("SELECT project_id, workspace_root FROM projection_projects")}
    threads = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT thread_id, project_id, title FROM orchestration_v2_projection_threads")}

    runs = {}
    for rid, tid, prov, r_at, pjson in conn.execute(
        "SELECT run_id, thread_id, provider, requested_at, payload_json FROM orchestration_v2_projection_runs WHERE provider = ?",
        target_providers,
    ):
        model = None
        try:
            pj = json.loads(pjson or "{}")
            model = (pj.get("modelSelection") or {}).get("model")
        except Exception:
            pass
        runs[rid] = (tid, prov, r_at, model)

    if not runs:
        conn.close()
        return set()

    msgs_by_tid_prov = {}
    for mid, tid, rid, role, cat, pjson in conn.execute(
        "SELECT message_id, thread_id, run_id, role, created_at, payload_json FROM orchestration_v2_projection_messages ORDER BY created_at ASC"
    ):
        if rid not in runs:
            continue
        _, prov, _, model = runs[rid]
        msgs_by_tid_prov.setdefault((tid, prov), []).append((role, cat, pjson, model))

    items_by_tid_prov = {}
    for tid, rid, itype, pjson in conn.execute(
        "SELECT thread_id, run_id, type, payload_json FROM orchestration_v2_projection_turn_items"
    ):
        if rid not in runs:
            continue
        _, prov, _, _ = runs[rid]
        items_by_tid_prov.setdefault((tid, prov), []).append((itype, pjson))

    for (tid, prov), msgs in msgs_by_tid_prov.items():
        src = C.src("antigravity", "Antigravity") if prov == "antigravity" else C.src("t3-claude-free", "T3 Claude Free")
        pid, _ = threads.get(tid, (None, None))
        cwd = proj_roots.get(pid) if pid else None
        proj = project_name(cwd) or prov
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = s_msgs = 0
        text_buf = ""
        text_prompts = 0
        days_set = set()

        def touch(ts_ms: int | None, kind: str | None):
            nonlocal start_ms, end_ms, last_ms, active_ms
            if not C.in_year(ts_ms):
                return False
            assert ts_ms is not None
            dt = local_dt(ts_ms)
            dk = day_key(dt)
            if not start_ms or ts_ms < start_ms:
                start_ms = ts_ms
            if ts_ms > end_ms:
                end_ms = ts_ms
            if last_ms and ts_ms > last_ms:
                add = min(ts_ms - last_ms, GAP_CAP_MS)
                active_ms += add
                C.day(dk)["minutes"] += add / 60000.0
                C.mark_minutes(ts_ms - add, ts_ms)
            if ts_ms > last_ms:
                last_ms = ts_ms
            if kind:
                days_set.add(dk)
            return True

        for role, cat, pjson, model in msgs:
            ts_ms = parse_ts(cat)
            try:
                pj = json.loads(pjson or "{}")
            except Exception:
                pj = {}
            txt = pj.get("text") or ""
            if role == "user":
                if txt.strip() and touch(ts_ms, "prompt"):
                    C.score_prompt(txt, ts_ms, proj, src)
                    s_prompts += 1
                    if text_prompts < 3:
                        text_buf += " " + txt[:1500]
                        text_prompts += 1
            elif role == "assistant":
                if touch(ts_ms, "msg"):
                    dk = day_key(local_dt(ts_ms))
                    C.score_reply(txt)
                    C.agg["assistantTurns"] += 1
                    s_msgs += 1
                    C.day(dk)["msgs"] += 1
                    src["replies"] += 1
                    if model:
                        mm = C.agg["models"].setdefault(model, {"msgs": 0, "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0})
                        mm["msgs"] += 1

        for itype, pjson in items_by_tid_prov.get((tid, prov), []):
            if itype == "command_execution":
                C.inc("tools", "Bash")
            elif itype == "file_change":
                C.inc("tools", "Edit")
            elif itype in ("dynamic_tool", "mcp_tool_call"):
                C.inc("tools", "MCP" if itype == "mcp_tool_call" else "Tool")

        if start_ms:
            C.finalize_session(proj, cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, 0, prov, text_buf, days_set, src)
    conn.close()
    return set()


def decode_pb(data: bytes, depth: int = 0):
    i = 0
    out = []
    n = len(data)
    while i < n:
        tag = 0
        shift = 0
        while i < n:
            b = data[i]; i += 1
            tag |= (b & 0x7f) << shift
            if not (b & 0x80):
                break
            shift += 7
        fn = tag >> 3
        wt = tag & 7
        if wt == 0:
            v = 0
            s = 0
            while i < n:
                b = data[i]; i += 1
                v |= (b & 0x7f) << s
                if not (b & 0x80):
                    break
                s += 7
            out.append((fn, "v", v))
        elif wt == 2:
            ln = 0
            s = 0
            while i < n:
                b = data[i]; i += 1
                ln |= (b & 0x7f) << s
                if not (b & 0x80):
                    break
                s += 7
            if ln < 0 or i + ln > n:
                return None
            sub = data[i:i + ln]
            i += ln
            nested = decode_pb(sub, depth + 1) if depth < 4 and ln > 2 else None
            txt = None
            try:
                t = sub.decode("utf-8")
                if t and all(c.isprintable() or c in "\n\r\t" for c in t):
                    txt = t
            except Exception:
                pass
            if txt is not None:
                out.append((fn, "s", txt))
            elif nested:
                out.append((fn, "m", nested))
            else:
                out.append((fn, "b", ln))
        elif wt == 1:
            if i + 8 > n:
                return None
            out.append((fn, "i64", int.from_bytes(data[i:i + 8], "little")))
            i += 8
        elif wt == 5:
            if i + 4 > n:
                return None
            out.append((fn, "i32", int.from_bytes(data[i:i + 4], "little")))
            i += 4
        else:
            return None
    return out


def map_antigravity_tool(name: str) -> str:
    n = (name or "unknown").strip()
    low = n.lower()
    mapping = {
        "run_command": "Bash", "command_status": "Bash", "send_command_input": "Bash",
        "read_file": "Read", "view_file": "Read", "view_file_outline": "Read", "view_code_item": "Read",
        "write_to_file": "Write", "replace_file_content": "Edit", "multi_replace_file_content": "Edit",
        "grep_search": "Grep", "find_by_name": "Glob", "list_dir": "LS",
        "search_web": "WebSearch", "read_url_content": "WebFetch",
        "invoke_subagent": "Agent", "delegate_task": "Agent",
    }
    if low in mapping:
        return mapping[low]
    if low.startswith("mcp_") or low.startswith("mcp__"):
        return "MCP"
    return n


def scan_antigravity_dbs(C: Collector):
    by_id = {}
    for p in glob.glob(os.path.expanduser("~/.gemini/antigravity*/conversations/*.db")):
        if "backup" in p:
            continue
        cid = os.path.basename(p).replace(".db", "")
        try:
            sz = os.path.getsize(p)
        except OSError:
            continue
        if cid not in by_id or sz > by_id[cid][0]:
            by_id[cid] = (sz, p)
    if not by_id:
        return set()

    # Load workspace_uris from conversation_summaries.db for project attribution
    ws_map = {}
    sum_db = os.path.expanduser("~/.gemini/antigravity/conversation_summaries.db")
    if os.path.exists(sum_db):
        try:
            sc = sqlite3.connect(f"file:{sum_db}?mode=ro", uri=True)
            for cid, uris_json in sc.execute("SELECT conversation_id, workspace_uris FROM conversation_summaries"):
                if uris_json:
                    try:
                        uris = json.loads(uris_json)
                        if uris and isinstance(uris, list):
                            ws_map[cid] = str(uris[0]).replace("file://", "")
                    except Exception:
                        pass
            sc.close()
        except Exception:
            pass

    src = C.src("antigravity", "Antigravity")
    seen_cids = set()

    for cid, (sz, db_path) in by_id.items():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except Exception:
            continue
        C.agg["files"] += 1
        C.agg["bytes"] += sz

        cwd = ws_map.get(cid)
        proj = project_name(cwd) or "antigravity"
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = s_msgs = s_tokens = 0
        text_buf = ""
        text_prompts = 0
        days_set = set()
        step_ts_by_idx = {}

        def touch(ts_ms: int | None, kind: str | None):
            nonlocal start_ms, end_ms, last_ms, active_ms
            if not C.in_year(ts_ms):
                return False
            assert ts_ms is not None
            dt = local_dt(ts_ms)
            dk = day_key(dt)
            if not start_ms or ts_ms < start_ms:
                start_ms = ts_ms
            if ts_ms > end_ms:
                end_ms = ts_ms
            if last_ms and ts_ms > last_ms:
                add = min(ts_ms - last_ms, GAP_CAP_MS)
                active_ms += add
                C.day(dk)["minutes"] += add / 60000.0
                C.mark_minutes(ts_ms - add, ts_ms)
            if ts_ms > last_ms:
                last_ms = ts_ms
            if kind:
                days_set.add(dk)
            return True

        try:
            steps = conn.execute("SELECT idx, step_type, metadata, step_payload FROM steps ORDER BY idx ASC").fetchall()
        except Exception:
            steps = []

        for idx, st_type, md_blob, sp_blob in steps:
            ts_ms = None
            if md_blob:
                dec_md = decode_pb(md_blob)
                if dec_md:
                    for k, t, v in dec_md:
                        if k == 1 and t == "m":
                            for kk, tt, vv in v:
                                if kk == 1 and tt == "v" and 1700000000 < vv < 2000000000:
                                    ts_ms = vv * 1000
                                    break
            if ts_ms:
                step_ts_by_idx[idx] = ts_ms

            if st_type == 14 and sp_blob and ts_ms:
                dec_sp = decode_pb(sp_blob)
                txt = None
                if dec_sp:
                    for k, t, v in dec_sp:
                        if k == 19 and t == "m":
                            f19 = {kk: vv for kk, tt, vv in v if tt == "s"}
                            txt = f19.get(2) or f19.get(3)
                            break
                if txt and txt.strip() and touch(ts_ms, "prompt"):
                    C.score_prompt(txt.strip(), ts_ms, proj, src)
                    s_prompts += 1
                    if text_prompts < 3:
                        text_buf += " " + txt.strip()[:1500]
                        text_prompts += 1

            elif st_type == 15 and sp_blob and ts_ms:
                if touch(ts_ms, "msg"):
                    dk = day_key(local_dt(ts_ms))
                    C.agg["assistantTurns"] += 1
                    s_msgs += 1
                    C.day(dk)["msgs"] += 1
                    src["replies"] += 1
                    dec_sp = decode_pb(sp_blob)
                    if dec_sp:
                        for k, t, v in dec_sp:
                            if k == 20 and t == "m":
                                for kk, tt, vv in v:
                                    if kk == 3 and tt == "s":
                                        C.score_reply(vv)

            elif st_type == 132 and sp_blob and ts_ms:
                if touch(ts_ms, "msg"):
                    dec_sp = decode_pb(sp_blob)
                    raw_t = args_json = None
                    if dec_sp:
                        for k, t, v in dec_sp:
                            if k == 5 and t == "m":
                                for kk, tt, vv in v:
                                    if kk == 4 and tt == "m":
                                        f4 = {kkk: vvv for kkk, ttt, vvv in vv if ttt == "s"}
                                        raw_t = f4.get(2)
                                        args_json = f4.get(3)
                    tname = map_antigravity_tool(raw_t or "Tool")
                    C.inc("tools", tname)
                    if tname == "WebSearch": C.agg["webSearches"] += 1
                    if tname == "WebFetch": C.agg["webFetches"] += 1
                    if tname == "Agent":
                        C.agg["subagentsSpawned"] += 1
                        C.inc("agentTypes", "antigravity-subagent")
                    if args_json:
                        try:
                            aj = json.loads(args_json)
                            if isinstance(aj, dict):
                                if not cwd and aj.get("Cwd"):
                                    cwd = aj["Cwd"]
                                    proj = project_name(cwd) or proj
                                if tname == "Bash":
                                    C.record_cmd(aj.get("CommandLine") or aj.get("command"))
                                fp_arg = aj.get("TargetFile") or aj.get("AbsolutePath") or aj.get("file_path") or aj.get("path")
                                if isinstance(fp_arg, str) and tname in ("Read", "Edit", "Write"):
                                    C.record_lang_file(fp_arg, weight=(1 if tname == "Read" else 3), is_write=(tname != "Read"))
                                if tname == "Write" and isinstance(aj.get("CodeContent"), str):
                                    C.agg["linesWritten"] += aj["CodeContent"].count("\n") + 1
                                if tname == "Edit" and isinstance(aj.get("ReplacementContent"), str):
                                    C.agg["linesWritten"] += aj["ReplacementContent"].count("\n") + 1
                        except Exception:
                            pass

        # Decode gen_metadata for exact Antigravity models & token usage
        try:
            gm_rows = conn.execute("SELECT data FROM gen_metadata").fetchall()
        except Exception:
            gm_rows = []

        for (blob,) in gm_rows:
            dec = decode_pb(blob)
            if not dec:
                continue
            for k, t, v in dec:
                if k == 1 and t == "m":
                    f1 = {kk: vv for kk, _, vv in v if kk in (4, 19)}
                    mod = f1.get(19) or "antigravity"
                    f4 = {kk: vv for kk, tt, vv in (f1.get(4) or []) if tt == "v"}
                    inp = f4.get(2, 0)
                    out = f4.get(3, 0)
                    cr = f4.get(5, 0)
                    step_idx = None
                    for kk, tt, vv in v:
                        if kk == 20 and tt == "m":
                            kv = {kkk: vvv for kkk, ttt, vvv in vv if ttt == "s"}
                            if kv.get(1) == "last_step_index" and kv.get(2, "").isdigit():
                                step_idx = int(kv[2])
                    ts_gm = step_ts_by_idx.get(step_idx) or start_ms
                    if C.in_year(ts_gm) and (inp or out or cr):
                        dk = day_key(local_dt(ts_gm))
                        s_tokens += C.add_model_tokens(mod, inp, out, cr, 0, msgs=1, dk=dk, src_obj=src)

        conn.close()
        if start_ms:
            seen_cids.add(cid)
            C.finalize_session(proj, cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, s_tokens, "antigravity", text_buf, days_set, src)

    return seen_cids


def scan_antigravity_cli(C: Collector, skip_cids: set):
    hist_path = os.path.expanduser("~/.gemini/antigravity-cli/history.jsonl")
    if not os.path.exists(hist_path):
        return set()
    src = C.src("antigravity", "Antigravity")
    C.agg["files"] += 1
    try:
        C.agg["bytes"] += os.path.getsize(hist_path)
    except OSError:
        pass

    by_conv = {}
    seen_convs = set()
    with open(hist_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            ts_ms = parse_ts(o.get("timestamp"))
            if not C.in_year(ts_ms):
                continue
            cid = o.get("conversationId") or day_key(local_dt(ts_ms))
            if cid in skip_cids:
                continue
            seen_convs.add(cid)
            by_conv.setdefault(cid, []).append((ts_ms, o))

    for cid, events in by_conv.items():
        events.sort(key=lambda x: x[0])
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = 0
        cwd = None
        text_buf = ""
        text_prompts = 0
        days_set = set()
        for ts_ms, o in events:
            if not cwd and o.get("workspace"):
                cwd = o["workspace"]
            disp = str(o.get("display") or "").strip()
            if not disp:
                continue
            dt = local_dt(ts_ms)
            dk = day_key(dt)
            if not start_ms or ts_ms < start_ms:
                start_ms = ts_ms
            if ts_ms > end_ms:
                end_ms = ts_ms
            if last_ms and ts_ms > last_ms:
                add = min(ts_ms - last_ms, GAP_CAP_MS)
                active_ms += add
                C.day(dk)["minutes"] += add / 60000.0
                C.mark_minutes(ts_ms - add, ts_ms)
            if ts_ms > last_ms:
                last_ms = ts_ms
            days_set.add(dk)
            if o.get("type") == "slash_command" or disp.startswith("/"):
                C.agg["slashPrompts"] += 1
                cmd = disp.split()[0].lstrip("/")
                if cmd not in ("clear", "exit", "quit", "help", "model", "config", "status"):
                    C.inc("slash", cmd)
            proj = project_name(cwd) or "antigravity"
            C.score_prompt(disp, ts_ms, proj, src)
            s_prompts += 1
            if text_prompts < 3:
                text_buf += " " + disp[:1500]
                text_prompts += 1
        if start_ms:
            C.finalize_session(project_name(cwd) or "antigravity", cwd, start_ms, end_ms, active_ms, s_prompts, 0, 0, "antigravity-cli", text_buf, days_set, src)
    return seen_convs


def scan_antigravity_summaries(C: Collector, skip_cids: set, db_path=None):
    db_path = db_path or os.path.expanduser("~/.gemini/antigravity/conversation_summaries.db")
    if not os.path.exists(db_path):
        return
    src = C.src("antigravity", "Antigravity")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    C.agg["files"] += 1
    try:
        C.agg["bytes"] += os.path.getsize(db_path)
    except OSError:
        pass

    for cid, preview, step_count, last_user_t, last_mod_t, uris_json in conn.execute(
        "SELECT conversation_id, preview, step_count, last_user_input_time, last_modified_time, workspace_uris FROM conversation_summaries"
    ):
        if cid in skip_cids:
            continue
        ts_u = parse_ts(last_user_t)
        ts_m = parse_ts(last_mod_t)
        # A summary proves only that a user input existed at its recorded time;
        # step_count does not reveal how many replies or minutes were spent.
        ts_ref = ts_u if C.in_year(ts_u) else None
        if not ts_ref:
            continue
        cwd = None
        if uris_json:
            try:
                uris = json.loads(uris_json)
                if uris and isinstance(uris, list):
                    cwd = str(uris[0]).replace("file://", "")
            except Exception:
                pass
        proj = project_name(cwd) or "antigravity"
        dt = local_dt(ts_ref)
        dk = day_key(dt)
        start_ms = ts_u if (C.in_year(ts_u) and (not ts_m or ts_u <= ts_m)) else ts_ref
        end_ms = ts_m if (C.in_year(ts_m) and ts_m >= start_ms) else start_ms
        active_ms = 0
        C.day(dk)["prompts"] += 1
        C.agg["prompts"] += 1
        src["prompts"] += 1
        C.agg["hours"][dt.hour] += 1
        C.agg["weekdays"][js_weekday(dt)] += 1
        C.finalize_session(proj, cwd, start_ms, end_ms, active_ms, 1, 0, 0, "antigravity-ide", str(preview or ""), {dk}, src)
    conn.close()


def scan_commandcode(C: Collector):
    files = glob.glob(os.path.expanduser("~/.commandcode/projects/**/*.jsonl"), recursive=True)
    files = [f for f in files if not f.endswith(".checkpoints.jsonl")]
    if not files:
        return
    src = C.src("commandcode", "Command Code")
    for fp in files:
        try:
            st = os.stat(fp)
        except OSError:
            continue
        C.agg["files"] += 1
        C.agg["bytes"] += st.st_size
        cwd = None
        start_ms = end_ms = last_ms = active_ms = 0
        s_prompts = s_msgs = 0
        text_buf = ""
        days_set = set()
        with open(fp, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("cwd"):
                    cwd = o["cwd"]
                ts_ms = parse_ts(o.get("timestamp"))
                if not C.in_year(ts_ms):
                    continue
                t = o.get("type")
                dt = local_dt(ts_ms)
                dk = day_key(dt)
                if not start_ms or ts_ms < start_ms: start_ms = ts_ms
                if ts_ms > end_ms: end_ms = ts_ms
                if last_ms and ts_ms > last_ms:
                    add = min(ts_ms - last_ms, GAP_CAP_MS)
                    active_ms += add
                    C.day(dk)["minutes"] += add / 60000.0
                    C.mark_minutes(ts_ms - add, ts_ms)
                if ts_ms > last_ms: last_ms = ts_ms
                if t == "user":
                    txt = str((o.get("message") or {}).get("content") or o.get("content") or "").strip()
                    if txt:
                        days_set.add(dk)
                        C.score_prompt(txt, ts_ms, project_name(cwd), src)
                        s_prompts += 1
                        text_buf += " " + txt[:1500]
                elif t == "assistant":
                    days_set.add(dk)
                    s_msgs += 1
                    C.agg["assistantTurns"] += 1
                    C.day(dk)["msgs"] += 1
                    src["replies"] += 1
        if start_ms:
            C.finalize_session(project_name(cwd), cwd, start_ms, end_ms, active_ms, s_prompts, s_msgs, 0, "commandcode", text_buf, days_set, src)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=datetime.now().year)
    ap.add_argument("--vps-hermes", default=None)
    ap.add_argument("--vps-opencode", default=None)
    args = ap.parse_args()

    C = Collector(args.year)
    scan_codex(C)
    scan_opencode(C)
    if args.vps_opencode:
        scan_opencode(C, os.path.expanduser(args.vps_opencode), "opencode-vps", "OpenCode (VPS)")
    scan_hermes_db(C, os.path.expanduser("~/.hermes/state.db"), "hermes-local", "Hermes (Local)")
    if args.vps_hermes:
        scan_hermes_db(C, os.path.expanduser(args.vps_hermes), "hermes-vps", "Hermes (VPS)")
    ag_db_cids = scan_antigravity_dbs(C)
    t3_cids = scan_t3(C)
    cli_cids = scan_antigravity_cli(C, ag_db_cids)
    scan_antigravity_summaries(C, ag_db_cids | cli_cids | t3_cids)
    scan_commandcode(C)

    C.agg["filesTouched"] = len(C.file_set)
    sources_out = []
    for s in C.sources.values():
        if s["prompts"] or s["replies"] or s["tokens"]:
            sources_out.append({
                "id": s["id"],
                "name": s["name"],
                "sessions": s["sessions"],
                "prompts": s["prompts"],
                "replies": s["replies"],
                "hours": round(s["activeMs"] / 3600000.0, 1),
                "tokens": s["tokens"],
                "subagents": s["subagents"],
            })

    out = {
        "agg": C.agg,
        "minuteIndices": sorted(C.minutes),
        "sources": sources_out,
    }
    print(json.dumps(out))


if __name__ == "__main__":
    main()

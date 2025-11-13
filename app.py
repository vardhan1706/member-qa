from __future__ import annotations
import os
import re
import json
import time
from typing import Dict, Any, List, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from dateutil import parser as dtp
from rapidfuzz import process as rf_process

UPSTREAM = os.getenv(
    "UPSTREAM_URL",
    "http://november7-730026606190.europe-west1.run.app/messages/",
)
REFRESH_SECONDS = int(os.getenv("REFRESH_SECONDS", "300"))

app = FastAPI(title="Member QA")

class AskResponse(BaseModel):
    answer: str

STATE: Dict[str, Any] = {"raw": [], "profiles": {}, "members": set(), "last_refresh": 0}

# -----------------------------
# Fetch + normalize upstream
# -----------------------------
async def fetch_messages() -> List[Dict[str, Any]]:
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        r = await client.get(UPSTREAM)
        r.raise_for_status()
        raw_text = r.text
        try:
            data = r.json()
        except Exception:
            data = json.loads(raw_text)

    # Find the list of messages regardless of container key
    msgs: Optional[List[Any]] = None
    if isinstance(data, list):
        msgs = data
    elif isinstance(data, dict):
        for key in ("messages", "data", "results", "items", "payload"):
            if key in data and isinstance(data[key], list):
                msgs = data[key]
                break
        if msgs is None:
            for v in data.values():
                if isinstance(v, list):
                    msgs = v
                    break
    if msgs is None:
        raise ValueError("Unrecognized upstream schema")

    def first(*vals):
        for v in vals:
            if v:
                return v
        return None

    def join_name(first_name, last_name):
        fn = (first_name or "").strip()
        ln = (last_name or "").strip()
        if fn and ln:
            return f"{fn} {ln}"
        return fn or ln or None

    # Normalize each message to {id, member, text, ts}
    norm: List[Dict[str, Any]] = []
    for m in msgs:
        if not isinstance(m, dict):
            continue

        member = (
            m.get("member") or m.get("name") or m.get("user") or m.get("author")
            or m.get("sender") or m.get("from") or m.get("username") or m.get("owner")
            or m.get("fullName") or m.get("displayName") or m.get("user_name")  # upstream key
        )
        if isinstance(member, dict):
            member = first(
                member.get("name"),
                join_name(member.get("first"), member.get("last")),
                join_name(member.get("first_name"), member.get("last_name")),
                join_name(member.get("firstName"), member.get("lastName")),
                member.get("username"),
                member.get("id"),
            )
        if not member:
            author = m.get("author") or m.get("sender") or m.get("user") or m.get("from")
            if isinstance(author, dict):
                member = first(
                    author.get("name"),
                    join_name(author.get("first"), author.get("last")),
                    join_name(author.get("first_name"), author.get("last_name")),
                    join_name(author.get("firstName"), author.get("lastName")),
                    author.get("username"),
                    author.get("id"),
                )

        text = first(
            m.get("text"), m.get("message"), m.get("content"),
            m.get("body"), m.get("textBody"), m.get("msg"),
            m.get("messageText"), m.get("description"),
            (m.get("data") or {}).get("text") if isinstance(m.get("data"), dict) else None,
            (m.get("payload") or {}).get("text") if isinstance(m.get("payload"), dict) else None,
        )
        ts = first(
            m.get("timestamp"), m.get("time"), m.get("created_at"), m.get("createdAt"),
            m.get("date"), m.get("datetime"),
        )

        norm.append({
            "id": first(m.get("id"), m.get("_id"), m.get("uuid")),
            "member": member,
            "text": text,
            "ts": ts,
        })

    return [x for x in norm if x.get("member") and x.get("text")]

# -----------------------------
# Patterns
# -----------------------------
CAR_PAT = re.compile(
    r"(?P<name>[A-Z][a-z]+(?:\s[A-Z][a-z]+)*)\s+(?:has|owns|keeps)\s+(?P<num>\d+)\s+cars?",
    re.I,
)
FAV_REST_PAT = re.compile(
    r"(?P<name>[A-Z][a-z]+(?:\s[A-Z][a-z]+)*)\s+(?:loves|likes|favourites?|favorite)\s+restaurants?:?\s*(?P<list>[^.]+)",
    re.I,
)
TRIP_PAT = re.compile(
    r"(?P<name>[A-Z][a-z]+(?:\s[A-Z][a-z]+)*)\s+.+?\btrip\b.*?to\s+(?P<dest>[A-Z][\w\s]+)(?:\s+on\s+|\s+in\s+|\s+for\s+|\s+around\s+)?(?P<when>[^.?!,]+)?",
    re.I,
)

NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10
}
SELF_CAR_PAT = re.compile(
    r"\bI\s+(?:have|own|keep)\s+(?P<num>\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+cars?\b",
    re.I,
)
SELF_FAV_PAT = re.compile(
    r"\bI\s+(?:love|like)\s+(?:these\s+)?restaurants?:?\s*(?P<list>[^.]+)",
    re.I,
)
SELF_TRIP_PAT = re.compile(
    r"\bI(?:'m|\s+am)?\s+(?:planning|taking|booking|organizing)\s+(?:a\s+)?trip\s+to\s+(?P<dest>[A-Z][\w\s]+)(?:\s+on\s+|\s+in\s+|\s+for\s+|\s+around\s+)?(?P<when>[^.?!,]+)?",
    re.I,
)

WHEN_Q = re.compile(
    r"^\s*when\s+is\s+(?P<name>[A-Za-z\s]+?)\s+planning\s+(?:his|her|their)?\s*trip\s+to\s+(?P<dest>[^?]+)\?*$",
    re.I,
)
CARS_Q = re.compile(r"^\s*how\s+many\s+cars\s+does\s+(?P<name>[A-Za-z\s]+?)\s+have\?*$", re.I)
FAV_Q  = re.compile(r"^\s*what\s+are\s+(?P<name>[A-Za-z\s]+?)\s*'?s\s+favorite\s+restaurants\?*$", re.I)

# -----------------------------
# Extraction
# -----------------------------
def parse_date(s: str) -> Optional[str]:
    try:
        return dtp.parse(s, fuzzy=True).date().isoformat()
    except Exception:
        return None

def extract_facts(msgs: List[Dict[str, Any]], known_names: List[str]) -> Dict[str, Dict[str, Any]]:
    profiles: Dict[str, Dict[str, Any]] = {}

    def ensure(name: str) -> Dict[str, Any]:
        if name not in profiles:
            profiles[name] = {"cars": None, "favorite_restaurants": [], "trips": []}
        return profiles[name]

    def parse_num(tok: str) -> Optional[int]:
        tok = (tok or "").strip().lower()
        if tok.isdigit():
            return int(tok)
        return NUMBER_WORDS.get(tok)

    known_set = {k.strip() for k in known_names if k and k.strip()}

    def pick_known(candidate: str) -> Optional[str]:
        c = (candidate or "").strip()
        if not c:
            return None
        if c in known_set:
            return c
        if not known_set:
            return None
        best, score, _ = rf_process.extractOne(c, list(known_set))
        return best if score >= 90 else None  # strict to avoid “Arrange”, “Please”, etc.

    for m in msgs:
        text = m["text"] or ""
        speaker = (m.get("member") or "").strip()

        # third-person facts
        for hit in CAR_PAT.finditer(text):
            cand = hit.group("name").strip()
            name = pick_known(cand)
            if not name:
                continue
            n = parse_num(hit.group("num"))
            if n is not None:
                ensure(name)["cars"] = n

        for hit in FAV_REST_PAT.finditer(text):
            cand = hit.group("name").strip()
            name = pick_known(cand)
            if not name:
                continue
            items = [x.strip(" ,;:.") for x in hit.group("list").split(",") if x.strip()]
            if items:
                p = ensure(name)
                for it in items:
                    if it not in p["favorite_restaurants"]:
                        p["favorite_restaurants"].append(it)

        for hit in TRIP_PAT.finditer(text):
            cand = hit.group("name").strip()
            name = pick_known(cand)
            if not name:
                continue
            dest = hit.group("dest").strip()
            when_raw = (hit.group("when") or "").strip()
            when = parse_date(when_raw) if when_raw else None
            ensure(name)["trips"].append(
                {"destination": dest, "when": when or when_raw or None, "source": m.get("id")}
            )

        # first-person facts (speaker is guaranteed a real member)
        if speaker:
            s = ensure(speaker)

            h = SELF_CAR_PAT.search(text)
            if h:
                n = parse_num(h.group("num"))
                if n is not None:
                    s["cars"] = n

            h = SELF_FAV_PAT.search(text)
            if h:
                items = [x.strip(" ,;:.") for x in h.group("list").split(",") if x.strip()]
                for it in items:
                    if it not in s["favorite_restaurants"]:
                        s["favorite_restaurants"].append(it)

            h = SELF_TRIP_PAT.search(text)
            if h:
                dest = h.group("dest").strip()
                when_raw = (h.group("when") or "").strip()
                when = parse_date(when_raw) if when_raw else None
                s["trips"].append(
                    {"destination": dest, "when": when or when_raw or None, "source": m.get("id")}
                )

    return profiles

# -----------------------------
# Cache / lifecycle
# -----------------------------
async def ensure_fresh() -> None:
    if time.time() - STATE["last_refresh"] < REFRESH_SECONDS and STATE["raw"]:
        return
    msgs = await fetch_messages()
    STATE["raw"] = msgs
    known_members = [m["member"] for m in msgs if m.get("member")]
    STATE["profiles"] = extract_facts(msgs, known_members)
    STATE["members"] = set(known_members)
    STATE["last_refresh"] = time.time()

@app.on_event("startup")
async def on_start() -> None:
    await ensure_fresh()

def pick_member(name: str) -> Optional[str]:
    if not STATE["members"]:
        return None
    cand, score, _ = rf_process.extractOne(name.strip(), list(STATE["members"]))
    return cand if score >= 70 else None

# -----------------------------
# API
# -----------------------------
@app.get("/ask", response_model=AskResponse)
async def ask(q: str = Query(..., min_length=3)) -> AskResponse:
    await ensure_fresh()

    m = WHEN_Q.match(q)
    if m:
        name = pick_member(m.group("name")) or m.group("name").strip()
        dest = m.group("dest").strip()
        prof = STATE["profiles"].get(name)
        if not prof:
            return AskResponse(answer=f"I don’t have any trip info for {name}.")
        trips = [t for t in prof.get("trips", []) if t.get("destination") and dest.lower() in t["destination"].lower()]
        if not trips:
            return AskResponse(answer=f"No recorded trip to {dest} for {name}.")
        t = sorted(trips, key=lambda x: (x.get("when") is None, x.get("when")))[0]
        return AskResponse(
            answer=(f"{name} plans to go to {dest} on {t['when']}" if t.get("when")
                    else f"{name} is planning a trip to {dest}, date not specified.")
        )

    m = CARS_Q.match(q)
    if m:
        name_query = m.group("name").strip()
        name = pick_member(name_query) or name_query
        prof = STATE["profiles"].get(name)
        if prof and prof.get("cars") is not None:
            return AskResponse(answer=f"{name} has {prof['cars']} car(s).")

        # heuristic fallback from raw text
        num_words = {"a":1,"an":1,"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}
        car_line_pat = re.compile(rf"{re.escape(name.split()[0])}.*?\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+cars?\b", re.I)
        self_line_pat = re.compile(rf"^\s*I\s+(?:have|own|keep)\s+(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+cars?\b", re.I)

        best = None
        for mobj in STATE["raw"]:
            member = (mobj.get("member") or "").strip()
            text = (mobj.get("text") or "")
            m3 = car_line_pat.search(text)
            if m3:
                tok = m3.group(1).lower()
                n = int(tok) if tok.isdigit() else num_words.get(tok)
                if n:
                    best = n; break
            if member and name.lower() == member.lower():
                m1 = self_line_pat.search(text)
                if m1:
                    tok = m1.group(1).lower()
                    n = int(tok) if tok.isdigit() else num_words.get(tok)
                    if n:
                        best = n; break

        if best is not None:
            return AskResponse(answer=f"{name} has {best} car(s).")
        return AskResponse(answer=f"I don’t have a car count for {name}.")

    m = FAV_Q.match(q)
    if m:
        name = pick_member(m.group("name")) or m.group("name").strip()
        prof = STATE["profiles"].get(name)
        if not prof or not prof.get("favorite_restaurants"):
            return AskResponse(answer=f"No favorite restaurants on record for {name}.")
        return AskResponse(answer=f"{name}’s favorites: " + ", ".join(prof["favorite_restaurants"]))

    # fuzzy fallback: return most similar message
    corpus = [x["text"] for x in STATE["raw"]]
    if corpus:
        best, score, _ = rf_process.extractOne(q, corpus)
        if score >= 70:
            return AskResponse(answer=best)

    raise HTTPException(status_code=404, detail="Couldn’t infer an answer from the available messages.")

@app.get("/_profiles")
async def profiles_dump() -> Dict[str, Any]:
    await ensure_fresh()
    return STATE["profiles"]

@app.get("/_raw")
async def raw_peek() -> Dict[str, Any]:
    await ensure_fresh()
    return {"count": len(STATE["raw"]), "sample": STATE["raw"][:5]}

@app.get("/_find")
async def find(q: str):
    await ensure_fresh()
    hits = []
    for m in STATE["raw"]:
        t = (m.get("text") or "")
        if q.lower() in t.lower():
            hits.append({"member": m.get("member"), "text": t})
        if len(hits) >= 50:
            break
    return {"count": len(hits), "hits": hits}

@app.get("/healthz")
async def health() -> Dict[str, Any]:
    return {"ok": True, "last_refresh": STATE["last_refresh"], "members": sorted(list(STATE["members"]))}

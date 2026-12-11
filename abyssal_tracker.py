import json
import os
import threading
import time
import uuid
import re
from datetime import datetime, timedelta

# ==============================================================================
# 1. SHIP PROFILES (set per character and ship by clicking a character row)
# ==============================================================================
DEFAULT_PROFILE = {
    "max_alpha": 1000.0,     # Biggest single volley the fit can do (from Pyfa)
    "cycle_time": 4.0,       # Weapon cycle time in seconds
    "max_rep_dps": 150.0,    # HP per second the tank can repair
    "is_vorton": False,      # Vorton projectors: show arcs that hit
}

# A player as other pilots' logs show them: ">Name[CORP](Ship)" or ">Name[CORP][ALLY](Ship)"
SHIP_TAG_RE = re.compile(r">([^<>\[\]]+?)\[[^\]<]*\](?:\[[^\]<]*\])?\(([^)<]+)\)")


def _clean_profile(values, base=None):
    out = dict(base or DEFAULT_PROFILE)
    for key in ("max_alpha", "cycle_time", "max_rep_dps"):
        try:
            v = float((values or {}).get(key, out[key]))
            if v > 0:
                out[key] = v
        except (TypeError, ValueError):
            pass
    if "is_vorton" in (values or {}):
        out["is_vorton"] = bool(values["is_vorton"])
    return out


class ShipProfileStore:
    """Remembers fit values per character per ship, and which ship each character flies.

    File: ships -> {character: {"ship": current ship, "ships": {ship: values}}}
    The ship is picked up from fleetmates' combat logs (Name[CORP](Ship)) or set by hand.
    """

    def __init__(self, path=None):
        self.path = path or SHIP_PROFILES_FILE
        self._lock = threading.RLock()
        data = _read_json(self.path, {})
        chars = data.get("characters", {}) if isinstance(data, dict) else {}
        self._chars = {str(c): {"ship": str(v.get("ship") or ""),
                                "ships": {str(k): _clean_profile(x) for k, x in (v.get("ships") or {}).items()
                                          if isinstance(x, dict)}}
                       for c, v in chars.items() if isinstance(v, dict)}
        self._known = set(self._chars)   # characters that are ours (friendly)

    def _save(self):
        _write_json(self.path, {"characters": self._chars})

    def register(self, char):
        with self._lock:
            self._known.add(char)

    def is_friendly(self, text):
        """True for our own characters and any player (Name[CORP](Ship)); NPCs never have that tag."""
        with self._lock:
            if any(c in text for c in self._known):
                return True
        return bool(SHIP_TAG_RE.search(">" + text if not text.startswith(">") else text))

    def ship(self, char):
        with self._lock:
            return self._chars.get(char, {}).get("ship", "")

    def profile(self, char, ship=None):
        """Values for this character's ship; a ship never set up for this character borrows
        another character's values for the same ship, else the defaults."""
        with self._lock:
            entry = self._chars.get(char, {})
            ship = entry.get("ship", "") if ship is None else ship
            if ship in entry.get("ships", {}):
                return dict(entry["ships"][ship])
            for other in self._chars.values():
                if ship and ship in other.get("ships", {}):
                    return dict(other["ships"][ship])
            return dict(DEFAULT_PROFILE)

    def has_own_values(self, char, ship):
        with self._lock:
            return ship in self._chars.get(char, {}).get("ships", {})

    def known_ships(self):
        with self._lock:
            return sorted({s for v in self._chars.values() for s in v["ships"]} |
                          {v["ship"] for v in self._chars.values() if v["ship"]})

    def set_ship(self, char, ship):
        ship = (ship or "").strip()
        with self._lock:
            entry = self._chars.setdefault(char, {"ship": "", "ships": {}})
            if not ship or entry["ship"] == ship:
                return False
            entry["ship"] = ship
            self._save()
            return True

    def set_values(self, char, ship, values):
        ship = (ship or "").strip()
        with self._lock:
            entry = self._chars.setdefault(char, {"ship": "", "ships": {}})
            if ship:
                entry["ship"] = ship
            entry["ships"][ship] = _clean_profile(values, self.profile(char, ship))
            self._save()

    def observe(self, line):
        """Pick up our characters' ships from a log line; returns {char: ship} that changed."""
        changed = {}
        if "](" not in line:
            return changed
        for m in SHIP_TAG_RE.finditer(line):
            name, ship = m.group(1).strip(), m.group(2).strip()
            with self._lock:
                ours = name in self._known
            if ours and self.set_ship(name, ship):
                changed[name] = ship
        return changed


# Regex helpers for log parsing
ENEMY_MISS_RE = re.compile(r"\(combat\)\s+(.+?)\s+misses you completely", re.IGNORECASE)
YOU_MISS_RE = re.compile(r"\(combat\)\s+Your\s+.+?\s+misses\s+(.+?)\s+completely", re.IGNORECASE)
FULL_TARGET_RE = re.compile(r"<font size=10>to</font>\s*<b>(?:<color=[^>]+>)?([^<]+)</b>", re.IGNORECASE)
# "(notify) Pithi A-Type Small Shield Booster requires 18,0 units of charge. The capacitor has only 0,1 units."
# = a module failed to cycle because the capacitor is empty.
CAP_EMPTY_RE = re.compile(r"requires\s+[\d.,\s]+units of charge\.\s*The capacitor has only", re.IGNORECASE)
CAP_FLASH_SEC = 4.0  # keep flashing this long after the last capacitor-empty line

# "(None) Undocking from <station> to <system> solar system." marks the start of a new run cycle.
UNDOCK_RE = re.compile(r"\(None\)\s*Undocking from", re.IGNORECASE)
INCOMING_ATTACKER_RE = re.compile(r"\(combat\)\s*<color=[^>]+><b>\d+</b>\s*<color=[^>]+><font size=10>from</font>\s*<b>(?:<color=[^>]+>)?([^<]+)</b>", re.IGNORECASE)

DATA_DIR = os.path.join(os.path.expanduser("~"), ".eve_multi_tools")
RUNS_FILE = os.path.join(DATA_DIR, "abyssal_runs.json")
LIVE_FILE = os.path.join(DATA_DIR, "abyssal_live_run.json")
SHIP_PROFILES_FILE = os.path.join(DATA_DIR, "ship_profiles.json")

WEATHERS = ["Dark", "Electrical", "Exotic", "Firestorm", "Gamma"]
TIERS = ["0", "1", "2", "3", "4", "5", "6"]
WALL_FMT = "%Y-%m-%d %H:%M:%S"


def _read_json(path, fallback):
    if not os.path.exists(path):
        return fallback
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(fallback)) else fallback
    except Exception:
        return fallback


def _write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def load_runs(path=None):
    data = _read_json(path or RUNS_FILE, {"runs": []})
    runs = data.get("runs", []) if isinstance(data, dict) else []
    return [r for r in runs if isinstance(r, dict) and r.get("id")]


def save_runs(runs, path=None):
    _write_json(path or RUNS_FILE, {"runs": runs})


_runs_cache = {"key": None, "runs": []}


def load_runs_cached(path=None):
    """load_runs, but only re-reads the file when it changes (for UI refresh loops)."""
    path = path or RUNS_FILE
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    if _runs_cache["key"] != key:
        _runs_cache["key"] = key
        _runs_cache["runs"] = load_runs(path)
    return _runs_cache["runs"]


def load_live_rooms(path=None):
    data = _read_json(path or LIVE_FILE, {"rooms": []})
    rooms = data.get("rooms", []) if isinstance(data, dict) else []
    return [r for r in rooms if isinstance(r, dict)]


def load_live_undock(path=None):
    data = _read_json(path or LIVE_FILE, {})
    return str(data.get("undock_at") or ""), bool(data.get("undock_used", False))


def save_live_state(rooms, undock_at="", undock_used=False, path=None):
    _write_json(path or LIVE_FILE, {"rooms": rooms, "undock_at": undock_at, "undock_used": undock_used})


def snapshot_room(room: dict) -> dict:
    if "enemies" in room and "dmg_by_enemy" not in room:
        enemies = list(room.get("enemies") or [])
    else:
        dmg_map = room.get("dmg_by_enemy", {})
        cnt_map = room.get("max_tick_hits", {})
        enemies = [
            {
                "name": name,
                "count": max(1, int(cnt_map.get(name, 1))),
                "dmg": dmg,
            }
            for name, dmg in sorted(dmg_map.items(), key=lambda kv: kv[1], reverse=True)
        ]
    return {
        "room_num": int(room.get("room_num", 0)),
        "started_at": str(room.get("started_at", "")),
        "duration_sec": float(room.get("duration_sec", 0.0)),
        "total_enemy_dmg": float(room.get("total_enemy_dmg", 0.0)),
        "friendly_fire_dmg": float(room.get("friendly_fire_dmg", 0.0)),
        "dmg_by_char": {str(k): float(v) for k, v in (room.get("dmg_by_char") or {}).items()},
        "enemies": enemies,
    }


def build_run(rooms) -> dict:
    rooms = [snapshot_room(r) for r in rooms[:3]]
    return {
        "id": uuid.uuid4().hex,
        "started_at": rooms[0].get("started_at", "") if rooms else "",
        "ended_at": datetime.now().strftime(WALL_FMT),
        "weather": "",
        "tier": "",
        "rooms": rooms,
    }


def append_run(run, path=None):
    runs = load_runs(path)
    runs.append(run)
    save_runs(runs, path)
    return run


def update_run_tags(run_id, weather=None, tier=None, path=None):
    runs = load_runs(path)
    for run in runs:
        if run.get("id") != run_id:
            continue
        if weather is not None:
            run["weather"] = weather if weather in WEATHERS else ""
        if tier is not None:
            run["tier"] = tier if tier in TIERS else ""
        save_runs(runs, path)
        return run
    return None


def runs_by_date(runs):
    grouped = {}
    for run in runs:
        day = str(run.get("ended_at", ""))[:10]
        if len(day) != 10:
            continue
        grouped.setdefault(day, []).append(run)
    for day_runs in grouped.values():
        day_runs.sort(key=lambda r: r.get("ended_at", ""), reverse=True)
    return grouped


def fmt_duration(seconds) -> str:
    total = int(round(float(seconds or 0)))
    minutes, secs = divmod(max(0, total), 60)
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _parse_wall(value):
    try:
        return datetime.strptime(str(value), WALL_FMT)
    except (TypeError, ValueError):
        return None


def is_tagged(run) -> bool:
    return bool(run.get("weather")) and bool(run.get("tier"))


def run_tag_label(run) -> str:
    tier = str(run.get("tier") or "")
    weather = str(run.get("weather") or "")
    return " ".join(part for part in ([f"T{tier}"] if tier else []) + ([weather] if weather else []))


def run_totals(run) -> dict:
    """Aggregated numbers for one saved run."""
    rooms = run.get("rooms") or []
    combat_sec = sum(float(r.get("duration_sec", 0.0)) for r in rooms)
    dmg = sum(float(r.get("total_enemy_dmg", 0.0)) for r in rooms)
    ff = sum(float(r.get("friendly_fire_dmg", 0.0)) for r in rooms)
    by_char = {}
    for r in rooms:
        for char, val in (r.get("dmg_by_char") or {}).items():
            by_char[char] = by_char.get(char, 0.0) + float(val)
    start = _parse_wall(run.get("started_at"))
    end = _parse_wall(run.get("ended_at"))
    elapsed = (end - start).total_seconds() if (start and end and end >= start) else None
    return {
        "combat_sec": combat_sec,
        "elapsed_sec": elapsed,
        "dmg": dmg,
        "ff": ff,
        "dps": dmg / combat_sec if combat_sec > 0 else 0.0,
        "dmg_by_char": by_char,
    }


CYCLE_MAX_SEC = 45 * 60  # longer gaps between undocks count as a break, not a run cycle


def cycle_stats(runs) -> dict:
    """Run cycle = undock to next undock (fight + loot + dock + restock). Breaks are left out."""
    undocks = sorted(t for t in (_parse_wall(r.get("undock_at")) for r in runs) if t)
    cycles = [(b - a).total_seconds() for a, b in zip(undocks, undocks[1:])]
    cycles = [c for c in cycles if 0 < c <= CYCLE_MAX_SEC]
    avg = sum(cycles) / len(cycles) if cycles else 0.0
    return {"cycles": len(cycles), "avg_cycle_sec": avg, "runs_per_hour": 3600.0 / avg if avg else 0.0}


def cycle_label(runs) -> str:
    c = cycle_stats(runs)
    if not c["cycles"]:
        return ""
    return f"{c['runs_per_hour']:.1f} runs/h (avg cycle {fmt_duration(c['avg_cycle_sec'])})"


def day_summary(runs) -> dict:
    totals = [run_totals(r) for r in runs]
    times = [t["combat_sec"] for t in totals if t["combat_sec"] > 0]
    combat = sum(t["combat_sec"] for t in totals)
    dmg = sum(t["dmg"] for t in totals)
    return {
        "count": len(runs),
        "untagged": sum(1 for r in runs if not is_tagged(r)),
        "combat_sec": combat,
        "avg_sec": (sum(times) / len(times)) if times else 0.0,
        "fastest_sec": min(times) if times else 0.0,
        "slowest_sec": max(times) if times else 0.0,
        "dmg": dmg,
        "dps": dmg / combat if combat > 0 else 0.0,
    }


def tier_weather_stats(runs) -> list:
    """One row per tier+weather combo across all runs; untagged runs grouped last."""
    groups = {}
    for run in runs:
        key = (str(run.get("tier") or ""), str(run.get("weather") or "")) if is_tagged(run) else None
        groups.setdefault(key, []).append(run)
    rows = []
    for key, group in groups.items():
        s = day_summary(group)
        rows.append({
            "label": f"T{key[0]} {key[1]}" if key else "Untagged",
            "sort": (0, int(key[0]) if key[0].isdigit() else 99, key[1]) if key else (1, 0, ""),
            "count": s["count"],
            "avg_sec": s["avg_sec"],
            "best_sec": s["fastest_sec"],
            "dps": s["dps"],
        })
    rows.sort(key=lambda row: row["sort"])
    return rows


def untagged_today(runs) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for r in runs if str(r.get("ended_at", ""))[:10] == today and not is_tagged(r))


def run_summary_line(run) -> str:
    ended = str(run.get("ended_at", ""))
    clock = ended[11:16] if len(ended) >= 16 else "--:--"
    tag = run_tag_label(run) if is_tagged(run) else f"? {run_tag_label(run)}".rstrip()
    t = run_totals(run)
    return f"{clock}   {tag:<20} {t['dmg']:>12,.0f} dmg   {fmt_duration(t['combat_sec']):>7}   {t['dps']:>7,.0f} dps"


SHIP_PROFILES = ShipProfileStore()


class PilotCombatMonitor:
    """Tracks live weapon application (Alpha bar), cycle timeouts, and active tank overload."""

    def __init__(self, char_name: str):
        self.char_name = char_name
        SHIP_PROFILES.register(char_name)

        # Current volley grouping (groups multi-arc Vorton hits sharing the same EVE timestamp)
        self._current_volley_ts = None
        self._current_volley_enemy_dmg = 0.0
        self._current_volley_ff_dmg = 0.0
        self._current_volley_arcs = 0
        self._current_volley_useful_arcs = 0

        # Last completed/active volley stats shown on the Alpha bar
        self.last_volley_dmg = 0.0
        self.last_volley_ff = 0.0
        self.last_volley_arcs = 0
        self.last_volley_useful_arcs = 0
        self.last_shot_mono = 0.0
        self.missed_last_shot = False

        # Fast rolling incoming damage window (4 seconds) for instant tank overload alerts
        self._fast_inc_hits = []

    @property
    def profile(self):
        """Values for the ship this character is flying right now (changes when they swap ships)."""
        return SHIP_PROFILES.profile(self.char_name)

    def record_outgoing_hit(self, eve_ts, dmg: float, raw_line: str):
        mono_now = time.monotonic()
        m = FULL_TARGET_RE.search(raw_line)
        full_target = m.group(1).strip() if m else ""

        is_friendly = SHIP_PROFILES.is_friendly(full_target)
        is_weather = "weather" in full_target.lower() or dmg == 0

        if self._current_volley_ts != eve_ts:
            self._current_volley_ts = eve_ts
            self._current_volley_enemy_dmg = 0.0
            self._current_volley_ff_dmg = 0.0
            self._current_volley_arcs = 0
            self._current_volley_useful_arcs = 0

        self._current_volley_arcs += 1
        if is_friendly:
            self._current_volley_ff_dmg += dmg
        elif not is_weather:
            self._current_volley_enemy_dmg += dmg
            self._current_volley_useful_arcs += 1

        self.last_volley_dmg = self._current_volley_enemy_dmg
        self.last_volley_ff = self._current_volley_ff_dmg
        self.last_volley_arcs = self._current_volley_arcs
        self.last_volley_useful_arcs = self._current_volley_useful_arcs
        self.last_shot_mono = mono_now
        self.missed_last_shot = False

    def record_outgoing_miss(self):
        self.last_volley_dmg = 0.0
        self.last_volley_ff = 0.0
        self.last_volley_arcs = 0
        self.last_volley_useful_arcs = 0
        self.last_shot_mono = time.monotonic()
        self.missed_last_shot = True

    def record_cap_empty(self):
        self.last_cap_empty_mono = time.monotonic()

    def record_incoming_hit(self, dmg: float):
        self._fast_inc_hits.append((time.monotonic(), dmg))

    def get_live_metrics(self) -> dict:
        mono_now = time.monotonic()
        profile = self.profile
        cycle_timeout = profile["cycle_time"] + 1.5

        if self.missed_last_shot or (mono_now - self.last_shot_mono) > cycle_timeout:
            active_alpha_dmg = 0.0
            alpha_ratio = 0.0
            is_firing = False
        else:
            active_alpha_dmg = self.last_volley_dmg
            max_alpha = max(1.0, profile["max_alpha"])
            alpha_ratio = active_alpha_dmg / max_alpha
            is_firing = True

        window_sec = 4.0
        cutoff = mono_now - window_sec
        self._fast_inc_hits = [(t, d) for t, d in self._fast_inc_hits if t >= cutoff]

        live_inc_dps = (sum(d for _, d in self._fast_inc_hits) / window_sec) if self._fast_inc_hits else 0.0
        max_rep = max(1.0, profile["max_rep_dps"])
        tank_ratio = live_inc_dps / max_rep
        tank_overloaded = live_inc_dps > max_rep

        return {
            "is_firing": is_firing,
            "active_alpha_dmg": active_alpha_dmg,
            "max_alpha": profile["max_alpha"],
            "alpha_ratio": alpha_ratio,
            "friendly_fire_volley": self.last_volley_ff,
            "vorton_arcs": f"{self.last_volley_useful_arcs}/{self.last_volley_arcs}" if profile["is_vorton"] else "",
            "live_inc_dps": live_inc_dps,
            "max_rep_dps": profile["max_rep_dps"],
            "tank_ratio": tank_ratio,
            "tank_overloaded": tank_overloaded,
            "cap_empty": (mono_now - getattr(self, "last_cap_empty_mono", -1e9)) <= CAP_FLASH_SEC,
        }


class AbyssalRoomTracker:
    """Groups fleet combat across all 3 characters into Rooms/Fights and estimates enemy counts."""

    ROOM_IDLE_TIMEOUT = 30.0  # Seconds of zero combat before locking in a room clear
    RUN_MAX_SEC = 30 * 60     # A run older than this is over (the abyss itself lasts 20 min);
                              # an unfinished one is dropped so a normal site can't linger as room 1

    def __init__(self):
        # Called from every character's log-reader thread and from the UI thread.
        self._lock = threading.RLock()
        self.rooms = load_live_rooms()  # Finalized rooms of the unfinished run
        self.active_room = None         # Currently active room dict
        # Last undock (wall clock) and whether a saved run already claimed it
        self.undock_at, self.undock_used = load_live_undock()
        if len(self.rooms) >= 3:
            self._commit_run()
        self._expire_stale_run()

    def _run_started_at(self):
        """Wall-clock start of the unfinished run (its first room), or None."""
        first = self.rooms[0] if self.rooms else self.active_room
        return _parse_wall(first.get("started_at")) if first else None

    def _expire_stale_run(self):
        """Drop an unfinished run once RUN_MAX_SEC has passed since its first room started."""
        with self._lock:
            start = self._run_started_at()
            if not start:
                return
            deadline = start + timedelta(seconds=self.RUN_MAX_SEC)
            if datetime.now() < deadline:
                return
            self.rooms = []
            # A room that began after the deadline is the first room of a new run: keep it
            a = self.active_room
            if a and (_parse_wall(a.get("started_at")) or start) < deadline:
                self.active_room = None
            elif a:
                a["room_num"] = 1
            self._save_live()

    def _new_room(self, room_num: int):
        return {
            "room_num": room_num,
            "started_at": datetime.now().strftime(WALL_FMT),
            "start_mono": time.monotonic(),
            "last_event_mono": time.monotonic(),
            "total_enemy_dmg": 0.0,
            "friendly_fire_dmg": 0.0,
            "dmg_by_char": {},        # our char_name -> enemy dmg dealt
            "dmg_by_enemy": {},       # enemy_name -> total dmg taken
            "max_tick_hits": {},      # enemy_name -> highest simultaneous count seen in 1 tick
            "_tick_bucket": {},       # (eve_ts, source_char, direction, enemy_name) -> count
        }

    def view(self):
        """Thread-safe copy of (finished rooms, active room or None) for the UI."""
        with self._lock:
            rooms = [dict(r) for r in self.rooms]
            active = None
            if self.active_room:
                a = self.active_room
                active = {k: v for k, v in a.items() if k != "_tick_bucket"}
                for k in ("dmg_by_char", "dmg_by_enemy", "max_tick_hits"):
                    active[k] = dict(a[k])
            return rooms, active

    def _ensure_active_room(self):
        self._expire_stale_run()
        now = time.monotonic()
        if self.active_room and (now - self.active_room["last_event_mono"]) > self.ROOM_IDLE_TIMEOUT:
            self.finalize_room()
        if self.active_room is None:
            self.active_room = self._new_room(len(self.rooms) + 1)
        self.active_room["last_event_mono"] = now

    def finalize_room(self):
        with self._lock:
            if not self.active_room:
                return
            r = self.active_room
            r["duration_sec"] = max(1.0, r["last_event_mono"] - r["start_mono"])
            self.rooms.append(snapshot_room(r))
            self.active_room = None
            self._after_room_locked()

    def _after_room_locked(self):
        if len(self.rooms) >= 3:
            self._commit_run()
        else:
            self._save_live()

    def _save_live(self):
        save_live_state(self.rooms, self.undock_at, self.undock_used)

    def _commit_run(self):
        if len(self.rooms) < 3:
            return
        run = build_run(self.rooms)
        if self.undock_at and not self.undock_used:
            run["undock_at"] = self.undock_at
            self.undock_used = True
        append_run(run)
        self.rooms = []
        self.active_room = None
        self._save_live()

    UNDOCK_MERGE_SEC = 120.0  # several characters undocking together, or undock-dock-undock, count once

    def record_undock(self):
        """Called when any character's log shows an undock: a new run cycle starts."""
        now = datetime.now()
        with self._lock:
            last = _parse_wall(self.undock_at)
            if last and not self.undock_used and (now - last).total_seconds() < self.UNDOCK_MERGE_SEC:
                return
            self.undock_at = now.strftime(WALL_FMT)
            self.undock_used = False
            self._save_live()

    def record_outgoing(self, char_name: str, eve_ts, dmg: float, raw_line: str):
        m = FULL_TARGET_RE.search(raw_line)
        full_target = m.group(1).strip() if m else "Unknown"

        if "weather" in full_target.lower() or dmg == 0:
            return

        with self._lock:
            self._ensure_active_room()
            r = self.active_room

            if SHIP_PROFILES.is_friendly(full_target):
                r["friendly_fire_dmg"] += dmg
                return

            # Clean enemy name
            enemy_name = full_target
            r["total_enemy_dmg"] += dmg
            r["dmg_by_enemy"][enemy_name] = r["dmg_by_enemy"].get(enemy_name, 0.0) + dmg
            r["dmg_by_char"][char_name] = r["dmg_by_char"].get(char_name, 0.0) + dmg

            # Vorton multi-arc counting: within 1 EVE timestamp, each arc hits a distinct rat
            key = (eve_ts, char_name, "out", enemy_name)
            r["_tick_bucket"][key] = r["_tick_bucket"].get(key, 0) + 1
            if r["_tick_bucket"][key] > r["max_tick_hits"].get(enemy_name, 0):
                r["max_tick_hits"][enemy_name] = r["_tick_bucket"][key]

    def record_enemy_presence(self, char_name: str, eve_ts, enemy_name: str):
        """Counts enemies firing on a pilot within the same game tick (even if they miss)."""
        enemy_name = enemy_name.strip()
        if not enemy_name or SHIP_PROFILES.is_friendly(enemy_name):
            return

        with self._lock:
            self._ensure_active_room()
            r = self.active_room
            r["dmg_by_enemy"].setdefault(enemy_name, 0.0)

            key = (eve_ts, char_name, "in", enemy_name)
            r["_tick_bucket"][key] = r["_tick_bucket"].get(key, 0) + 1
            if r["_tick_bucket"][key] > r["max_tick_hits"].get(enemy_name, 0):
                r["max_tick_hits"][enemy_name] = r["_tick_bucket"][key]

    def check_idle(self):
        with self._lock:
            self._expire_stale_run()
            if self.active_room and (time.monotonic() - self.active_room["last_event_mono"]) > self.ROOM_IDLE_TIMEOUT:
                self.finalize_room()

    def reset(self):
        with self._lock:
            self.rooms = []
            self.active_room = None
            self._save_live()


# Shared singleton room tracker across all 3 pilots
GLOBAL_ROOM_TRACKER = AbyssalRoomTracker()
# ==============================================================================
# 3. WINDOW 2: ABYSSAL ROOM & ENEMY ROSTER POPUP
# ==============================================================================
import tkinter as tk

# Same look as the main EVE DPS panel (see EVE_DPS.py C_BG / C_BORDER / TRANSPARENT / RADIUS)
PANEL_BG = "#0f1923"
PANEL_BORDER = "#1e3a5f"
PANEL_TRANSPARENT = "#010101"
PANEL_RADIUS = 14
PANEL_ICON = "#6f8aa3"
UI_FILE = os.path.join(DATA_DIR, "abyssal_ui.json")


def _rrect_points(x1, y1, x2, y2, r):
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


class PanelWindow(tk.Toplevel):
    """Borderless, see-through rounded panel matching the main DPS window.

    Subclasses put their header widgets in self.bar (pack side="right" for buttons;
    they land left of the close button) and their content in self.body.
    Drag the title bar to move, drag the ◢ corner to resize; position is remembered.
    """

    def __init__(self, master, title, default_size, min_size):
        super().__init__(master)
        self.title(title)
        self._min_w, self._min_h = min_size
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=PANEL_TRANSPARENT)
        self.attributes("-transparentcolor", PANEL_TRANSPARENT)
        try:
            alpha = float(master.winfo_toplevel().attributes("-alpha"))
        except Exception:
            alpha = 0.92
        # Note: no transient() here; on Windows a transient + overrideredirect window never shows.
        self.attributes("-alpha", alpha)

        self.geometry(self._saved_geometry(default_size, master))

        self._bg = tk.Canvas(self, bg=PANEL_TRANSPARENT, highlightthickness=0)
        self._bg.place(x=0, y=0, relwidth=1, relheight=1)
        self.bind("<Configure>", self._redraw_bg, add="+")

        inner = tk.Frame(self, bg=PANEL_BG)
        inner.place(x=6, y=4, relwidth=1, relheight=1, width=-12, height=-8)

        self.bar = tk.Frame(inner, bg=PANEL_BG, padx=4, pady=4)
        self.bar.pack(fill="x")
        self.title_label = tk.Label(
            self.bar, text=title.upper(), bg=PANEL_BG, fg="#90caf9", font=("Consolas", 10, "bold")
        )
        self.title_label.pack(side="left")
        close = tk.Label(self.bar, text="✕", bg=PANEL_BG, fg=PANEL_ICON,
                         font=("Segoe UI Symbol", 10), cursor="hand2", padx=4)
        close.pack(side="right", padx=(6, 0))
        close.bind("<Button-1>", lambda _e: self.close())
        close.bind("<Enter>", lambda _e: close.configure(fg="#ff8a80"))
        close.bind("<Leave>", lambda _e: close.configure(fg=PANEL_ICON))
        for w in (self.bar, self.title_label):
            w.bind("<ButtonPress-1>", self._move_start)
            w.bind("<B1-Motion>", self._move)
            w.bind("<ButtonRelease-1>", lambda _e: self._save_geometry())

        self.body = tk.Frame(inner, bg=PANEL_BG)
        self.body.pack(fill="both", expand=True)

        grip = tk.Label(inner, text="◢", bg=PANEL_BG, fg="#2c4a66", font=("Segoe UI Symbol", 8), cursor="size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<ButtonPress-1>", self._resize_start)
        grip.bind("<B1-Motion>", self._resize)
        grip.bind("<ButtonRelease-1>", lambda _e: self._save_geometry())

        self.protocol("WM_DELETE_WINDOW", self.close)

    # -- geometry ---------------------------------------------------------------
    def _ui_key(self):
        return type(self).__name__

    def _saved_geometry(self, default_size, master):
        geo = _read_json(UI_FILE, {}).get(self._ui_key())
        m = re.match(r"^(\d+)x(\d+)([+-]-?\d+[+-]-?\d+)$", geo) if isinstance(geo, str) else None
        if m:  # never restore smaller than the current minimum size
            w, h = max(int(m.group(1)), self._min_w), max(int(m.group(2)), self._min_h)
            return f"{w}x{h}{m.group(3)}"
        w, h = default_size
        try:
            top = master.winfo_toplevel()
            x, y = top.winfo_rootx() + 30, top.winfo_rooty() + 30
        except Exception:
            x, y = 160, 160
        return f"{w}x{h}+{x}+{y}"

    def _save_geometry(self):
        try:
            data = _read_json(UI_FILE, {})
            data[self._ui_key()] = self.geometry()
            _write_json(UI_FILE, data)
        except Exception:
            pass

    def close(self):
        self._save_geometry()
        self.destroy()

    def _redraw_bg(self, event=None):
        if event is not None and event.widget is not self:
            return
        w, h = self.winfo_width(), self.winfo_height()
        self._bg.delete("all")
        self._bg.create_polygon(_rrect_points(1, 1, w - 1, h - 1, PANEL_RADIUS), smooth=True,
                                fill=PANEL_BG, outline=PANEL_BORDER, width=1.4)

    def _move_start(self, e):
        self._mx, self._my = e.x_root - self.winfo_x(), e.y_root - self.winfo_y()

    def _move(self, e):
        self.geometry(f"+{e.x_root - self._mx}+{e.y_root - self._my}")

    def _resize_start(self, e):
        self._rx, self._ry = e.x_root, e.y_root
        self._rw, self._rh = self.winfo_width(), self.winfo_height()

    def _resize(self, e):
        w = max(self._min_w, self._rw + e.x_root - self._rx)
        h = max(self._min_h, self._rh + e.y_root - self._ry)
        self.geometry(f"{w}x{h}")


class DarkDropdown(tk.Menubutton):
    """Dark replacement for ttk.Combobox (which ignores colours on Windows). get()/set() like a Combobox."""

    def __init__(self, master, values, width, on_select):
        self._var = tk.StringVar(master, "")
        super().__init__(
            master, textvariable=self._var, width=width, anchor="w", relief="flat",
            bg="#162838", fg="#eceff1", activebackground="#1f3b52", activeforeground="#ffffff",
            disabledforeground="#3e5568", font=("Consolas", 9), padx=6, pady=1,
            indicatoron=True, cursor="hand2", highlightthickness=0,
        )
        menu = tk.Menu(self, tearoff=0, bg="#0f1923", fg="#cfd8dc", activebackground="#1e3a5f",
                       activeforeground="#ffffff", font=("Consolas", 9), bd=0, relief="flat")
        for value in values:
            menu.add_command(label=value or "(none)", command=lambda v=value: self._pick(v))
        self.configure(menu=menu)
        self._on_select = on_select

    def _pick(self, value):
        self._var.set(value)
        self._on_select()

    def get(self):
        return self._var.get()

    def set(self, value):
        self._var.set(value)


class RoomTrackerWindow(PanelWindow):
    """Floating dark-themed window displaying per-room damage, clear times, and enemy counts."""

    def __init__(self, master):
        super().__init__(master, "Abyssal Room Tracker", (620, 560), (520, 400))
        top_bar = self.bar

        tk.Button(
            top_bar, text="Reset Run", command=self._reset_run,
            bg="#2b1414", fg="#ff8a80", activebackground="#4a1c1c",
            font=("Consolas", 8, "bold"), relief="flat", padx=8, pady=2, cursor="hand2"
        ).pack(side="right", padx=(4, 0))

        tk.Button(
            top_bar, text="History", command=self._open_history,
            bg="#162838", fg="#90caf9", activebackground="#1f3b52",
            font=("Consolas", 8, "bold"), relief="flat", padx=8, pady=2, cursor="hand2"
        ).pack(side="right", padx=(4, 0))

        tk.Button(
            top_bar, text="Lock Room", command=self._force_finish_room,
            bg="#162838", fg="#80cbc4", activebackground="#1f3b52",
            font=("Consolas", 8, "bold"), relief="flat", padx=8, pady=2, cursor="hand2"
        ).pack(side="right")

        self._build_today_section()

        # Scrollable text display (live rooms of the current run)
        body_frame = tk.Frame(self.body, bg=PANEL_BG, padx=4, pady=2)
        body_frame.pack(fill="both", expand=True)

        self.text = tk.Text(
            body_frame, bg=PANEL_BG, fg="#cfd8dc",
            font=("Consolas", 9), relief="flat", wrap="word", highlightthickness=0,
            state="disabled", padx=4, pady=4
        )
        scrollbar = tk.Scrollbar(body_frame, command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        # Text color tags
        self.text.tag_configure("room_hdr", foreground="#64b5f6", font=("Consolas", 10, "bold"))
        self.text.tag_configure("active_hdr", foreground="#81c784", font=("Consolas", 10, "bold"))
        self.text.tag_configure("stat", foreground="#eceff1", font=("Consolas", 9, "bold"))
        self.text.tag_configure("enemy", foreground="#ffd54f", font=("Consolas", 9))
        self.text.tag_configure("ff", foreground="#ef9a9a", font=("Consolas", 8))
        self.text.tag_configure("muted", foreground="#607d8b", font=("Consolas", 9))
        self.text.tag_configure("notice", foreground="#80cbc4", font=("Consolas", 9, "bold"))

        self._refresh_loop()

    # ---------------------------------------------------------------- today's runs

    def _build_today_section(self):
        """'Today's runs' list pinned to the bottom: pick a run, set weather and tier."""
        self._today_runs = []
        self._today_key = None
        self._today_loading = False

        sec = tk.Frame(self.body, bg=PANEL_BG, padx=4, pady=4)
        sec.pack(side="bottom", fill="x")
        tk.Frame(sec, bg=PANEL_BORDER, height=1).pack(fill="x", pady=(0, 6))

        hdr = tk.Frame(sec, bg=PANEL_BG)
        hdr.pack(fill="x")
        tk.Label(hdr, text="TODAY'S RUNS", bg=PANEL_BG, fg="#90caf9",
                 font=("Consolas", 9, "bold")).pack(side="left")
        tk.Label(hdr, text="   (? = weather/tier not set)", bg=PANEL_BG, fg="#607d8b",
                 font=("Consolas", 8)).pack(side="left")
        self.today_count = tk.Label(hdr, text="", bg=PANEL_BG, fg="#80cbc4", font=("Consolas", 8, "bold"))
        self.today_count.pack(side="right")

        lst = tk.Frame(sec, bg=PANEL_BG)
        lst.pack(fill="x", pady=(4, 4))
        self.today_list = tk.Listbox(
            lst, height=5, bg="#101820", fg="#cfd8dc",
            selectbackground="#1e3a5f", selectforeground="#ffffff",
            activestyle="none", relief="flat", highlightthickness=0,
            font=("Consolas", 9), exportselection=False,
        )
        sb = tk.Scrollbar(lst, command=self.today_list.yview)
        self.today_list.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.today_list.pack(side="left", fill="x", expand=True)
        self.today_list.bind("<<ListboxSelect>>", lambda _e: self._today_selected())

        tags = tk.Frame(sec, bg=PANEL_BG)
        tags.pack(fill="x")
        tk.Label(tags, text="Weather", bg=PANEL_BG, fg="#90caf9", font=("Consolas", 9)).pack(side="left")
        self.today_weather = DarkDropdown(tags, [""] + WEATHERS, 11, self._today_save)
        self.today_weather.pack(side="left", padx=(6, 16))
        tk.Label(tags, text="Tier", bg=PANEL_BG, fg="#90caf9", font=("Consolas", 9)).pack(side="left")
        self.today_tier = DarkDropdown(tags, [""] + TIERS, 3, self._today_save)
        self.today_tier.pack(side="left", padx=(6, 12))
        tk.Label(tags, text="Saved on select.", bg=PANEL_BG, fg="#607d8b",
                 font=("Consolas", 8)).pack(side="left")
        self._today_set_tags(None)

    def _today_selected_run(self):
        sel = self.today_list.curselection()
        if not sel or sel[0] >= len(self._today_runs):
            return None
        return self._today_runs[sel[0]]

    def _today_refresh(self, force=False, prefer_id=None):
        """Rebuild the list when the saved runs (or the date) change."""
        runs = load_runs_cached()
        today = datetime.now().strftime("%Y-%m-%d")
        key = (_runs_cache["key"], today)
        if key == self._today_key and not force:
            return
        self._today_key = key
        prev = self._today_selected_run()
        prefer_id = prefer_id or (prev.get("id") if prev else None)

        self._today_runs = list(runs_by_date(runs).get(today, []))
        untagged = sum(1 for r in self._today_runs if not is_tagged(r))
        n = len(self._today_runs)
        rate = cycle_label(self._today_runs)
        self.today_count.configure(
            text=f"{n} run{'s' if n != 1 else ''}" + (f", {untagged} untagged" if untagged else "")
            + (f"   {rate}" if rate else ""))

        self.today_list.delete(0, "end")
        if not self._today_runs:
            self.today_list.insert("end", "  No runs finished today yet. A run is added when room 3 locks.")
            self.today_list.itemconfigure(0, fg="#607d8b", selectbackground="#101820")
            self._today_set_tags(None)
            return
        for run in self._today_runs:
            self.today_list.insert("end", run_summary_line(run))
        idx = next((i for i, r in enumerate(self._today_runs) if r.get("id") == prefer_id), None)
        if idx is None:  # nothing chosen yet: start on the newest untagged run
            idx = next((i for i, r in enumerate(self._today_runs) if not is_tagged(r)), 0)
        self._today_select(idx)

    def _today_select(self, idx):
        self.today_list.selection_clear(0, "end")
        self.today_list.selection_set(idx)
        self.today_list.see(idx)
        self._today_selected()

    def _today_selected(self):
        self._today_set_tags(self._today_selected_run())

    def _today_set_tags(self, run):
        state = "normal" if run else "disabled"
        self.today_weather.configure(state=state)
        self.today_tier.configure(state=state)
        self.today_weather.set((run or {}).get("weather") or "")
        self.today_tier.set((run or {}).get("tier") or "")

    def _today_save(self):
        run = self._today_selected_run()
        if not run:
            return
        updated = update_run_tags(run["id"], weather=self.today_weather.get(), tier=self.today_tier.get())
        if not updated:
            return
        self._today_refresh(force=True, prefer_id=updated["id"])
        if not is_tagged(updated):
            return
        # Both set: jump to the next run still missing weather/tier (wrapping around).
        idx = next((i for i, r in enumerate(self._today_runs) if r.get("id") == updated["id"]), 0)
        n = len(self._today_runs)
        for step in range(1, n):
            j = (idx + step) % n
            if not is_tagged(self._today_runs[j]):
                self._today_select(j)
                return

    def _open_history(self):
        if getattr(self, "_history_win", None) and self._history_win.winfo_exists():
            self._history_win.lift()
            return
        self._history_win = RunHistoryWindow(self)

    def _reset_run(self):
        GLOBAL_ROOM_TRACKER.reset()
        self.refresh_view()

    def _force_finish_room(self):
        GLOBAL_ROOM_TRACKER.finalize_room()
        self.refresh_view()

    def _render_room_block(self, r: dict, is_active: bool):
        if is_active:
            dur = max(1.0, time.monotonic() - r["start_mono"])
            hdr = f"▶ ROOM {r['room_num']}  [IN COMBAT — {dur:.0f}s]\n"
            tag = "active_hdr"
        else:
            dur = r.get("duration_sec", 1.0)
            hdr = f"■ ROOM {r['room_num']}  [CLEARED in {dur:.1f}s]\n"
            tag = "room_hdr"

        tot_dmg = r.get("total_enemy_dmg", 0.0)
        ff_dmg = r.get("friendly_fire_dmg", 0.0)
        eff_dps = tot_dmg / max(1.0, dur)

        self.text.insert("end", hdr, tag)
        self.text.insert(
            "end",
            f"   Damage to Clear: {tot_dmg:,.0f}   |   Fleet DPS: {eff_dps:,.1f}\n",
            "stat"
        )
        if ff_dmg > 0:
            self.text.insert("end", f"   Friendly Vorton Splash: {ff_dmg:,.0f}\n", "ff")

        for enemy in snapshot_room(r)["enemies"]:
            self.text.insert(
                "end",
                f"     • {enemy['count']}x {enemy['name']:<26} ({enemy['dmg']:,.0f} dmg)\n",
                "enemy"
            )
        self.text.insert("end", "\n")

    def refresh_view(self):
        GLOBAL_ROOM_TRACKER.check_idle()
        rooms, active = GLOBAL_ROOM_TRACKER.view()

        self.text.configure(state="normal")
        self.text.delete("1.0", "end")

        if not (rooms or active):
            self.text.insert(
                "end",
                "Waiting for combat...\n\n"
                "• Engage rats in Room 1 to start tracking automatically.\n"
                f"• Each room locks {GLOBAL_ROOM_TRACKER.ROOM_IDLE_TIMEOUT:.0f}s after the last rat dies (or click 'Lock Room').\n"
                "• A run is saved to Today's runs (below) when room 3 locks.\n"
                "• Enemy counts use Vorton multi-arcs + simultaneous enemy volleys.",
                "muted"
            )
        else:
            if active:
                self._render_room_block(active, is_active=True)

            for r in reversed(rooms):
                self._render_room_block(r, is_active=False)

            # Run total summary footer if 2+ rooms exist
            all_rooms = list(rooms)
            if active:
                all_rooms.append(active)
            if len(all_rooms) >= 2:
                run_dmg = sum(x.get("total_enemy_dmg", 0.0) for x in all_rooms)
                self.text.insert("end", "──────────────────────────────────────────\n", "muted")
                self.text.insert("end", f"RUN TOTAL ({len(all_rooms)} Rooms): {run_dmg:,.0f} enemy dmg\n", "stat")

        self.text.configure(state="disabled")

    def _refresh_loop(self):
        if self.winfo_exists():
            self.refresh_view()
            self._today_refresh()
            self.after(500, self._refresh_loop)


class RunHistoryWindow(PanelWindow):
    """Day-by-day history of saved 3-room runs: tag weather/tier, day summary, per-tier stats."""

    POLL_MS = 2000

    def __init__(self, master):
        super().__init__(master, "Abyssal Run History", (760, 600), (660, 460))

        self._dates = []
        self._grouped = {}
        self._day_runs = []
        self._loading = False
        self._stats_mode = False
        self._cache_key = None

        self.stats_btn = tk.Button(
            self.bar, text="Tier/Weather Stats", command=self._toggle_stats,
            bg="#162838", fg="#90caf9", activebackground="#1f3b52",
            font=("Consolas", 8, "bold"), relief="flat", padx=8, pady=2, cursor="hand2"
        )
        self.stats_btn.pack(side="right")

        lists = tk.Frame(self.body, bg=PANEL_BG, padx=8, pady=6)
        lists.pack(fill="x")

        date_col = tk.Frame(lists, bg=PANEL_BG)
        date_col.pack(side="left", fill="y", padx=(0, 8))
        tk.Label(date_col, text="DAY", bg=PANEL_BG, fg="#607d8b", font=("Consolas", 8, "bold")).pack(anchor="w")
        self.date_list = tk.Listbox(
            date_col, width=20, height=8, bg="#101820", fg="#cfd8dc",
            selectbackground="#1e3a5f", selectforeground="#ffffff",
            activestyle="none", relief="flat", highlightthickness=0,
            font=("Consolas", 9), exportselection=False,
        )
        self.date_list.pack(fill="y")
        self.date_list.bind("<<ListboxSelect>>", lambda _e: self._show_date())

        run_col = tk.Frame(lists, bg=PANEL_BG)
        run_col.pack(side="left", fill="both", expand=True)
        tk.Label(
            run_col, text="RUNS   (? = weather/tier not set)",
            bg=PANEL_BG, fg="#607d8b", font=("Consolas", 8, "bold")
        ).pack(anchor="w")
        self.run_list = tk.Listbox(
            run_col, height=8, bg="#101820", fg="#cfd8dc",
            selectbackground="#1e3a5f", selectforeground="#ffffff",
            activestyle="none", relief="flat", highlightthickness=0,
            font=("Consolas", 9), exportselection=False,
        )
        self.run_list.pack(fill="both", expand=True)
        self.run_list.bind("<<ListboxSelect>>", lambda _e: self._show_run())

        tag_row = tk.Frame(self.body, bg=PANEL_BG, padx=8, pady=6)
        tag_row.pack(fill="x")
        tk.Label(tag_row, text="Weather", bg=PANEL_BG, fg="#90caf9", font=("Consolas", 9)).pack(side="left")
        self.weather_box = DarkDropdown(tag_row, [""] + WEATHERS, 11, self._save_tags)
        self.weather_box.pack(side="left", padx=(6, 16))
        tk.Label(tag_row, text="Tier", bg=PANEL_BG, fg="#90caf9", font=("Consolas", 9)).pack(side="left")
        self.tier_box = DarkDropdown(tag_row, [""] + TIERS, 3, self._save_tags)
        self.tier_box.pack(side="left", padx=(6, 16))
        tk.Label(
            tag_row, text="Saved on select. Jumps to the next untagged run.",
            bg=PANEL_BG, fg="#607d8b", font=("Consolas", 8)
        ).pack(side="left")

        body = tk.Frame(self.body, bg=PANEL_BG, padx=8, pady=6)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body, bg=PANEL_BG, fg="#cfd8dc",
            font=("Consolas", 9), relief="flat", wrap="none", highlightthickness=0,
            state="disabled", padx=4, pady=4,
        )
        scrollbar = tk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("title", foreground="#90caf9", font=("Consolas", 10, "bold"))
        self.text.tag_configure("room_hdr", foreground="#64b5f6", font=("Consolas", 10, "bold"))
        self.text.tag_configure("stat", foreground="#eceff1", font=("Consolas", 9, "bold"))
        self.text.tag_configure("char", foreground="#80cbc4", font=("Consolas", 9))
        self.text.tag_configure("enemy", foreground="#ffd54f", font=("Consolas", 9))
        self.text.tag_configure("ff", foreground="#ef9a9a", font=("Consolas", 8))
        self.text.tag_configure("muted", foreground="#607d8b", font=("Consolas", 9))

        self._reload()
        self.after(self.POLL_MS, self._poll)

    # ---------------------------------------------------------------- data

    def _poll(self):
        if not self.winfo_exists():
            return
        load_runs_cached()
        if _runs_cache["key"] != self._cache_key:
            self._reload(keep_selection=True)
        self.after(self.POLL_MS, self._poll)

    def _selected_run(self):
        sel = self.run_list.curselection()
        if not sel or sel[0] >= len(self._day_runs):
            return None
        return self._day_runs[sel[0]]

    def _selected_day(self):
        sel = self.date_list.curselection()
        return self._dates[sel[0]] if sel and sel[0] < len(self._dates) else None

    def _reload(self, keep_selection=False):
        prev_day = self._selected_day() if keep_selection else None
        prev_run = self._selected_run() if keep_selection else None
        runs = load_runs_cached()
        self._cache_key = _runs_cache["key"]
        self._all_runs = list(runs)
        self._grouped = runs_by_date(self._all_runs)
        self._dates = sorted(self._grouped, reverse=True)

        self.date_list.delete(0, "end")
        if not self._dates:
            self._day_runs = []
            self.run_list.delete(0, "end")
            self._set_tags(None)
            self._render()
            return
        for day in self._dates:
            day_runs = self._grouped[day]
            flag = " ?" if any(not is_tagged(r) for r in day_runs) else ""
            self.date_list.insert("end", f"{day}  ({len(day_runs)}){flag}")

        today = datetime.now().strftime("%Y-%m-%d")
        target = prev_day if prev_day in self._dates else (today if today in self._dates else self._dates[0])
        idx = self._dates.index(target)
        self.date_list.selection_set(idx)
        self.date_list.see(idx)
        stats_mode = self._stats_mode
        self._show_date(prefer_run_id=prev_run.get("id") if prev_run else None)
        if stats_mode and not self._stats_mode:  # a background reload shouldn't leave the stats view
            self._toggle_stats()

    def _show_date(self, prefer_run_id=None):
        day = self._selected_day()
        if day is None:
            return
        self._day_runs = list(self._grouped.get(day, []))
        self.run_list.delete(0, "end")
        for run in self._day_runs:
            self.run_list.insert("end", run_summary_line(run))
        if not self._day_runs:
            self._set_tags(None)
            self._render()
            return
        idx = next((i for i, r in enumerate(self._day_runs) if r.get("id") == prefer_run_id), None)
        if idx is None:
            idx = next((i for i, r in enumerate(self._day_runs) if not is_tagged(r)), 0)
        self._select_run(idx)

    def _select_run(self, idx):
        self.run_list.selection_clear(0, "end")
        self.run_list.selection_set(idx)
        self.run_list.see(idx)
        self._show_run()

    def _show_run(self):
        self._stats_mode = False
        self.stats_btn.configure(text="Tier/Weather Stats")
        self._set_tags(self._selected_run())
        self._render()

    def _toggle_stats(self):
        self._stats_mode = not self._stats_mode
        self.stats_btn.configure(text="Back to Run" if self._stats_mode else "Tier/Weather Stats")
        self._render()

    def _set_tags(self, run):
        self._loading = True
        try:
            if run is None:
                self.weather_box.set("")
                self.tier_box.set("")
                self.weather_box.configure(state="disabled")
                self.tier_box.configure(state="disabled")
                return
            self.weather_box.configure(state="normal")
            self.tier_box.configure(state="normal")
            self.weather_box.set(run.get("weather") or "")
            self.tier_box.set(run.get("tier") or "")
        finally:
            self._loading = False

    def _save_tags(self):
        if self._loading:
            return
        run = self._selected_run()
        if not run:
            return
        updated = update_run_tags(run["id"], weather=self.weather_box.get(), tier=self.tier_box.get())
        if not updated:
            return
        self._reload(keep_selection=True)
        if not is_tagged(updated):
            return
        # Both set: move on to the next untagged run of this day (wrapping around).
        idx = next((i for i, r in enumerate(self._day_runs) if r.get("id") == updated["id"]), 0)
        n = len(self._day_runs)
        for step in range(1, n):
            j = (idx + step) % n
            if not is_tagged(self._day_runs[j]):
                self._select_run(j)
                return

    # ---------------------------------------------------------------- rendering

    def _render(self):
        if self._stats_mode:
            parts = self._stats_parts()
        elif not self._dates:
            parts = [("No saved runs yet.\n\nA run is saved when the third room locks.", "muted")]
        else:
            parts = self._day_summary_parts()
            run = self._selected_run()
            if run:
                parts += self._run_parts(run)
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for text, tag in parts:
            self.text.insert("end", text, tag)
        self.text.configure(state="disabled")

    def _day_summary_parts(self):
        day = self._selected_day()
        if not day:
            return []
        s = day_summary(self._day_runs)
        untagged = f"   ({s['untagged']} untagged)" if s["untagged"] else ""
        return [
            (f"DAY {day}  —  {s['count']} run{'s' if s['count'] != 1 else ''}{untagged}\n", "title"),
            (
                f"   Avg run {fmt_duration(s['avg_sec'])}   Fastest {fmt_duration(s['fastest_sec'])}   "
                f"Slowest {fmt_duration(s['slowest_sec'])}   Combat total {fmt_duration(s['combat_sec'])}\n",
                "stat",
            ),
            (f"   Damage {s['dmg']:,.0f}   Avg fleet DPS {s['dps']:,.0f}\n", "stat"),
            *([(f"   {cycle_label(self._day_runs)}\n", "stat")] if cycle_label(self._day_runs) else []),
            ("──────────────────────────────────────────────────────────────\n\n", "muted"),
        ]

    @staticmethod
    def _char_lines(by_char, total, indent):
        lines = []
        for char, dmg in sorted(by_char.items(), key=lambda kv: kv[1], reverse=True):
            share = (dmg / total * 100) if total > 0 else 0.0
            lines.append((f"{indent}{char:<24} {dmg:>12,.0f}  {share:5.1f}%\n", "char"))
        return lines

    def _run_parts(self, run):
        t = run_totals(run)
        tag = run_tag_label(run) or "weather/tier not set"
        elapsed = f"   Run time {fmt_duration(t['elapsed_sec'])}" if t["elapsed_sec"] is not None else ""
        undock = str(run.get("undock_at") or "")[11:19]
        if undock:
            elapsed += f"   Undocked {undock}"
        parts = [
            (f"RUN {run.get('ended_at', '')}   {tag}\n", "title"),
            (
                f"   Damage {t['dmg']:,.0f}   Combat {fmt_duration(t['combat_sec'])}{elapsed}   "
                f"Fleet DPS {t['dps']:,.0f}\n",
                "stat",
            ),
        ]
        if t["dmg_by_char"]:
            parts.append(("   Damage by character:\n", "muted"))
            parts += self._char_lines(t["dmg_by_char"], t["dmg"], "     ")
        parts.append(("\n", "muted"))

        for room in run.get("rooms") or []:
            dur = float(room.get("duration_sec", 0.0))
            dmg = float(room.get("total_enemy_dmg", 0.0))
            ff = float(room.get("friendly_fire_dmg", 0.0))
            parts.append((f"■ ROOM {room.get('room_num', '?')}  [CLEARED in {dur:.1f}s]\n", "room_hdr"))
            parts.append((
                f"   Damage to Clear: {dmg:,.0f}   |   Fleet DPS: {dmg / max(1.0, dur):,.1f}\n",
                "stat",
            ))
            if ff > 0:
                parts.append((f"   Friendly Vorton Splash: {ff:,.0f}\n", "ff"))
            parts += self._char_lines(room.get("dmg_by_char") or {}, dmg, "   ")
            for enemy in room.get("enemies") or []:
                parts.append((
                    f"     • {enemy.get('count', 1)}x {enemy.get('name', ''):<26} ({float(enemy.get('dmg', 0)):,.0f} dmg)\n",
                    "enemy",
                ))
            parts.append(("\n", "muted"))
        return parts

    def _stats_parts(self):
        rows = tier_weather_stats(self._all_runs if self._dates else [])
        if not rows:
            return [("No saved runs yet.", "muted")]
        parts = [
            ("ALL DAYS — BY TIER / WEATHER\n\n", "title"),
            (f"   {'Filament':<18} {'Runs':>5} {'Avg time':>10} {'Best':>10} {'Fleet DPS':>11}\n", "muted"),
        ]
        for row in rows:
            parts.append((
                f"   {row['label']:<18} {row['count']:>5} {fmt_duration(row['avg_sec']):>10} "
                f"{fmt_duration(row['best_sec']):>10} {row['dps']:>11,.0f}\n",
                "muted" if row["label"] == "Untagged" else "stat",
            ))
        parts.append(("\nTimes are combat time across the 3 rooms.\n", "muted"))
        return parts

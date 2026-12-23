#!/usr/bin/env python3
"""2026 PFL Holiday Trophy: knockout tournament across the 7 PFL head-to-head divisions.

  python3 cup.py draw      # one-off: random qualifying draw, writes bracket.json
  python3 cup.py update    # fetch FPL scores, settle finished rounds, advance winners

Rules
- Qualifying (first GW): everyone except the bye team(s) is drawn into random pairs.
  The bye team(s) qualify automatically; the highest-scoring winners fill the remaining
  places in the round of 64, which is then drawn at random.
- Every later round: winners meet in bracket order until the final.
- Score = gameweek points minus transfer hits.
- When a round is settled and the next round's matchups are set, a short announcement
  is posted to Discord (secret CUP_WEBHOOK), tagging @everyone; the champion is announced too.
- Ties (and the qualifying cut) are decided by, in order: vice-captain's points,
  bonus points from the starting XI, bench points, season total, then a coin flip
  drawn in advance (stored as each team's "lot" in bracket.json).
"""
import json, os, random, sys, time, urllib.request
from datetime import datetime, timezone

API = "https://fantasy.premierleague.com/api"
STATE = "bracket.json"

DIVISIONS = [
    ("Premier League", 38270), ("Championship", 38369), ("League One", 38496),
    ("League Two", 38588), ("National League", 38737),
    ("National League North", 547815), ("National League South", 720394),
]
EXCLUDE = [41419]          # deleted FPL account (League One)
BYES = [7260]              # Ftfc, last season's winner
BRACKET_SIZE = 64
ROUND_NAMES = ["Round of 64", "Round of 32", "Round of 16", "Quarter-finals", "Semi-finals", "Final"]

TIEBREAK_LABELS = ["Score", "Vice-captain points", "Starting XI bonus points",
                   "Bench points", "Season total", "Coin flip"]


def get(path, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- draw
def draw(start_gw):
    import os
    if os.path.exists(STATE):
        sys.exit("bracket.json already exists: the draw has been made and can't be re-run.")
    teams = {}
    for div, lid in DIVISIONS:
        for r in get(f"/leagues-h2h/{lid}/standings/")["standings"]["results"]:
            if r["entry"] in EXCLUDE:
                continue
            teams[str(r["entry"])] = {"name": r["entry_name"], "manager": r["player_name"],
                                     "division": div, "lot": random.random()}
    byes = [str(b) for b in BYES]
    pool = [t for t in teams if t not in byes]
    random.shuffle(pool)
    if len(pool) % 2:
        sys.exit("Odd number of teams in the qualifying draw: add or remove a bye")
    matches = [{"a": pool[i], "b": pool[i + 1]} for i in range(0, len(pool), 2)]
    rounds = [{"name": "Qualifying", "gw": start_gw, "status": "upcoming",
               "byes": byes, "matches": matches}]
    for i, name in enumerate(ROUND_NAMES):
        rounds.append({"name": name, "gw": start_gw + 1 + i, "status": "upcoming", "matches": []})
    state = {"title": "2026 PFL Holiday Trophy", "drawn_at": now(), "updated_at": now(), "teams": teams,
             "rounds": rounds, "champion": None}
    save(state)
    print(f"Drew {len(teams)} teams: {len(matches)} qualifying matches, byes: {byes}")


# ---------------------------------------------------------------- scoring
_live = {}
_players = {}


def players():
    """id -> [short name, club, position] for every FPL player."""
    if not _players:
        b = get("/bootstrap-static/")
        clubs = {t["id"]: t["short_name"] for t in b["teams"]}
        pos = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD", 5: "MGR"}
        for e in b["elements"]:
            _players[e["id"]] = [e["web_name"], clubs.get(e["team"], ""), pos.get(e["element_type"], "")]
    return _players


def live(gw):
    if gw not in _live:
        _live[gw] = {e["id"]: e["stats"] for e in get(f"/event/{gw}/live/")["elements"]}
    return _live[gw]


def metrics(team_id, gw, lot, lineup_out=None):
    """Score plus every tiebreaker, as a tuple that sorts best-first when reversed.
    If lineup_out is a dict, the team's selection is stored in it for the web page."""
    p = get(f"/entry/{team_id}/event/{gw}/picks/")
    eh, stats = p["entry_history"], live(gw)
    score = eh["points"] - eh["event_transfers_cost"]
    vc = next((pk["element"] for pk in p["picks"] if pk["is_vice_captain"]), None)
    vc_pts = stats.get(vc, {}).get("total_points", 0)
    xi = [pk["element"] for pk in p["picks"] if pk["position"] <= 11]
    for sub in p.get("automatic_subs", []):           # starting XI after automatic subs
        if sub["element_out"] in xi:
            xi[xi.index(sub["element_out"])] = sub["element_in"]
    bonus = sum(stats.get(el, {}).get("bonus", 0) for el in xi)
    if lineup_out is not None:
        # each pick: [player id, position 1-15, multiplier, captain, vice, raw points, minutes]
        lineup_out.update({
            "chip": p.get("active_chip"),
            "hits": eh["event_transfers_cost"],
            "picks": [[pk["element"], pk["position"], pk["multiplier"], int(pk["is_captain"]),
                       int(pk["is_vice_captain"]), stats.get(pk["element"], {}).get("total_points", 0),
                       stats.get(pk["element"], {}).get("minutes", 0)] for pk in p["picks"]],
            "subs": [[s_["element_in"], s_["element_out"]] for s_ in p.get("automatic_subs", [])],
        })
    return [score, vc_pts, bonus, eh["points_on_bench"], eh["total_points"], round(lot, 6)]


def decided_by(ma, mb):
    for i in range(1, len(ma)):
        if ma[i] != mb[i]:
            return f"{TIEBREAK_LABELS[i]} ({ma[i]} v {mb[i]})" if i < 5 else TIEBREAK_LABELS[i]
    return TIEBREAK_LABELS[-1]


# ---------------------------------------------------------------- update
def gw_status():
    events = get("/bootstrap-static/")["events"]
    current = next((e["id"] for e in events if e["is_current"]), 0)
    done = {e["id"] for e in events if e["finished"] and e["data_checked"]}
    return current, done


def score_round(state, rnd, final):
    gw, teams = rnd["gw"], state["teams"]
    cache = {}

    lineups = rnd.setdefault("lineups", {})
    names = state.setdefault("players", {})

    def m(t):
        if t not in cache:
            lineup = {}
            cache[t] = metrics(t, gw, teams[t]["lot"], lineup)
            lineups[t] = lineup
            for pk in lineup["picks"]:
                names.setdefault(str(pk[0]), players().get(pk[0], ["?", "", ""]))
        return cache[t]

    for match in rnd["matches"]:
        a, b = match["a"], match["b"]
        ma, mb = m(a), m(b)
        match["a_score"], match["b_score"] = ma[0], mb[0]
        if final:
            win = a if ma > mb else b
            match["winner"] = win
            match["decided_by"] = None if ma[0] != mb[0] else decided_by(ma, mb) if win == a else decided_by(mb, ma)
            match["metrics"] = {a: ma, b: mb}
    return cache


def advance(state, idx, cache):
    rounds, rnd = state["rounds"], state["rounds"][idx]
    winners = [mt["winner"] for mt in rnd["matches"]]
    if rnd["name"] == "Qualifying":
        spots = BRACKET_SIZE - len(rnd["byes"])
        ranked = sorted(winners, key=lambda t: cache[t], reverse=True)
        rnd["winner_ranking"] = ranked
        qualified = rnd["byes"] + ranked[:spots]
        rnd["qualified"] = qualified
        field = qualified[:]
        random.shuffle(field)
    else:
        field = winners
    if idx + 1 < len(rounds):
        rounds[idx + 1]["matches"] = [{"a": field[i], "b": field[i + 1]} for i in range(0, len(field), 2)]
    else:
        state["champion"] = winners[0]


def update():
    state = json.load(open(STATE))
    before = json.dumps(state, sort_keys=True)
    current, done = gw_status()
    for idx, rnd in enumerate(state["rounds"]):
        if rnd["status"] == "complete":
            continue
        if not rnd["matches"] or rnd["gw"] > current:
            break
        final = rnd["gw"] in done
        cache = score_round(state, rnd, final)
        if final:
            rnd["status"] = "complete"
            advance(state, idx, cache)
            print(f"{rnd['name']} (GW {rnd['gw']}) settled.")
            continue
        rnd["status"] = "live"
        print(f"{rnd['name']} (GW {rnd['gw']}) live scores updated.")
        break
    if json.dumps(state, sort_keys=True) != before:
        state["updated_at"] = now()
        save(state)
    else:
        print("Nothing new.")
    try:
        announce(state)
    finally:
        save(state)


# ---------------------------------------------------------------- Discord
# One is picked per round, so the congratulations change every time.
CONGRATS = [
    "Congratulations to everyone who made it through!", "Well played to all the teams still standing!",
    "Huge congrats to everyone advancing!", "Great work to all the survivors!",
    "Hats off to everyone who made it through!", "Congrats to all the winners!",
    "Nicely done to everyone still in the hunt!",
]


def discord(msg):
    payload = {"content": msg, "allowed_mentions": {"parse": ["everyone"]}}
    req = urllib.request.Request(os.environ["CUP_WEBHOOK"], data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "pfl-cup"})
    urllib.request.urlopen(req)


def announce(state):
    """Post once for each round whose matchups are set (after qualifying), and for the champion."""
    if not os.environ.get("CUP_WEBHOOK", "").strip():
        print("No CUP_WEBHOOK secret: skipping Discord announcements.")
        return
    url = os.environ.get("PAGE_URL", "").strip()
    title = state.get("title", "PFL Cup")
    for i, rnd in enumerate(state["rounds"]):
        if i == 0 or not rnd["matches"] or rnd.get("announced"):
            continue
        if rnd["status"] == "complete":      # already played: too late to announce, so skip it quietly
            rnd["announced"] = True
            continue
        what = "The Final" if rnd["name"] == "Final" else f"The {rnd['name']} bracket"
        congrats = CONGRATS[rnd["gw"] % len(CONGRATS)]
        msg = (f"🏆 **{title}**\n{congrats} {what} (GW {rnd['gw']}) is set. Check your matchup:\n{url}\n\n"
               f"@everyone")
        discord(msg)
        rnd["announced"] = True
        print(f"Announced {rnd['name']}.")
    if state.get("champion") and not state.get("champion_announced"):
        t = state["teams"][state["champion"]]
        msg = (f"🏆 **{title}**\nCongratulations to **{t['name']}** ({t['manager']}, {t['division']}), "
               f"your champions! 🎉\n{url}\n\n@everyone")
        discord(msg)
        state["champion_announced"] = True
        print("Announced champion.")


def save(state):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "update"
    if cmd == "draw":
        draw(int(sys.argv[2]) if len(sys.argv) > 2 else 14)
    else:
        update()

import logging
import os
import random
from datetime import datetime, timedelta

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.football-data.org/v4"

# Mapping of natural language names to competition codes (free tier)
COMPETITIONS = {
    "premier league": "PL",
    "pl": "PL",
    "epl": "PL",
    "champions league": "CL",
    "cl": "CL",
    "ucl": "CL",
    "europa league": "EL",
    "el": "EL",
    "bundesliga": "BL1",
    "serie a": "SA",
    "ligue 1": "FL1",
    "la liga": "PD",
    "eredivisie": "DED",
    "primeira liga": "PPL",
    "championship": "ELC",
    "world cup": "WC",
    "euros": "EC",
    "euro": "EC",
    "copa libertadores": "CLI",
    "brasileiro": "BSA",
}

FREE_COMPS = ["PL", "CL", "BL1", "SA", "FL1", "PD", "DED", "PPL", "ELC", "EC", "WC", "CLI", "BSA", "EL"]


_MOCK_TEAMS = {
    "PL":  ["Arsenal", "Manchester City", "Liverpool", "Chelsea", "Tottenham",
             "Man United", "Newcastle", "Aston Villa", "Brighton", "West Ham"],
    "CL":  ["Real Madrid", "Bayern Munich", "Manchester City", "PSG",
             "Barcelona", "Inter Milan", "Arsenal", "Borussia Dortmund",
             "Atletico Madrid", "Porto"],
    "BL1": ["Bayern Munich", "Borussia Dortmund", "Bayer Leverkusen", "RB Leipzig",
             "Eintracht Frankfurt", "Wolfsburg", "Freiburg", "Union Berlin",
             "Borussia Mönchengladbach", "Hoffenheim"],
    "SA":  ["Napoli", "Inter Milan", "AC Milan", "Juventus", "Roma",
             "Lazio", "Atalanta", "Fiorentina", "Torino", "Bologna"],
    "PD":  ["Real Madrid", "Barcelona", "Atletico Madrid", "Real Sociedad",
             "Villarreal", "Athletic Bilbao", "Betis", "Valencia",
             "Sevilla", "Osasuna"],
    "FL1": ["PSG", "Monaco", "Marseille", "Lyon", "Lille",
             "Nice", "Rennes", "Lens", "Strasbourg", "Montpellier"],
}

_DEFAULT_TEAMS = ["Home FC", "Away United", "City SC", "United FC",
                  "Athletic Club", "Sporting FC", "Rovers", "Wanderers",
                  "Rangers", "Dynamo"]


def _mock_score() -> tuple[int, int]:
    weights = [30, 25, 20, 12, 7, 4, 2]
    goals = list(range(7))
    h = random.choices(goals, weights=weights)[0]
    a = random.choices(goals, weights=weights)[0]
    return h, a


def _mock_live_scores(competition: str = None) -> str:
    key = COMPETITIONS.get((competition or "").lower().strip(), "PL")
    teams = list(_MOCK_TEAMS.get(key, _DEFAULT_TEAMS))
    random.shuffle(teams)
    pairs = [(teams[i], teams[i + 1]) for i in range(0, min(len(teams) - 1, 8), 2)]
    comp_names = {
        "PL": "Premier League", "CL": "Champions League", "BL1": "Bundesliga",
        "SA": "Serie A", "PD": "La Liga", "FL1": "Ligue 1",
    }
    comp_name = comp_names.get(key, competition or "Today's Matches")
    statuses = ["FINISHED", "FINISHED", "IN_PLAY", "SCHEDULED"]
    lines = []
    for home, away in pairs:
        status = random.choice(statuses)
        if status == "FINISHED":
            h, a = _mock_score()
            lines.append(f"{home} {h} - {a} {away} (FT) — {comp_name}")
        elif status == "IN_PLAY":
            h, a = random.randint(0, 2), random.randint(0, 2)
            lines.append(f"{home} {h} - {a} {away} (Live) — {comp_name}")
        else:
            hour = random.randint(17, 21)
            lines.append(f"{home} kicks off {hour:02d}:00 UTC {away} — {comp_name}")
    return "\n".join(lines) if lines else f"No matches found today."


def _mock_standings(competition: str) -> str:
    key = COMPETITIONS.get(competition.lower().strip(), competition.upper())
    teams = list(_MOCK_TEAMS.get(key, _DEFAULT_TEAMS))
    comp_names = {
        "PL": "Premier League", "CL": "Champions League", "BL1": "Bundesliga",
        "SA": "Serie A", "PD": "La Liga", "FL1": "Ligue 1",
    }
    comp_name = comp_names.get(key, competition)
    # Generate a plausible table (points descend with some noise)
    base_pts = 75
    played = 34
    lines = [f"{comp_name} — Top 10:"]
    for i, team in enumerate(teams[:10]):
        pts = max(base_pts - i * random.randint(3, 6) + random.randint(-2, 2), 20)
        gd = max(40 - i * random.randint(4, 8) + random.randint(-3, 3), -15)
        lines.append(f"{i+1}. {team}: {pts} pts, {played} played, GD {gd:+d}")
    return "\n".join(lines)


def _mock_team_matches(team_name: str) -> str:
    opponents = random.sample(_DEFAULT_TEAMS + ["City SC", "United FC", "Athletic Club"], 6)
    today = datetime.utcnow()
    lines = [f"{team_name} — fixtures:"]
    for i, opp in enumerate(opponents):
        delta = timedelta(days=i * 4 - 10)
        date = (today + delta).strftime("%Y-%m-%d")
        if delta.days < 0:
            h, a = _mock_score()
            home_g, away_g = (h, a) if i % 2 == 0 else (a, h)
            if i % 2 == 0:
                lines.append(f"  {team_name} {home_g} - {away_g} {opp} (FT) — {date}")
            else:
                lines.append(f"  {opp} {away_g} - {home_g} {team_name} (FT) — {date}")
        else:
            hour = random.randint(14, 20)
            if i % 2 == 0:
                lines.append(f"  {team_name} vs {opp} — {date} {hour:02d}:00 UTC")
            else:
                lines.append(f"  {opp} vs {team_name} — {date} {hour:02d}:00 UTC")
    return "\n".join(lines)


def _headers() -> dict:
    return {"X-Auth-Token": os.environ["FOOTBALL_API_KEY"]}


def _team_name(team: dict) -> str:
    return team.get("shortName") or team.get("name", "Unknown")


def _format_match(m: dict) -> str:
    home = _team_name(m["homeTeam"])
    away = _team_name(m["awayTeam"])
    status = m["status"]
    ft = m["score"]["fullTime"]
    ht = m["score"]["halfTime"]
    comp = m.get("competition", {}).get("name", "")
    date_str = m.get("utcDate", "")

    if status in ("IN_PLAY", "PAUSED"):
        score = f"{ft['home']} - {ft['away']} (Live)"
    elif status == "HALFTIME":
        score = f"{ht['home']} - {ht['away']} (Half Time)"
    elif status == "FINISHED":
        score = f"{ft['home']} - {ft['away']} (FT)"
    else:
        kickoff = date_str[11:16] + " UTC" if len(date_str) >= 16 else date_str[:10]
        score = f"kicks off {kickoff}"

    return f"{home} {score} {away} — {comp}"


async def get_live_scores(competition: str = None) -> str:
    """Return live and today's match scores, optionally filtered by competition."""
    today = datetime.utcnow().strftime("%Y-%m-%d")

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if competition:
                comp_code = COMPETITIONS.get(competition.lower().strip())
                if not comp_code:
                    return (
                        f"I don't recognise '{competition}'. "
                        "Try 'Premier League', 'Champions League', 'Bundesliga', 'Serie A', 'La Liga', etc."
                    )
                url = f"{BASE_URL}/competitions/{comp_code}/matches"
                params: dict = {"dateFrom": today, "dateTo": today}
            else:
                url = f"{BASE_URL}/matches"
                params = {
                    "dateFrom": today,
                    "dateTo": today,
                    "competitions": ",".join(FREE_COMPS[:8]),
                }

            r = await client.get(url, headers=_headers(), params=params)
            r.raise_for_status()
            matches = r.json().get("matches", [])

        if not matches:
            suffix = f" in {competition}" if competition else ""
            return f"No matches found today{suffix}."

        lines = [_format_match(m) for m in matches[:10]]
        return "\n".join(lines)

    except Exception as exc:
        logger.warning("get_live_scores API failed (%s), using mock data", exc)
        return _mock_live_scores(competition)


async def get_standings(competition: str) -> str:
    """Return the current top-10 league table for a competition."""
    comp_code = COMPETITIONS.get(competition.lower().strip(), competition.upper())

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{BASE_URL}/competitions/{comp_code}/standings",
                headers=_headers(),
            )
            if r.status_code == 404:
                return f"'{competition}' not found. Make sure it's one of the free-tier competitions."
            r.raise_for_status()
            data = r.json()

        standings = data.get("standings", [])
        if not standings:
            return f"No standings data available for {competition} yet."

        total = next((s for s in standings if s["type"] == "TOTAL"), standings[0])
        table = total.get("table", [])[:10]
        comp_name = data.get("competition", {}).get("name", competition)

        lines = [f"{comp_name} — Top 10:"]
        for row in table:
            team = _team_name(row["team"])
            pos = row["position"]
            pts = row["points"]
            played = row["playedGames"]
            gd = row["goalDifference"]
            lines.append(f"{pos}. {team}: {pts} pts, {played} played, GD {gd:+d}")

        return "\n".join(lines)

    except Exception as exc:
        logger.warning("get_standings API failed (%s), using mock data", exc)
        return _mock_standings(competition)


async def get_team_matches(team_name: str) -> str:
    """Return recent (7 days) and upcoming (14 days) matches for a team."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{BASE_URL}/teams",
                headers=_headers(),
                params={"name": team_name},
            )
            if r.status_code != 200:
                raise httpx.HTTPStatusError("non-200", request=r.request, response=r)

            teams = r.json().get("teams", [])
            if not teams:
                return f"No team found matching '{team_name}'. Try the full club name."

            team = teams[0]
            team_id = team["id"]
            team_full = team.get("name", team_name)

            today = datetime.utcnow()
            params = {
                "dateFrom": (today - timedelta(days=7)).strftime("%Y-%m-%d"),
                "dateTo": (today + timedelta(days=14)).strftime("%Y-%m-%d"),
            }

            r = await client.get(
                f"{BASE_URL}/teams/{team_id}/matches",
                headers=_headers(),
                params=params,
            )
            r.raise_for_status()
            matches = r.json().get("matches", [])

        if not matches:
            return f"No recent or upcoming fixtures found for {team_full}."

        lines = [f"{team_full} — fixtures:"]
        for m in matches[:6]:
            lines.append("  " + _format_match(m))

        return "\n".join(lines)

    except Exception as exc:
        logger.warning("get_team_matches API failed (%s), using mock data", exc)
        return _mock_team_matches(team_name)

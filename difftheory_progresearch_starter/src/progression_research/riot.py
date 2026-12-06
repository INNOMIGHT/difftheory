from __future__ import annotations

import os
import time
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

load_dotenv()

PLATFORM_TO_REGION = {
    "NA1": "americas", "BR1": "americas", "LA1": "americas", "LA2": "americas",
    "EUW1": "europe", "EUN1": "europe", "TR1": "europe", "RU": "europe",
    "KR": "asia", "JP1": "asia",
    "OC1": "sea", "PH2": "sea", "SG2": "sea", "TH2": "sea",
    "TW2": "sea", "VN2": "sea",
}


class RiotClient:
    def __init__(self):
        key = os.getenv("RIOT_API_KEY")
        if not key or key == "RGAPI_REPLACE_ME":
            raise RuntimeError("Set a valid RIOT_API_KEY in .env")
        self.http = httpx.Client(
            headers={"X-Riot-Token": key},
            timeout=httpx.Timeout(30.0),
        )
        self.interval = float(os.getenv("RIOT_REQUEST_INTERVAL_SECONDS", "1.5"))
        self.last_request_at = 0.0

    def close(self):
        self.http.close()

    def request(self, host: str, path: str, params: dict | None = None):
        url = f"https://{host.lower()}.api.riotgames.com{path}"
        for attempt in range(6):
            elapsed = time.monotonic() - self.last_request_at
            if elapsed < self.interval:
                time.sleep(self.interval - elapsed)
            try:
                self.last_request_at = time.monotonic()
                response = self.http.get(url, params=params)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt == 5:
                    raise
                time.sleep(min(2 ** attempt, 30))
                continue
            if response.status_code == 429:
                if attempt == 5:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else 10.0
                except ValueError:
                    delay = 10.0
                time.sleep(max(delay, 1.0))
                continue
            if 500 <= response.status_code < 600 and attempt < 5:
                time.sleep(min(2 ** attempt, 30))
                continue
            response.raise_for_status()
            return response.json()
        raise RuntimeError("Riot API retry attempts exhausted")

    def account_by_riot_id(self, region: str, game_name: str, tag_line: str):
        return self.request(
            region,
            f"/riot/account/v1/accounts/by-riot-id/{quote(game_name, safe='')}/{quote(tag_line, safe='')}",
        )

    def ranked_match_ids(self, region: str, puuid: str, start: int = 0, count: int = 100, end_time: int | None = None):
        if not 1 <= count <= 100:
            raise ValueError("Riot match list page count must be 1..100")
        params = {"queue": 420, "start": start, "count": count}
        if end_time is not None:
            params["endTime"] = int(end_time)
        return self.request(
            region, f"/lol/match/v5/matches/by-puuid/{quote(puuid, safe='')}/ids",
            params,
        )

    def match(self, region: str, match_id: str):
        return self.request(region, f"/lol/match/v5/matches/{quote(match_id, safe='')}")

    def ranked_entries(self, platform: str, puuid: str):
        return self.request(
            platform,
            f"/lol/league/v4/entries/by-puuid/{quote(puuid, safe='')}",
        )

    def timeline(self, region: str, match_id: str):
        """Retrieve full Match-V5 timeline; one additional API request."""
        return self.request(region, f"/lol/match/v5/matches/{quote(match_id, safe='')}/timeline")

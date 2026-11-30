from bs4 import BeautifulSoup
from googletrans import Translator

from cron.strapi_api.api_queries import query_get_latest_grand_prixes, mutation_post_feed, \
    mutation_update_config_for_feeds, \
    query_get_config, mutation_post_weather, mutation_update_race_with_weather, mutation_update_weather, \
    query_old_feeds, mutation_delete_feed, query_old_votes, mutation_delete_vote, \
    query_old_vote_counts, mutation_delete_vote_count, query_get_seasons, query_get_grand_prixes_for_year, \
    mutation_post_season, mutation_update_config_for_season, query_get_tracks, mutation_post_grand_prix, \
    mutation_post_race, mutation_update_race_with_time, mutation_update_config_for_gp, \
    mutation_get_latest_past_race_entry, query_race_results_for_race_event, query_season_grid, \
    mutation_post_race_result, query_race_results_all, query_driver_and_team_standings, mutation_update_driver_standing, \
    mutation_update_team_standing, mutation_update_config_for_stats, mutation_update_race_result, \
    mutation_update_config_for_race_result, query_fastest_laps_for_gp, mutation_post_fastest_lap, \
    mutation_update_constructor_standing_moto_gp, query_get_constructor_standing_moto_gp, \
    mutation_create_constructor_standing_moto_gp, mutation_create_driver_standing, \
    query_driver_standings_for_season_grid, query_races_starting_between, query_race_results_for_grand_prix
from cron.utils import *
import requests as _requests


class _TimeoutRequests:
    """requests with a timeout on every call: a call without one can hang a 6 h runner on a half-open
    connection (socket.setdefaulttimeout does not bound requests). Tests patch .post / .get as before."""
    TIMEOUT = 60

    def __getattr__(self, name):
        return getattr(_requests, name)

    def post(self, *a, **k):
        k.setdefault("timeout", self.TIMEOUT)
        return _requests.post(*a, **k)

    def get(self, *a, **k):
        k.setdefault("timeout", self.TIMEOUT)
        return _requests.get(*a, **k)


requests = _TimeoutRequests()
import re
import json
import uuid
from datetime import datetime, timezone

from cron.weather.weather_utils import convert_weather_api_json_to_strapi_json
from loguru import logger

#----------------------------------------------------------------------------------------------------------------
# common code
#----------------------------------------------------------------------------------------------------------------
def get_headers(is_f1_feed: bool) -> dict[str, str]:
    token = get_graphql_token(is_f1_feed)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }
    return headers

def no_cache(query: str) -> str:
    """The Strapi nginx proxy caches identical GraphQL query requests (X-Cache-Status: HIT) and can return
    old data for minutes. A unique leading comment makes the request a cache miss. Mutations are not cached."""
    return f"# {uuid.uuid4().hex}\n{query}"

#----------------------------------------------------------------------------------------------------------------
# Config relate code
#----------------------------------------------------------------------------------------------------------------
def get_config(is_f1_feed: bool) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    response = requests.post(end_point, json={'query': no_cache(query_get_config)}, headers=get_headers(is_f1_feed))
    config_json = response.json()['data']['config']['data']['attributes']
    logger.debug(f"config_json: {config_json}")
    return config_json

def get_config_for_feeds(is_f1_feed: bool) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)

    response = requests.post(end_point, json={'query': no_cache(query_get_config)}, headers=get_headers(is_f1_feed))
    logger.debug(f"get_config_for_feeds response: {response.json()}")
    config_json = response.json()['data']['config']['data']['attributes']['feedJson']
    logger.debug(f"config_json: {config_json}")
    return config_json

def update_config_for_feeds(is_f1_feed, config_json_str) -> None:
    end_point = get_graphql_endpoint(is_f1_feed)

    # Define new values for feedJson
    variables = f"""
    {{
    "input": {{
      "feedJson": {config_json_str}
    }}
  }}
  """
    logger.info(f"update_config_for_feeds config_json_str: {config_json_str}")
    logger.debug(f"update_config_for_feeds variables: {variables}")

    response = requests.post(end_point, json={"query": mutation_update_config_for_feeds, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"update_config_for_feeds response: {response.json()}")

#----------------------------------------------------------------------------------------------------------------
# RSS FEEDs relate code
#----------------------------------------------------------------------------------------------------------------
async def post_feed(is_f1_feed, feed, feed_source):
    logger.info(f"posting feed to strapi: {feed.title}")
    end_point = get_graphql_endpoint(is_f1_feed)

    feed_map = {'title': feed.title}
    summary = process_feed_desc(feed.summary)
    feed_map['description'] = summary
    feed_map['guid'] = feed.id

    # Convert to datetime object
    dt = parse_datetime_string(feed.published)
    # Convert datetime to ISO format string
    json_date = dt.isoformat()
    feed_map['pubDate'] = json_date

    feed_map['source'] = feed_source + ".com"
    feed_map['link'] = feed.link

    # if feed has image urls then get that
    if feed.links:
        type_to_href = {item['type']: item['href'] for item in feed.links if 'type' in item}
        logger.debug(f"type_to_href: {type_to_href}")
        feed_map['imageUrl'] = type_to_href.get('image/jpeg') or type_to_href.get('image/webp') or type_to_href.get('image/png')

    # if feed does not have image url then get it from article
    if not feed_map['imageUrl']:
        primary_image = fetch_primary_image(feed.link)
        if primary_image:
            feed_map['imageUrl'] = primary_image

    # Define new values for feedJson
    variables = {"input": feed_map, "locale": "en"}
    # print(f"------> variables: {variables}")

    # Send the request
    response = requests.post(end_point, json={"query": mutation_post_feed, "variables": variables}, headers=get_headers(is_f1_feed))
    result = response.json()
    logger.debug(f"post_feed result: {result}")

    # Check for GraphQL errors
    if "errors" in result:
        logger.error(f"GraphQL errors: {result['errors']}")
        return

    # Check that createFeed->data exists
    feed_data = result.get("data", {}).get("createFeed", {}).get("data")
    if not feed_data:
        logger.error(f"No feed data in response: {result}")
        return

    feed_id = feed_data["id"]
    logger.info(f"feed_id : {feed_id}")

    # Initialize translator
    translator = Translator()

    # Translate title and description for other locales
    for locale in locales:
        try:
            translated_title_obj = await translator.translate(feed_map["title"], dest=locale)
            translated_desc_obj = await translator.translate(feed_map["description"], dest=locale)

            translated_title = translated_title_obj.text
            translated_desc = translated_desc_obj.text
            logger.debug(f"{locale} : title: {translated_title}")

            updated_map = feed_map.copy()
            updated_map['title'] = translated_title
            updated_map['description'] = translated_desc
            updated_map['guid'] = feed_map['guid'] + locale

            variables_update = {"input": updated_map, "locale": locale}
            # variables_update = {"input": updated_map, "locale": locale, "feedId": feed_id}
            # print(f"variable : {variables_update}")
            update_response = requests.post(
                end_point,
                json={"query": mutation_post_feed, "variables": variables_update},
                # json={"query": mutation_update_feed, "variables": variables_update},
                headers=get_headers(is_f1_feed),
            )
            logger.info(f"Update Feed [{locale}] Response: {update_response.json()}")
        except Exception as e:
            logger.warning(f"Translation failed for locale {locale}: {e}")
            logger.warning(f"Skipping {locale} translation for this feed")

# Fetch primary image from feed.link if feed.links is empty
def fetch_primary_image(url: str):
    """
    Fetch the primary image (og:image meta tag) from a URL.
    Includes retry logic and browser-like headers to bypass common bot detection.

    Args:
        url: The URL to fetch the image from

    Returns:
        Image URL from og:image meta tag, or None if not found or error occurs
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate",
        "DNT": "1",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1"
    }

    max_retries = 3
    retry_delay = 1

    for attempt in range(max_retries):
        try:
            logger.debug(f"Fetching primary image from {url} (attempt {attempt + 1}/{max_retries})")
            response = requests.get(url, headers=headers, timeout=10)

            # Log the status code for debugging
            logger.debug(f"Response status code: {response.status_code}")

            # Handle 403 and 429 (rate limiting) gracefully
            if response.status_code == 403:
                logger.warning(f"Access forbidden (403) for {url}. Skipping.")
                return None
            elif response.status_code == 429:
                logger.warning(f"Rate limited (429) for {url}. Retrying in {retry_delay}s...")
                if attempt < max_retries - 1:
                    import time
                    time.sleep(retry_delay)
                    retry_delay *= 2  # Exponential backoff
                    continue
                else:
                    return None
            elif response.status_code == 404:
                logger.warning(f"Page not found (404) for {url}. Skipping.")
                return None

            response.raise_for_status()

            soup = BeautifulSoup(response.content, "html.parser")
            img_tag = soup.find("meta", property="og:image")
            if img_tag and img_tag.get("content"):
                image_url = img_tag["content"]
                logger.debug(f"Found primary image: {image_url}")
                return image_url
            else:
                logger.debug(f"No og:image meta tag found for {url}")
                return None

        except requests.exceptions.Timeout:
            logger.warning(f"Timeout fetching {url} (attempt {attempt + 1}/{max_retries})")
            if attempt < max_retries - 1:
                continue
            else:
                return None
        except requests.exceptions.ConnectionError as e:
            logger.warning(f"Connection error fetching {url}: {e} (attempt {attempt + 1}/{max_retries})")
            if attempt < max_retries - 1:
                continue
            else:
                return None
        except requests.exceptions.RequestException as e:
            logger.error(f"Request error fetching primary image from {url}: {e}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error fetching primary image from {url}: {e}")
            return None

    return None

def fetch_old_feeds(is_f1_feed: bool, cutoff_date_str: str, start=0, limit=50, lang: str = "en"):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"cutoffDate": cutoff_date_str, "limit": limit, "start": start, "locale": lang}
    resp = requests.post(end_point, json={"query": query_old_feeds, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    return resp.json()["data"]["feeds"]["data"]

def fetch_old_votes(is_f1_feed: bool, cutoff_date_str: str, start=0, limit=50):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"cutoffDate": cutoff_date_str, "limit": limit, "start": start}
    resp = requests.post(end_point, json={"query": query_old_votes, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    logger.debug(f"fetch_old_votes response: {resp.json()}")
    return resp.json()["data"]["votes"]["data"]

def fetch_old_vote_counts(is_f1_feed: bool, cutoff_date_str: str, start=0, limit=50):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"cutoffDate": cutoff_date_str, "limit": limit, "start": start}
    resp = requests.post(end_point, json={"query": query_old_vote_counts, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    logger.debug(f"fetch_old_vote_counts response: {resp.json()}")
    return resp.json()["data"]["voteCounts"]["data"]

def delete_feed(is_f1_feed: bool, feed_id):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"id": feed_id}
    resp = requests.post(end_point, json={"query": mutation_delete_feed, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    return resp.json()

def delete_vote(is_f1_feed: bool, feed_id):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"id": feed_id}
    resp = requests.post(end_point, json={"query": mutation_delete_vote, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    return resp.json()

def delete_vote_count(is_f1_feed: bool, feed_id):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"id": feed_id}
    resp = requests.post(end_point, json={"query": mutation_delete_vote_count, "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    return resp.json()

def process_feed_desc(description: str) -> str:
    """
    Removes <img> and <br> tags (in any case or format) from the given text.
    """
    if not description:
        return ""

    # Remove all <img ...> tags
    description = re.sub(r'<img[^>]*>', '', description, flags=re.IGNORECASE)

    # Remove all <br>, <br/>, <br /> (case-insensitive)
    description = re.sub(r'<br\s*/?>', '', description, flags=re.IGNORECASE)

    # Remove <a ...>...</a> including inner text
    description = re.sub(r'<a\b[^>]*>.*?</a>', '', description, flags=re.IGNORECASE | re.DOTALL)

    return description.strip()

#----------------------------------------------------------------------------------------------------------------
# weather relate code
#----------------------------------------------------------------------------------------------------------------
def get_upcoming_races(is_f1_feed) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    current_date_str =  current_datetime_iso()
    variables = {
        "currentDate": current_date_str,
    }
    logger.info(f"get_upcoming_races variables: {variables}")

    response = requests.post(end_point, json={'query': query_get_latest_grand_prixes, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"get_upcoming_races response: {data}")
    return response.json()

def create_weather(is_f1_feed: bool, weather_json: str, race_id: str, lat: float, lon: float) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    json_str = convert_weather_api_json_to_strapi_json(weather_json, race_id, lat, lon)
    variables = f"""
      {{
        "input": {json_str}
      }}
      """

    logger.info(f"create_weather variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_weather, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"create_weather response: {data}")
    weather_id = data['data']['createWeather']['data']['id']
    logger.info(f"weather_id: {weather_id}")
    return weather_id

def update_weather_in_race(is_f1_feed: bool, weather_id: str, race_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "weatherId": weather_id,
        "raceId": race_id,
    }
    logger.info(f"update_weather_in_race variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_race_with_weather, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_weather_in_race response: {data}")
    return response.json()


def update_weather(is_f1_feed: bool, weather_id: str, weather_json: str, race_id: str, lat: float, lon: float) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    json_str = convert_weather_api_json_to_strapi_json(weather_json, race_id, lat, lon)
    variables = f"""
      {{
        "input": {json_str},
        "id": {weather_id}
      }}
      """
    logger.info(f"update_weather variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_weather, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_weather response: {data}")
    return response.json()


#----------------------------------------------------------------------------------------------------------------
# schedule relate code - for moto gp
#----------------------------------------------------------------------------------------------------------------
def get_seasons(is_f1_feed: bool) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    logger.info("fetching seasons")
    response = requests.post(end_point, json={'query': query_get_seasons}, headers=get_headers(is_f1_feed))
    logger.debug(f"get_seasons response: {response.json()}")
    return response.json()

def get_tracks(is_f1_feed: bool) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    logger.info("fetching tracks")
    response = requests.post(end_point, json={'query': query_get_tracks}, headers=get_headers(is_f1_feed))
    # logger.debug(f"get_tracks response: {response.json()}")
    return response.json()

def get_grand_prix_races_for_year(is_f1_feed: bool, year: str):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "season": year,
    }
    logger.info(f"get_grand_prix_races_for_year variables: {variables}")

    response = requests.post(end_point, json={'query': query_get_grand_prixes_for_year, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    grand_prixes = data.get("data", {}).get("grandPrixes", {}).get("data", [])
    races = data.get("data", {}).get("races", {}).get("data", [])
    logger.info(f"grand_prixes count: {len(grand_prixes)}")
    logger.info(f"races count: {len(races)}")
    return grand_prixes, races

def create_season(is_f1_feed: bool, season_year: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    season = {
        "year": season_year,
        "name": f"{season_year} Season"
    }
    json_str = json.dumps(season)
    variables = f"""
      {{
        "input": {json_str}
      }}
      """

    logger.info(f"create_season variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_season, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"create_season response: {data}")
    season_id = data['data']['createSeason']['data']['id']
    logger.info(f"season_id: {season_id}")
    return season_id


def update_config_for_season(is_f1_feed: bool, driver_standings_json_str: str, team_standings_json_str: str) -> None:
    end_point = get_graphql_endpoint(is_f1_feed)

    # Define new values for feedJson
    variables = f"""
    {{
        "input": {{
          "driverStandingsForSeasonJson": {driver_standings_json_str},
          "teamStandingsForSeasonJson": {team_standings_json_str},
          "driverTeamTrackSeasonTyre": "{get_current_epoch()}"
        }}
    }}
  """
    logger.info(f"update_config_for_season variables: {variables}")

    response = requests.post(end_point, json={"query": mutation_update_config_for_season, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"update_config_for_season response: {response.json()}")

def update_config_for_gp(is_f1_feed: bool) -> None:
    end_point = get_graphql_endpoint(is_f1_feed)

    # Define new values for feedJson
    variables = f"""
    {{
        "input": {{
          "grandPrixRace": "{get_current_epoch()}"
        }}
    }}
  """
    logger.info(f"update_config_for_gp variables: {variables}")

    response = requests.post(end_point, json={"query": mutation_update_config_for_gp, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"update_config_for_gp response: {response.json()}")

def create_grand_prix(is_f1_feed: bool, json_str: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
      {{
        "input": {json_str}
      }}
      """

    logger.info(f"create_grand_prix variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_grand_prix, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"create_grand_prix response object: {response}")
    data = response.json()
    logger.debug(f"create_grand_prix response data: {data}")
    gp_id = data['data']['createGrandPrix']['data']['id']
    logger.info(f"gP ID: {gp_id}")
    return gp_id

def create_race(is_f1_feed: bool, json_str: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
      {{
        "input": {json_str}
      }}
      """

    logger.info(f"create_race variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_race, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"create_race response: {data}")
    race_id = data['data']['createRace']['data']['id']
    logger.info(f"race ID: {race_id}")
    return race_id

def update_time_in_race(is_f1_feed: bool, start_time: str, race_id: str, site_event_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "startTime": start_time,
        "raceId": race_id,
        "siteEventId": site_event_id
    }
    logger.info(f"update_time_in_race variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_race_with_time, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_time_in_race response: {data}")
    return response.json()

#----------------------------------------------------------------------------------------------------------------
# data upload relate code
#----------------------------------------------------------------------------------------------------------------
def get_latest_past_race(is_f1_feed: bool) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    current_date_str =  current_datetime_iso()
    # current_date_str = "2026-03-11T06:06:48.000Z"
    logger.info(f" current_date_str: {current_date_str}")
    variables = {
        "currentDate": current_date_str,
    }
    logger.info(f"get_latest_past_race variables: {variables}")

    response = requests.post(end_point, json={'query': mutation_get_latest_past_race_entry, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"get_latest_past_race response: {data}")
    return response.json()

def get_race_results_for_race_event(is_f1_feed: bool, race_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "raceId": race_id
    }
    logger.info(f"get_race_results_for_race_event variables: {variables}")
    # Uncached: this count decides whether a session is written (0 rows) and whether the results push may go
    # out. A cached answer from before the write held the Portugal FP1 2026 push ("0 of 22 rows") and could
    # make a session be written twice.
    response = requests.post(end_point, json={'query': no_cache(query_race_results_for_race_event), "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"get_race_results_for_race_event response: {data}")
    return data

def get_fastest_laps_for_gp(is_f1_feed: bool, gp_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "grandPrixId": gp_id
    }
    logger.info(f"get_fastest_laps_for_gp variables: {variables}")
    response = requests.post(end_point, json={'query': query_fastest_laps_for_gp, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"get_fastest_laps_for_gp response: {data}")
    return data

def get_season_grid_map(is_f1_feed: bool, season: str, fill_from_old_grids: bool = False):
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "season": season
    }
    logger.info(f"get_season_grid variables: {variables}")
    response = requests.post(end_point, json={'query': no_cache(query_season_grid), "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    # logger.debug(f"get_season_grid response: {data}")
    return build_season_grid_map(data.get("data", {}).get("seasonGrids", {}).get("data", []), fill_from_old_grids)


def build_season_grid_map(season_grids: list, fill_from_old_grids: bool = False) -> dict:
    """{driver_number: grid_id} over the non-old grids. With fill_from_old_grids, a number that has no
    non-old grid falls back to its newest isOldGrid grid: substitute rides (e.g. #41, #30, #15 at Honda HRC
    in 2026) are marked old after the weekend, and the uploader must not fail when that rider rides again."""
    result = {}
    old = {}
    for entry in season_grids:
        attrs = entry.get("attributes", {})
        driver_number = attrs.get("driverNumber")
        entry_id = entry.get("id")
        if driver_number is None or entry_id is None:
            continue
        if attrs.get("isOldGrid") is True:
            if driver_number not in old or int(entry_id) > int(old[driver_number]):
                old[driver_number] = entry_id
            continue
        result[driver_number] = entry_id

    if fill_from_old_grids:
        for driver_number, entry_id in old.items():
            if driver_number not in result:
                logger.warning(f"rider #{driver_number} has only an old season grid, using grid {entry_id}")
                result[driver_number] = entry_id

    logger.info(f"season grid map: {result}")
    return result


def get_race_results_for_grand_prix(is_f1_feed: bool, gp_id: str, types: list) -> list:
    """Result rows of the given session types of one Grand Prix, with grid and fastest-lap fields."""
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"gpId": str(gp_id), "types": types}
    response = requests.post(end_point, json={'query': no_cache(query_race_results_for_grand_prix), "variables": variables}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        raise RuntimeError(f"race results lookup failed: {body['errors']}")
    return body["data"]["raceResults"]["data"]


def get_session_rows(is_f1_feed: bool, race_id) -> list:
    """Rows of one session, uncached, as [{id, number, position, points, laps, time, dnf, finalPos,
    createdAt, updatedAt}]. Raises on any GraphQL error, so a failed read is never taken for "no rows"."""
    from cron.strapi_api.api_queries import query_session_rows
    end_point = get_graphql_endpoint(is_f1_feed)
    response = requests.post(end_point, json={'query': no_cache(query_session_rows), "variables": {"raceId": str(race_id)}},
                             headers=get_headers(is_f1_feed), timeout=30)
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        raise RuntimeError(f"session rows lookup failed: {body['errors']}")
    out = []
    for r in body["data"]["raceResults"]["data"]:
        a = r["attributes"]
        out.append({"id": r["id"], "number": ((a.get("seasonGrid") or {}).get("data") or {}).get("attributes", {}).get("driverNumber"),
                    **{k: a.get(k) for k in ("position", "points", "laps", "time", "dnf", "finalPos", "fastestLap",
                                                "fastestLapTime", "fastestLapNo", "createdAt", "updatedAt")}})
    return out


def get_races_starting_between(is_f1_feed: bool, start_iso: str, end_iso: str) -> list:
    """Sessions (Strapi races) whose startTime is in [start_iso, end_iso], earliest first."""
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {"from": start_iso, "to": end_iso}
    response = requests.post(end_point, json={'query': no_cache(query_races_starting_between), "variables": variables}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        raise RuntimeError(f"races lookup failed: {body['errors']}")
    return body["data"]["races"]["data"]

def get_active_season_grids_by_number(is_f1_feed: bool, season: str) -> dict:
    """All non-old season grids of a season, as {driver_number: [grid_id, ...]}."""
    end_point = get_graphql_endpoint(is_f1_feed)
    response = requests.post(end_point, json={'query': no_cache(query_season_grid), "variables": {"season": season}}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    season_grids = response.json().get("data", {}).get("seasonGrids", {}).get("data", [])
    result = {}
    for entry in season_grids:
        attrs = entry.get("attributes", {})
        if attrs.get("isOldGrid") is True:
            continue
        driver_number = attrs.get("driverNumber")
        if driver_number is not None and entry.get("id") is not None:
            result.setdefault(driver_number, []).append(entry["id"])
    return result

def driver_standing_exists_for_grid(is_f1_feed: bool, grid_id: str) -> bool:
    end_point = get_graphql_endpoint(is_f1_feed)
    response = requests.post(end_point, json={'query': no_cache(query_driver_standings_for_season_grid), "variables": {"gridId": str(grid_id)}}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        raise RuntimeError(f"driver standing lookup failed: {body['errors']}")
    data = body["data"]
    return len(data["byPrimaryGrid"]["data"]) > 0 or len(data["byExtraGrid"]["data"]) > 0

def create_driver_standing(is_f1_feed: bool, season_id: str, grid_id: str, position: int) -> str:
    """Create and publish a driver standing row. Raises if Strapi does not return the new row id."""
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "input": {
            "season": str(season_id),
            "seasonGrid": str(grid_id),
            "position": position,
            "points": 0,
            "publishedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }
    }
    logger.info(f"create_driver_standing variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_create_driver_standing, "variables": variables}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    body = response.json()
    new_id = (((body.get("data") or {}).get("createDriverStanding") or {}).get("data") or {}).get("id")
    if new_id is None:
        raise RuntimeError(f"create_driver_standing failed: {body}")
    return new_id

def create_race_result(is_f1_feed: bool, json_str: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "input": json.loads(json_str)
    }

    logger.info(f"create_race_result variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_race_result, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"create_race_result response: {data}")
    race_id = data['data']['createRaceResult']['data']['id']
    logger.info(f"race result ID: {race_id}")
    return race_id

def create_fastest_lap(is_f1_feed: bool, json_str: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "input": json.loads(json_str)
    }

    logger.info(f"create_fastest_lap variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_post_fastest_lap, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"create_fastest_lap response: {data}")
    race_id = data['data']['createFastestLap']['data']['id']
    logger.info(f"race result ID: {race_id}")
    return race_id

def update_race_result(is_f1_feed: bool, json_str: str, row_id: str) -> str:
    # Define GraphQL endpoint
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "input": json.loads(json_str),
        "id": row_id
    }

    logger.info(f"update_race_result variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_race_result, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_race_result response: {data}")
    race_id = data['data']['updateRaceResult']['data']['id']
    logger.info(f"race result ID: {race_id}")
    return race_id

#----------------------------------------------------------------------------------------------------------------
# stats update relate code
#----------------------------------------------------------------------------------------------------------------
def fetch_all_race_results(is_f1_feed: bool, season: str, session_types: list = None, sort: list = None):
    """session_types / sort: optional overrides; when omitted the query defaults apply (F1 behaviour unchanged)."""
    end_point = get_graphql_endpoint(is_f1_feed)
    race_results = []
    chunk_size = 50
    start = 0
    while True:
        variables = {
            "season": season,
            "limit": chunk_size,
            "start": start
        }
        if session_types is not None:
            variables["types"] = session_types
        if sort is not None:
            variables["sort"] = sort
        logger.debug(f"fetch_all_race_results variables: {variables}")
        response = requests.post(end_point, json={'query': no_cache(query_race_results_all), "variables": variables}, headers=get_headers(is_f1_feed))
        response.raise_for_status()
        data = response.json()

        races = (
            data.get("data", {})
            .get("raceResults", {})
            .get("data", [])
        )

        logger.info(f"fetched {len(races)} races")

        # 🛑 Stop when no more data
        if not races:
            break

        # ✅ Add items, not list
        race_results.extend(races)

        start += chunk_size
    return race_results

def fetch_driver_team_standings_for_season(is_f1_feed: bool, season: str) :
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "season": season,
    }
    logger.info(f"fetch_driver_team_standings_for_season variables: {variables}")

    response = requests.post(end_point, json={'query': no_cache(query_driver_and_team_standings), "variables": variables}, headers=get_headers(is_f1_feed))
    response.raise_for_status()
    result = response.json()

    data = result.get("data", {})

    driver_standings = (
        data.get("driverStandings", {})
        .get("data", [])
    )

    team_standings = (
        data.get("teamStandings", {})
        .get("data", [])
    )
    # print(f"driver_standings: {driver_standings}")
    # print(f"######################################")
    # print(f"team_standings: {team_standings}")

    return driver_standings, team_standings


def update_driver_standings(is_f1_feed: bool, driver_map, row_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    driver_map.pop('standings_id', None)  # remove standings_id field if present
    driver_map.pop('driver_season_grid_id', None)
    driver_map.pop('is_primary_grid_id', None)
    variables = f"""
      {{
        "driverStandingInput": {json.dumps(driver_map)},
        "rowId": {row_id} 
      }}
      """
    logger.info(f"update_driver_standings variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_driver_standing, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_driver_standings response: {data}")
    return response.json()


def update_team_standings(is_f1_feed: bool, team_map, row_id: str) -> str:
    end_point = get_graphql_endpoint(is_f1_feed)
    team_map.pop('standings_id', None)  # remove standings_id field if present
    team_map.pop('driver_season_grid_id', None)
    team_map.pop('is_primary_grid_id', None)
    variables = f"""
      {{
        "teamStandingInput": {json.dumps(team_map)},
        "rowId": "{str(row_id)}"
      }}
      """

    logger.info(f"update_team_standings variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_team_standing, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_team_standings response: {data}")
    return data

def update_config_for_stats(is_f1_feed: bool, season_year: str):
    config = get_config(is_f1_feed=is_f1_feed)

    # Handle both string and dict types for team standings
    team_standings_config = config.get("teamStandingsForSeasonJson")
    if isinstance(team_standings_config, str):
        team_standings_json_str = json.loads(team_standings_config)
    elif isinstance(team_standings_config, dict):
        team_standings_json_str = team_standings_config
    else:
        team_standings_json_str = {}

    # Handle both string and dict types for driver standings
    driver_standings_config = config.get("driverStandingsForSeasonJson")
    if isinstance(driver_standings_config, str):
        driver_standings_json_str = json.loads(driver_standings_config)
    elif isinstance(driver_standings_config, dict):
        driver_standings_json_str = driver_standings_config
    else:
        driver_standings_json_str = {}

    epoch = get_current_epoch()
    team_standings_json_str[season_year] = epoch
    driver_standings_json_str[season_year] = epoch

    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
    {{
        "input": {{
          "driverStandingsForSeasonJson": {json.dumps(driver_standings_json_str)},
          "teamStandingsForSeasonJson": {json.dumps(team_standings_json_str)}
        }}
    }}
    """
    logger.info(f"update_config_for_stats variables: {variables}")

    response = requests.post(end_point, json={"query": mutation_update_config_for_stats, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"update_config_for_stats response: {response.json()}")


def update_config_for_race_result(is_f1_feed: bool, gp_id: str, strict: bool = False):
    config = get_config(is_f1_feed=is_f1_feed)
    config_gp = config.get("raceResultFastestLapForGrandPrixJson")
    logger.info(f"config_gp: {config_gp}")

    # Handle both string and dict types
    if isinstance(config_gp, str):
        gp_json = json.loads(config_gp)
    elif isinstance(config_gp, dict):
        gp_json = config_gp
    else:
        gp_json = {}

    epoch = get_current_epoch()
    gp_json[gp_id] = epoch

    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
    {{
        "input": {{
          "raceResultFastestLapForGrandPrixJson": {json.dumps(gp_json)}
        }}
    }}
    """
    logger.info(f"update_config_for_race_result variables: {variables}")

    response = requests.post(end_point, json={"query": mutation_update_config_for_race_result, "variables": variables}, headers=get_headers(is_f1_feed))
    logger.debug(f"update_config_for_race_result response: {response}")
    if strict:
        response.raise_for_status()
    body = response.json() if strict else {}
    if strict and (body.get("errors") or not body.get("data")):
        raise RuntimeError(f"results cache key update failed for GP {gp_id}: {body.get('errors')}")
    # logger.debug(f"update_config_for_race_result response: {response.json()}")


def fetch_constructor_standings_for_season_moto_gp(is_f1_feed: bool, season: str) :
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = {
        "season": season,
    }
    logger.info(f"fetch_constructor_standings_for_season_moto_gp variables: {variables}")

    resp = requests.post(end_point, json={'query': no_cache(query_get_constructor_standing_moto_gp), "variables": variables}, headers=get_headers(is_f1_feed))
    resp.raise_for_status()
    result = resp.json()
    logger.debug(f"fetch_constructor_standings_for_season_moto_gp response: {result}")
    return result["data"]["constructorStandings"]["data"]


def update_constructor_standings_for_season_moto_gp(is_f1_feed: bool, row_id: str, json_standings) :
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
      {{
        "input": {json.dumps(json_standings)},
        "rowId": {row_id} 
      }}
      """
    logger.info(f"update_constructor_standings_for_season_moto_gp variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_update_constructor_standing_moto_gp, "variables": variables}, headers=get_headers(is_f1_feed))
    data = response.json()
    logger.debug(f"update_constructor_standings_for_season_moto_gp response: {data}")
    return response.json()

def create_constructor_standings_for_season_moto_gp(is_f1_feed: bool, json_standings) :
    end_point = get_graphql_endpoint(is_f1_feed)
    variables = f"""
      {{
        "input": {json.dumps(json_standings)}
      }}
      """
    logger.info(f"create_constructor_standings_for_season_moto_gp variables: {variables}")
    response = requests.post(end_point, json={'query': mutation_create_constructor_standing_moto_gp, "variables": variables}, headers=get_headers(is_f1_feed))
    # data = response.json()
    logger.debug(f"create_constructor_standings_for_season_moto_gp response: {response}")
    return response.json()

def clear_server_cache():
    logger.info("Clearing server cache")
    url = "https://apiv2.purplesector.club/api/cache/clear"
    response = requests.post(url)
    logger.info(f"clear_server_cache status: {response.status_code}")
    logger.debug(f"clear_server_cache response: {response.text}")

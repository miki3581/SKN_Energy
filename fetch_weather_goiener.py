"""Downloads hourly ERA5 weather from Open-Meteo for GoiEner location groups (0.25° grid cells).

Usage:   python fetch_weather_goiener.py   (after geocode_cities.py, before build_dataset.py)
Output:  data_out/goiener_weather.csv  (group_id, timestamp in Spanish local time, weather)
Cache:   data_out/weather_cache/<group_id>.csv  (raw data in GMT; groups already downloaded are not fetched again)

GoiEner timestamps are in Spanish local time (without a time zone), while Open-Meteo ignores daylight saving
time when the timezone parameter is set – so we download in GMT and convert ourselves.
Source: Open-Meteo.com (Historical Weather API), ERA5 data – Copernicus Climate Change Service.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data_out")
CACHE_DIR = os.path.join(OUT, "weather_cache")
URL = "https://archive-api.open-meteo.com/v1/archive"
START, END = "2017-03-22", "2022-06-06"                    # full range of commercial GoiEner data + 1 day margin
VARIABLES = {"temperature_2m": "air_temperature",          # °C   (same variables and names as fetch_weather_ashrae.py)
             "dew_point_2m": "dew_temperature",            # °C
             "wind_speed_10m": "wind_speed",               # m/s (wind_speed_unit=ms)
             "wind_direction_10m": "wind_direction",       # °
             "pressure_msl": "sea_level_pressure",         # hPa
             "precipitation": "precip_depth_1_hr",         # mm, sum over the preceding hour
             "cloud_cover": "cloud_cover_pct"}             # %
# Open-Meteo counts >2 weeks of data as several calls: ~5 years = approx. 136 calls per group.
# Free limit: 600/min, 5000/h, 10,000/day -> 100 s pause between groups (~4900 calls/h).
PAUSE_S = 100
RETRY_WAIT_S = [60, 120, 240, 480, 960]   # wait after consecutive 429 errors (Too Many Requests)


def fetch(lat, lon):
    """Hourly ERA5 weather for one point, time in GMT."""
    params = {"latitude": lat, "longitude": lon, "start_date": START, "end_date": END,
              "hourly": ",".join(VARIABLES), "models": "era5", "wind_speed_unit": "ms", "timezone": "GMT"}
    url = URL + "?" + urllib.parse.urlencode(params)
    for wait in RETRY_WAIT_S + [None]:
        try:
            with urllib.request.urlopen(url, timeout=300) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as e:
            if e.code != 429 or wait is None:                     # other error or no retries left -> stop
                raise
            print(f"  limit API (429), czekam {wait} s")
            time.sleep(wait)
    return pd.DataFrame(data["hourly"]).rename(columns={"time": "timestamp", **VARIABLES})


def to_local(df):
    """GMT -> Spanish local time without a time zone, continuous hourly grid as in the GoiEner files."""
    ts = pd.to_datetime(df.timestamp).dt.tz_localize("UTC").dt.tz_convert("Europe/Madrid").dt.tz_localize(None)
    df = df.assign(timestamp=ts).drop_duplicates("timestamp")        # autumn 02:00 occurs twice -> keep the first
    hours = pd.date_range(df.timestamp.min(), df.timestamp.max(), freq="h")
    df = df.set_index("timestamp").reindex(hours)                    # spring 02:00 does not exist -> NaN
    direction = df.wind_direction.ffill(limit=1)                     # direction: last known value (as in ASHRAE)
    df = df.interpolate(limit=1, limit_area="inside")                # everything else: interpolate that 1 hour
    df["wind_direction"] = direction
    return df.rename_axis("timestamp").reset_index()


def main():
    os.makedirs(CACHE_DIR, exist_ok=True)
    # one weather series per ERA5 grid cell (group_id), not per city
    cities = pd.read_csv(os.path.join(OUT, "cities.csv")).dropna(subset=["group_id"])
    groups = cities.drop_duplicates("group_id")[["group_id", "grid_lat", "grid_lon"]]

    frames = []
    for i, g in enumerate(groups.itertuples(), 1):
        path = os.path.join(CACHE_DIR, g.group_id + ".csv")
        if not os.path.exists(path):                                 # on error (e.g. API limit) just run again
            print(f"[{i}/{len(groups)}] pobieram {g.group_id}")
            fetch(g.grid_lat, g.grid_lon).to_csv(path, index=False)
            time.sleep(PAUSE_S)
        df = to_local(pd.read_csv(path))
        df.insert(0, "group_id", g.group_id)
        frames.append(df)

    out = pd.concat(frames)
    out.to_csv(os.path.join(OUT, "goiener_weather.csv"), index=False)
    print(len(groups), "grup,", len(out), "wierszy; braki:", int(out.isna().sum().sum()))


if __name__ == "__main__":
    main()

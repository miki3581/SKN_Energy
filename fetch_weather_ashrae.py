"""Downloads hourly ERA5 weather from Open-Meteo for 2016 for ASHRAE sites 1, 5 and 12.

Usage:   python fetch_weather_ashrae.py   (run once, before build_dataset.py)
Output:  ashrae_openmeteo.csv  (site_id, timestamp in GMT, weather columns in the same units as ASHRAE)

Source: Open-Meteo.com (Historical Weather API), ERA5 data – Copernicus Climate Change Service.
"""
import json
import os
import urllib.parse
import urllib.request

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
URL = "https://archive-api.open-meteo.com/v1/archive"
SITES = {1: (51.52, -0.13),     # London (UCL), approximate coordinates
         5: (51.48, -3.18),     # Cardiff
         12: (53.31, -6.22)}    # Dublin (UCD)
VARIABLES = {"temperature_2m": "air_temperature",          # °C   (Open-Meteo name -> ASHRAE column name)
             "dew_point_2m": "dew_temperature",            # °C
             "wind_speed_10m": "wind_speed",               # m/s (wind_speed_unit=ms)
             "wind_direction_10m": "wind_direction",       # °
             "pressure_msl": "sea_level_pressure",         # hPa
             "precipitation": "precip_depth_1_hr",         # mm, sum over the preceding hour
             "cloud_cover": "cloud_cover_pct"}             # %

# one request for all three sites: coordinates are passed as comma-separated lists
params = {
    "latitude": ",".join(str(lat) for lat, lon in SITES.values()),
    "longitude": ",".join(str(lon) for lat, lon in SITES.values()),
    "start_date": "2016-01-01",
    "end_date": "2016-12-31",
    "hourly": ",".join(VARIABLES),
    "models": "era5",
    "wind_speed_unit": "ms",
    "timezone": "GMT",
}
with urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(params), timeout=120) as response:
    data = json.load(response)          # with several points: a list, one dict per point (in SITES order)

frames = []
for site_id, location in zip(SITES, data):
    df = pd.DataFrame(location["hourly"]).rename(columns={"time": "timestamp", **VARIABLES})
    df.insert(0, "site_id", site_id)
    frames.append(df)

out = pd.concat(frames)
out.to_csv(os.path.join(BASE, "ashrae_openmeteo.csv"), index=False)
print(out.groupby("site_id").size().to_string())   # expected 8784 h per site (2016 is a leap year)
print("braki:", int(out.isna().sum().sum()))       # total number of missing values

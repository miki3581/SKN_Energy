"""Geocodes the locations of commercial GoiEner clients and groups them by ERA5 grid cell.

Usage:   python geocode_cities.py

Output (data_out/):
  cities.csv          – one location (province, municipality) per row: coordinates + ERA5 grid group
  geocode_cache.json  – saved geocoder responses (later runs do not query the API again)
Location data: GeoNames (via the Open-Meteo Geocoding API).
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request

import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data_out")
CACHE = os.path.join(OUT, "geocode_cache.json")
URL = "https://geocoding-api.open-meteo.com/v1/search"
HOUSEHOLD_CNAE = [9820, 9810]   # as in build_dataset.py; clients without CNAE are skipped too
GRID = 0.25                     # ERA5 resolution in degrees (~25 km)

# provinces whose capital has a different name than the province
CAPITALS = {
    "Araba/Alava": "Vitoria-Gasteiz",
    "Bizkaia": "Bilbao",
    "Gipuzkoa": "Donostia/San Sebastian",
    "Navarra": "Pamplona/Iruna",
    "Cantabria": "Santander",
    "La Rioja": "Logrono",
    "Castellon/Castello": "Castellon de la Plana/Castello de la Plana",
}
# manual coordinates when the geocoder cannot find a name, e.g. {"Coruna A": (43.37, -8.40)}
MANUAL = {}


def variants(name):
    """'Donostia/San Sebastian' -> ['Donostia', 'San Sebastian'];  'Coruna A' -> ['A Coruna']."""
    out = []
    for part in name.split("/"):
        part = part.strip()
        m = re.fullmatch(r"(.+) (A|El|La|Las|Los)", part)        # article moved to the end
        out.append(f"{m.group(2)} {m.group(1)}" if m else part)
    return out


def search(name, cache):
    """Geocoder results for a name; from the cache, or from the API if not cached yet."""
    if name not in cache:
        query = urllib.parse.urlencode({"name": name, "countryCode": "ES", "count": 10})
        with urllib.request.urlopen(f"{URL}?{query}", timeout=30) as resp:
            cache[name] = json.load(resp).get("results", [])
        time.sleep(0.5)                                            # be polite to the free API
    return cache[name]


def geocode(place, cache):
    """Most populated place matching any variant of the name, or None."""
    if place in MANUAL:
        lat, lon = MANUAL[place]
        return {"latitude": lat, "longitude": lon, "name": place, "admin2": "MANUAL"}
    for name in variants(place):
        # PPL* = GeoNames feature codes for populated places (cities, towns, villages)
        hits = [r for r in search(name, cache) if r.get("feature_code", "").startswith("PPL")]
        if hits:
            return max(hits, key=lambda r: r.get("population", 0))
    return None


def main():
    os.makedirs(OUT, exist_ok=True)
    meta = pd.read_csv(os.path.join(BASE, "EU_data", "metadata.csv"))
    meta = meta[meta.cnae.notna() & ~meta.cnae.isin(HOUSEHOLD_CNAE)]   # commercial clients only

    places = (meta.groupby(["province", "municipality"], dropna=False).size()
              .rename("n_clients").reset_index())
    # without a municipality we fall back to the province capital (precision = "province")
    places["precision"] = places.municipality.notna().map({True: "municipality", False: "province"})
    places["place"] = places.municipality.fillna(places.province.map(CAPITALS)).fillna(places.province)

    cache = {}
    if os.path.exists(CACHE):
        with open(CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    try:
        found = [geocode(p, cache) for p in places.place]
    finally:                                                       # cache is saved even after a network error
        with open(CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)

    places["lat"] = [r["latitude"] if r else None for r in found]
    places["lon"] = [r["longitude"] if r else None for r in found]
    places["found_name"] = [r.get("name") if r else None for r in found]
    places["found_admin2"] = [r.get("admin2") if r else None for r in found]

    # snap coordinates to the nearest ERA5 grid point; places in the same cell share one weather series
    places["grid_lat"] = (places.lat / GRID).round() * GRID
    places["grid_lon"] = (places.lon / GRID).round() * GRID
    places["group_id"] = places.grid_lat.map("{:.2f}".format) + "_" + places.grid_lon.map("{:.2f}".format)
    places.loc[places.lat.isna(), "group_id"] = None

    places.to_csv(os.path.join(OUT, "cities.csv"), index=False)
    missing = sorted(places.loc[places.lat.isna(), "place"].unique())
    print(f"{len(places)} lokalizacji, {places.group_id.nunique()} komórek ERA5 do pobrania pogody")
    if missing:
        print("Nie znaleziono – dopisz do MANUAL:", missing)


if __name__ == "__main__":
    main()

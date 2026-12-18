"""Prepares European ASHRAE buildings (electricity) and commercial GoiEner clients in two versions.

Usage:   python build_dataset.py

Output (data_out/):
  separate:   ashrae_buildings.parquet, ashrae_readings.parquet, goiener_buildings.parquet, goiener_readings.parquet
  combined:   combined_buildings.parquet, combined_readings.parquet  (column source = ashrae / goiener)
  *_buildings – one row per building/client (metadata)
  *_readings  – one row per hour per building/client (kWh + weather + calendar features)
Time: timestamp = building local time (no time zone), timestamp_utc = UTC. Calendar features use local time.
Requires: pip install pyarrow holidays

Before running:      python fetch_weather_ashrae.py  (creates ashrae_openmeteo.csv with ERA5 data)
                     python geocode_cities.py        (data_out/cities.csv: GoiEner locations -> group_id)
                     python fetch_weather_goiener.py (data_out/goiener_weather.csv: ERA5 for each group)
GoiEner weather comes entirely from ERA5, so weather_filled is empty for GoiEner.
GoiEner clients without imp files (raw_only=1) and 22 clients with 15-min series (quarter_hourly=1) are read
from raw_pub (load_raw); 15-min readings are summed to hours, the missing :00 quarter is estimated -> imputed=1.
raw_pub clients with fewer than MIN_RAW_H hours with a reading are skipped.
"""
import glob
import os

import holidays
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

BASE = os.path.dirname(os.path.abspath(__file__))
EU = os.path.join(BASE, "EU_data")
OUT = os.path.join(BASE, "data_out")

ASHRAE_SITES = {1: "GB", 5: "GB", 12: "IE"}          # London (UCL), Cardiff, Dublin (UCD)
ASHRAE_EXCLUDE = [740]                                # constant 0.0004 kWh for the whole year (dead meter)
ASHRAE_TZ = {1: "Europe/London", 5: "Europe/London", 12: "Europe/Dublin"}
ASHRAE_HOLIDAYS = {1: ("GB", "ENG"), 5: ("GB", "WLS"), 12: ("IE", None)}   # (country, region) for the holidays library
ES_TZ = "Europe/Madrid"
ES_REGIONS = {   # GoiEner province -> autonomous community (subdiv codes of the holidays library)
    "Albacete": "CM", "Alicante/Alacant": "VC", "Almeria": "AN", "Araba/Alava": "PV", "Avila": "CL",
    "Badajoz": "EX", "Barcelona": "CT", "Bizkaia": "PV", "Burgos": "CL", "Caceres": "EX", "Cadiz": "AN",
    "Cantabria": "CB", "Castellon/Castello": "VC", "Ciudad Real": "CM", "Coruna A": "GA", "Cuenca": "CM",
    "Gipuzkoa": "PV", "Granada": "AN", "Guadalajara": "CM", "Huelva": "AN", "Huesca": "AR", "Jaen": "AN",
    "La Rioja": "RI", "Leon": "CL", "Lleida": "CT", "Lugo": "GA", "Madrid": "MD", "Malaga": "AN",
    "Murcia": "MC", "Navarra": "NC", "Palencia": "CL", "Pontevedra": "GA", "Salamanca": "CL",
    "Segovia": "CL", "Sevilla": "AN", "Soria": "CL", "Toledo": "CM", "Valencia/Valencia": "VC",
    "Valladolid": "CL", "Zamora": "CL", "Zaragoza": "AR",
}   # province not in the dict -> national holidays only
YEARS = range(2016, 2023)                             # years for which holidays are generated
HOUSEHOLD_CNAE = [9820, 9810]                         # skipped (households); clients without CNAE are skipped too
PERIODS = {"pre": "goi4_pre", "in": "goi4_in", "post": "goi4_pst"}
MAX_RATIO = 10       # reading > 10 × max contracted power (p1..p6) is treated as a meter error -> NaN
STATION = [  # weather measured by ASHRAE stations (gaps filled from ERA5)
    "air_temperature", "dew_temperature", "wind_direction", "wind_speed", "sea_level_pressure"]
ERA5_ONLY = ["precip_depth_1_hr", "cloud_cover_pct"]   # empty/unreliable in ASHRAE -> taken entirely from ERA5
WEATHER = STATION + ERA5_ONLY
# output column lists: per data set (ASHRAE_COLS, GOIENER_COLS) and for the combined version (COLUMNS)
CALENDAR = ["hour", "day_of_week", "month", "is_holiday"]
TIME = ["timestamp", "timestamp_utc"]
ASHRAE_COLS = ["building_id"] + TIME + ["kwh", "imputed"] + WEATHER + ["weather_filled"] + CALENDAR
GOIENER_COLS = ["building_id"] + TIME + ["kwh", "imputed", "period"] + WEATHER + CALENDAR
COLUMNS = ["source", "building_id"] + TIME + ["kwh", "imputed", "period"] + WEATHER + ["weather_filled"] + CALENDAR
TYPES = {"source": pa.string(), "building_id": pa.string(), "period": pa.string(),     # Parquet column types
         "timestamp": pa.timestamp("us"), "timestamp_utc": pa.timestamp("us", tz="UTC"), "kwh": pa.float64(),
         **{c: pa.float64() for c in WEATHER},
         **{c: pa.int8() for c in ["imputed", "weather_filled"] + CALENDAR}}
ASHRAE_BUILDING_COLS = ["building_id", "country", "timezone", "category", "site_id", "square_feet",
                        "year_built", "floor_count"]
GOIENER_BUILDING_COLS = ["building_id", "country", "timezone", "category", "province", "contracted_tariff",
                         "p1", "p2", "p3", "p4", "p5", "p6", "weather_group", "location_precision",
                         "quarter_hourly", "raw_only"]
BUILDING_COLS = ["source"] + ASHRAE_BUILDING_COLS + GOIENER_BUILDING_COLS[4:]
CHUNK = 1_000_000    # rows at a time when combining (the full readings set is large)
MAX_GAP_H = 6        # gaps up to 6 h are filled, longer ones stay NaN
MIN_RAW_H = 720      # raw_pub series with fewer than 720 hours with a reading (30 days) are skipped
MIN_ZERO_RUN_H = 24  # run of zeros >= 24 h in ASHRAE = missing data -> NaN
HOURS_2016 = pd.date_range(  # every hour of 2016 (ASHRAE period)
    "2016-01-01 00:00", "2016-12-31 23:00", freq="h")


def run_length(mask):
    """For each element: length of the run of consecutive True values it belongs to (0 for False)."""
    run_id = mask.ne(mask.shift()).cumsum()
    return mask.groupby(run_id).transform("sum")


def fill_short_gaps(s, method="linear"):
    """Fills only gaps (NaN) of length <= MAX_GAP_H; longer gaps and gaps at the edges stay NaN."""
    na = s.isna()
    if method == "linear":
        filled = s.interpolate(limit_area="inside")
    else:                                                      # "ffill": last known value
        filled = s.ffill()
    return s.where(~(na & (run_length(na) <= MAX_GAP_H)), filled)


def schema(cols):
    """Parquet schema for a list of columns (fixed types so that consecutive chunks match)."""
    return pa.schema([(c, TYPES[c]) for c in cols])


def holiday_days(country, subdiv):
    """Holiday dates (at midnight) for a country and region in YEARS."""
    return pd.to_datetime(list(holidays.country_holidays(country, subdiv=subdiv, years=YEARS).keys()))


def add_calendar(df, days):
    """Calendar features from local time (timestamp column); days = holiday dates."""
    df["hour"] = df.timestamp.dt.hour
    df["day_of_week"] = df.timestamp.dt.day_of_week                     # 0 = Monday
    df["month"] = df.timestamp.dt.month
    df["is_holiday"] = df.timestamp.dt.normalize().isin(days).astype(int)
    return df


def period_of(ts):
    """GoiEner period by date (boundaries as in the goi4_pre / goi4_in / goi4_pst folders)."""
    return np.select([ts < "2020-03-01", ts < "2021-05-31"], ["pre", "in"], "post")


def load_raw(user):
    """raw_pub series -> hours (hourly readings unchanged, 15-min summed). Hour H = quarters H:15, H:30, H:45 and the missing (H+1):00,
    which we estimate as the mean of H:45 and (H+1):15. Hours without quarters take the hourly reading from H:00."""
    raw = pd.read_csv(os.path.join(EU, "raw_pub", user + ".csv"), header=None, names=["ts", "kwh"],
                      parse_dates=["ts"])
    minute = raw.ts.dt.minute
    q = raw[minute != 0].pivot_table(index=raw.ts.dt.floor("h"), columns=minute, values="kwh", aggfunc="first")
    q = q.reindex(columns=[15, 30, 45])                                   # one row per hour, one column per quarter
    next_q1 = q[15].reindex(q.index + pd.Timedelta("1h")).to_numpy()
    q4 = ((q[45] + next_q1) / 2).fillna(q[45])
    from_quarters = q.sum(axis=1, min_count=3) + q4                       # < 3 quarters -> NaN

    hourly = raw[minute == 0].set_index("ts").kwh
    hourly = hourly[~hourly.index.isin(q.index)]                          # an hour with quarters takes precedence
    kwh = pd.concat([s for s in (from_quarters, hourly) if len(s)]).sort_index()   # empty parts are skipped
    # est = 1 -> the hour contains an estimated quarter
    est = pd.Series(1, index=from_quarters.index).reindex(kwh.index, fill_value=0)

    grid = pd.date_range(kwh.index.min(), kwh.index.max(), freq="h")    # missing hours -> NaN
    df = pd.DataFrame({"timestamp": grid, "kwh": kwh.reindex(grid).to_numpy(),
                       "est": est.reindex(grid, fill_value=0).to_numpy()})
    df["imputed"] = 0
    df["period"] = period_of(df.timestamp)
    return df


def ashrae():
    """Builds ashrae_readings.parquet (sites 1, 5, 12, electricity) and returns building metadata."""
    meta = pd.read_csv(os.path.join(BASE, "building_metadata.csv"), index_col=0)
    meta = meta[meta.site_id.isin(ASHRAE_SITES) & ~meta.building_id.isin(ASHRAE_EXCLUDE)]

    parts = []                                                        # train.csv is large -> read in chunks
    for chunk in pd.read_csv(os.path.join(BASE, "train.csv"), index_col=0, chunksize=5_000_000):
        parts.append(chunk[(chunk.meter == 0) & chunk.building_id.isin(meta.building_id)])
    df = pd.concat(parts).drop(columns="meter").rename(columns={"meter_reading": "kwh"})
    df["timestamp"] = pd.to_datetime(df.timestamp)

    # full grid: every building × every hour of 2016 (missing hours -> NaN)
    grid = pd.MultiIndex.from_product([meta.building_id, HOURS_2016], names=["building_id", "timestamp"])
    df = df.set_index(["building_id", "timestamp"]).reindex(grid).reset_index()

    # long runs of zeros -> NaN, then short gaps interpolated (imputed = 1)
    by_building = df.groupby("building_id").kwh
    long_zero = by_building.transform(lambda s: run_length(s.eq(0))) >= MIN_ZERO_RUN_H
    df.loc[long_zero, "kwh"] = np.nan
    missing = df.kwh.isna()
    df["kwh"] = df.groupby("building_id").kwh.transform(fill_short_gaps)
    df["imputed"] = (missing & df.kwh.notna()).astype(int)
    df = df.merge(meta[["building_id", "site_id"]], on="building_id")

    # ASHRAE station weather on a full hourly grid; short gaps filled (wind direction with ffill)
    weather = pd.read_csv(os.path.join(BASE, "weather_train.csv"), index_col=0, parse_dates=["timestamp"])
    weather = weather[weather.site_id.isin(ASHRAE_SITES)]
    wgrid = pd.MultiIndex.from_product([list(ASHRAE_SITES), HOURS_2016], names=["site_id", "timestamp"])
    weather = weather.set_index(["site_id", "timestamp"]).reindex(wgrid)[STATION].reset_index()
    for col in STATION:
        method = "ffill" if col == "wind_direction" else "linear"
        weather[col] = weather.groupby("site_id")[col].transform(lambda s: fill_short_gaps(s, method))

    # ERA5 from Open-Meteo (fetch_weather_ashrae.py): fills gaps > 6 h; precipitation and cloud cover entirely
    era5 = pd.read_csv(os.path.join(BASE, "ashrae_openmeteo.csv"), parse_dates=["timestamp"])
    era5 = era5.set_index(["site_id", "timestamp"]).reindex(wgrid).reset_index()   # same row order as weather
    missing = weather[STATION].isna()
    no_station = missing.groupby(weather.site_id).transform("all")   # column with no measurement at all for a site (pressure at site 5)
    weather["weather_filled"] = (missing & ~no_station).any(axis=1).astype(int)
    weather[STATION] = weather[STATION].fillna(era5[STATION])
    weather[ERA5_ONLY] = era5[ERA5_ONLY]
    df = df.merge(weather, on=["site_id", "timestamp"], how="left")   # no time shift (see project notes)

    # ASHRAE timestamps are treated as UTC; local time and calendar features computed per site
    df = df.rename(columns={"timestamp": "timestamp_utc"})
    sites = []
    for site, tz in ASHRAE_TZ.items():
        part = df[df.site_id == site].copy()
        part["timestamp_utc"] = part.timestamp_utc.dt.tz_localize("UTC")
        part["timestamp"] = part.timestamp_utc.dt.tz_convert(tz).dt.tz_localize(None)
        sites.append(add_calendar(part, holiday_days(*ASHRAE_HOLIDAYS[site])))
    df = pd.concat(sites)
    df["building_id"] = df.building_id.astype(str)
    df[ASHRAE_COLS].to_parquet(os.path.join(OUT, "ashrae_readings.parquet"), schema=schema(ASHRAE_COLS),
                               index=False)

    # building metadata in the common format (country, timezone, category)
    meta = meta.rename(columns={"primary_use": "category"})
    meta["building_id"] = meta.building_id.astype(str)
    meta["country"] = meta.site_id.map(ASHRAE_SITES)
    meta["timezone"] = meta.site_id.map(ASHRAE_TZ)
    return meta


def goiener():
    """Builds goiener_readings.parquet (commercial clients, one at a time) and returns client metadata."""
    meta = pd.read_csv(os.path.join(EU, "metadata.csv"))
    meta = meta[meta.cnae.notna() & ~meta.cnae.isin(HOUSEHOLD_CNAE)]

    raw = pd.read_csv(os.path.join(EU, "agg", "raw_stats.csv"), usecols=["user", "n_dup"])
    quarter_hourly = set(raw.loc[raw.n_dup > 0, "user"])               # 15-min series (underestimated in imp)
    meta = meta.assign(quarter_hourly=meta.user.isin(quarter_hourly).astype(int))

    cities = pd.read_csv(os.path.join(OUT, "cities.csv"))
    meta = meta.merge(cities[["province", "municipality", "group_id", "precision"]],
                      on=["province", "municipality"], how="left")        # NaN in municipality matches NaN
    weather = pd.read_csv(os.path.join(OUT, "goiener_weather.csv"), parse_dates=["timestamp"])
    weather = {gid: w.drop(   # group_id -> weather DataFrame
        columns="group_id") for gid, w in weather.groupby("group_id")}
    group = meta.set_index("user").group_id

    province = meta.set_index("user").province
    es_days = {r: holiday_days(   # holidays per autonomous community (None = national only)
        "ES", r) for r in set(ES_REGIONS.values()) | {None}}
    writer = pq.ParquetWriter(os.path.join(OUT, "goiener_readings.parquet"), schema(GOIENER_COLS))

    pmax = meta.set_index("user")[["p1", "p2", "p3", "p4", "p5", "p6"]].max(axis=1)
    kept, raw_only = [], set()
    for user in meta.user:
        parts = []
        for period, folder in PERIODS.items():
            path = os.path.join(EU, folder, "imp_csv", user + ".csv")
            if os.path.exists(path):
                parts.append(pd.read_csv(path).assign(period=period))
        if not parts or user in quarter_hourly:                          # no imp or 15-min -> raw_pub
            if not os.path.exists(os.path.join(EU, "raw_pub", user + ".csv")):
                continue
            df = load_raw(user)                                          # column est = estimated quarter
            if df.kwh.notna().sum() < MIN_RAW_H:                         # too few hours with a reading
                continue
            if not parts:
                raw_only.add(user)
        else:
            # the same client may appear in several periods -> merge and drop overlapping hours
            df = pd.concat(parts).drop_duplicates("timestamp").sort_values("timestamp")
            df = df.rename(columns={"kWh": "kwh"}).reset_index(drop=True)
            df["est"] = 0
        imp = df.imputed.eq(1)
        long_imp = imp & (run_length(imp) > MAX_GAP_H)                 # long imputation by the authors -> NaN
        # negative or impossible readings (above MAX_RATIO × contracted power)
        bad = (df.kwh < 0) | (df.kwh > MAX_RATIO * pmax[user])
        df.loc[long_imp | bad, "kwh"] = np.nan
        df.loc[long_imp | bad, "imputed"] = 0
        missing = df.kwh.isna()
        df["kwh"] = fill_short_gaps(df.kwh)
        df.loc[missing & df.kwh.notna(), "imputed"] = 1
        df.loc[df.est.eq(1) & df.kwh.notna(), "imputed"] = 1               # hour with an estimated quarter

        df["timestamp"] = pd.to_datetime(df.timestamp)
        if group[user] in weather:                                       # ERA5 weather of the group, joined on local time
            df = df.merge(weather[group[user]], on="timestamp", how="left")
        # local time -> UTC: spring 02:00 does not exist (NaT -> row removed),
        # autumn 02:00 (merged) = first occurrence, same as in the weather
        df["timestamp_utc"] = df.timestamp.dt.tz_localize(ES_TZ, ambiguous=np.ones(len(df), dtype=bool),
                                                          nonexistent="NaT").dt.tz_convert("UTC")
        df = df[df.timestamp_utc.notna()]
        df = add_calendar(df, es_days[ES_REGIONS.get(province[user])])
        df["building_id"] = user
        df = df.reindex(columns=GOIENER_COLS)
        writer.write_table(pa.Table.from_pandas(df, schema=writer.schema, preserve_index=False))   # append client
        kept.append(user)
    writer.close()

    # client metadata in the common format, only clients actually written
    meta = meta.assign(raw_only=meta.user.isin(raw_only).astype(int))
    meta = meta[meta.user.isin(kept)].rename(columns={"user": "building_id", "cnae": "category",
                                                      "group_id": "weather_group", "precision": "location_precision"})
    meta["category"] = meta.category.astype(int).astype(str)          # CNAE code as text (like primary_use)
    meta["country"] = "ES"
    meta["timezone"] = ES_TZ
    return meta


def combine():
    """Combined version: both data sets in one file with a source column; readings are read in chunks."""
    buildings = [pd.read_parquet(os.path.join(OUT, f"{src}_buildings.parquet")).assign(source=src)
                 for src in ["ashrae", "goiener"]]
    pd.concat(buildings)[BUILDING_COLS].to_parquet(os.path.join(OUT, "combined_buildings.parquet"), index=False)

    with pq.ParquetWriter(os.path.join(OUT, "combined_readings.parquet"), schema(COLUMNS)) as writer:
        for src in ["ashrae", "goiener"]:
            for batch in pq.ParquetFile(os.path.join(OUT, f"{src}_readings.parquet")).iter_batches(batch_size=CHUNK):
                df = batch.to_pandas().assign(source=src).reindex(columns=COLUMNS)   # missing columns -> empty
                writer.write_table(pa.Table.from_pandas(df, schema=writer.schema, preserve_index=False))


if __name__ == "__main__":
    # order: ASHRAE, GoiEner, then the combined version built from the files just written
    os.makedirs(OUT, exist_ok=True)
    a = ashrae()
    a[ASHRAE_BUILDING_COLS].to_parquet(os.path.join(OUT, "ashrae_buildings.parquet"), index=False)
    print("ASHRAE:", len(a), "budynków")
    g = goiener()
    g[GOIENER_BUILDING_COLS].to_parquet(os.path.join(OUT, "goiener_buildings.parquet"), index=False)
    print("GoiEner:", len(g), "klientów")
    combine()
    print("Zapisano wersję połączoną (combined_*.parquet)")

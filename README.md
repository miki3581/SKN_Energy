# SKN_energy – energy consumption data set (ASHRAE + GoiEner)

Hourly electricity consumption of non-residential buildings with weather and calendar features.
The data set is produced by `build_dataset.py` and the output goes to `data_out/`. I cleaned the data but did not
normalize it. Normalization is done by the modelling team.

## Sources and scope

| source | what | period | objects |
|---|---|---|---|
| ASHRAE GEPIII (Kaggle, `train.csv`) | electricity meters (meter 0) from sites 1 (London, UCL), 5 (Cardiff) and 12 (Dublin, UCD) | 2016 | 175 buildings (without building 740) |
| GoiEner (Zenodo, Quesada et al., *Scientific Data* 2024) | commercial clients with a CNAE code other than 9820 and 9810. Clients without CNAE are skipped | 2017-03 – 2022-06 | 4,950 clients |
| ERA5 via Open-Meteo | weather: all of it for GoiEner; for ASHRAE it fills gaps and provides precipitation and cloud cover | as above | – |

Among the 4,950 GoiEner clients there are two groups you need to know about:
- `quarter_hourly = 1` (22 clients): 15-minute meters. The :00 quarter is missing in the source data,
  so I estimate it as the mean of the neighbouring quarters (:45 of the current hour and :15 of the next one).
  All such hours have `imputed = 1`.
- `raw_only = 1` (1,132 clients, including 7 with `quarter_hourly = 1`): data taken from the raw `raw_pub` files, because the authors did not publish
  a cleaned (imp) version for them. These are mostly short series (from 2021–2022). Their gaps were not filled by the authors.

## Files (`data_out/`, Parquet format)

| file | one row = |
|---|---|
| `ashrae_buildings.parquet`, `goiener_buildings.parquet` | one building/client (metadata) |
| `ashrae_readings.parquet`, `goiener_readings.parquet` | one hour of one building/client |
| `combined_buildings.parquet`, `combined_readings.parquet` | the same as above, both sources in one file with a `source` column |

Columns that a given source does not have are empty (NaN) in the `combined_*` files.
`goiener_readings` is several GB, so read it by columns or in batches (`pyarrow.parquet.ParquetFile.iter_batches`).
Each row group in `goiener_readings` is one client.

## Column dictionary – readings (`*_readings`)

| column | type | unit | description |
|---|---|---|---|
| `source` | string | – | `ashrae` / `goiener` (only in `combined`) |
| `building_id` | string | – | building ID. ASHRAE: ASHRAE number, GoiEner: client hash |
| `timestamp` | timestamp (no time zone) | local time | start of the hour in the building's local time |
| `timestamp_utc` | timestamp UTC | UTC | the same hour in UTC. The pair (`building_id`, `timestamp_utc`) is unique |
| `kwh` | float64 | kWh | consumption in the given hour. NaN means missing data |
| `imputed` | int8 | 0/1 | 1 = the `kwh` value was filled in by me (details in the cleaning section) |
| `period` | string | – | GoiEner only: `pre` (until 2020-02-29), `in` (2020-03-01 – 2021-05-30), `post` (from 2021-05-31). The split comes from the GoiEner authors; I read the boundaries from their files |
| `air_temperature` | float64 | °C | air temperature |
| `dew_temperature` | float64 | °C | dew point temperature |
| `wind_direction` | float64 | ° | wind direction |
| `wind_speed` | float64 | m/s | wind speed |
| `sea_level_pressure` | float64 | hPa | sea level pressure |
| `precip_depth_1_hr` | float64 | mm | precipitation over the last hour (always from ERA5) |
| `cloud_cover_pct` | float64 | % | cloud cover (always from ERA5) |
| `weather_filled` | int8 | 0/1 | ASHRAE only: 1 = at least one station weather column filled from ERA5 |
| `hour` | int8 | 0–23 | hour (local time) |
| `day_of_week` | int8 | 0–6 | day of week, 0 = Monday |
| `month` | int8 | 1–12 | month |
| `is_holiday` | int8 | 0/1 | national or regional public holiday (`holidays` library: ENG/WLS, IE, ES + autonomous community) |

## Column dictionary – buildings (`*_buildings`)

| column | source | description |
|---|---|---|
| `building_id` | both | as in readings |
| `source` | combined | `ashrae` / `goiener` |
| `country`, `timezone` | both | GB/IE/ES, time zone (e.g. `Europe/Madrid`) |
| `category` | both | ASHRAE: `primary_use` (e.g. Education). GoiEner: CNAE code as text (e.g. `8411`) |
| `site_id` | ASHRAE | 1, 5 or 12 |
| `square_feet` | ASHRAE | floor area in ft² |
| `year_built`, `floor_count` | ASHRAE | often empty, I do not fill them |
| `province` | GoiEner | province |
| `contracted_tariff` | GoiEner | tariff (e.g. 2.0TD, 3.0TD, 6.1TD) |
| `p1` … `p6` | GoiEner | contracted power in kW for tariff periods P1…P6. For 2.0TD only p1 and p2 are filled |
| `weather_group` | GoiEner | ID of the ERA5 grid cell (0.25°) the weather was taken from |
| `location_precision` | GoiEner | `municipality` or `province`: precision of the location used for weather |
| `quarter_hourly` | GoiEner | 1 = 15-min meter (see above) |
| `raw_only` | GoiEner | 1 = data only from `raw_pub` (see above) |

## Cleaning and imputation

Common rule: **gaps up to 6 h are filled with linear interpolation; longer ones stay NaN.**

ASHRAE:
- Full grid: 2016 × every building. Missing hours have the value NaN.
- Runs of zeros lasting at least 24 h are treated as missing data and replaced with NaN.
- Weather from the ASHRAE stations. Wind direction is filled with the last known value and the other columns by interpolation, but only gaps up to 6 h.
  Longer gaps are filled from ERA5 (`weather_filled = 1`). Precipitation and cloud cover come entirely from ERA5.
- I treat ASHRAE timestamps as UTC. This is a hypothesis: the temperature peak falls around 14:00 and there is no gap at the DST change.
- Building 740 is excluded (`ASHRAE_EXCLUDE`) because it has a constant value of 0.0004 kWh for the whole year.

GoiEner:
- A reading that is negative or larger than 10 × max(p1..p6) is treated as a meter error and replaced with NaN.
- The authors' imputation in runs longer than 6 h is replaced with NaN. Shorter runs stay.
- `raw_only` clients with fewer than 720 hours with a reading (30 days) are skipped.
- Weather entirely from ERA5, joined on local time.
- DST change: the spring 02:00 hour does not exist, and the source data has the autumn 02:00 only once.
  Therefore `timestamp_utc` is missing 1 hour every autumn. This is expected.

## Known issues

- 58 GoiEner clients have only zeros or NaN, and 295 have more than 90% zeros.
- About 0.8% of GoiEner readings exceed max(p1..p6). Some are probably errors, but I do not remove them (I remove only those above 10×).
- 9 `raw_only` clients have more than 50% NaN, i.e. months-long holes in the middle of the series. They stay in the data set.
- Client `f4777380…` (15-min): besides the quarters it also has :00 readings on a different scale. I used the quarters.
- The GoiEner and ASHRAE periods do not overlap (2016 vs 2017–2022). The data sets are stacked, not joined on time.

## Handling NaN – rules for the modelling team

- **The full hourly grid stays.** I do not drop rows with NaN in `kwh`, so the spacing between rows is always 1 h.
- **Compute lags and rolling windows before `dropna()`**, separately for each `building_id` (`groupby`).
  Otherwise a "1 h back" lag may reach across a hole.
- Linear regression and neural networks do not accept NaN, so drop the rows or fill them after computing the features.
  Tree-based models (e.g. LightGBM, XGBoost) usually handle NaN on their own. Check this in the documentation of the library you use.
- `imputed`, `raw_only`, `quarter_hourly` and `weather_filled` are useful for filtering.

## Normalization

I do not normalize per building. Consumption differs between objects by several orders of magnitude
(from fractions of a kWh to hundreds of kWh per hour), so normalization has to be done for the specific model.

-- Observed daily weather (not forecasts). Forecasts stay in weather_forecasts;
-- mixing them would corrupt the forecast-accuracy evaluation that reads that table.
-- Latitude/longitude are intentionally not stored.
CREATE TABLE weather_observations (
    day TEXT NOT NULL,
    source TEXT NOT NULL,
    day_start INTEGER NOT NULL CHECK (day_start > 0),
    fetched_at INTEGER NOT NULL CHECK (fetched_at > 0),
    temperature_mean_c REAL,
    solar_mj_m2 REAL,
    wind_max_kmh REAL,
    PRIMARY KEY (day, source)
) WITHOUT ROWID;
CREATE INDEX idx_weather_observations_start ON weather_observations(day_start);

# Data freshness monitoring

Until now nothing told you when data stopped arriving: the API and both collectors
had no healthcheck and the backup service's `ALERT_WEBHOOK_URL` was empty. Three
independent layers now cover that.

## What is judged

The age of the newest observation per source, read from the local SQLite store
(read-only, no calls to devices or clouds). Thresholds are several collection
periods, so one slow cycle never alerts.

| Source | Newest value | Limit | Container |
|---|---|---|---|
| `emodul` | `telemetry_samples.observed_at` | 10 min | api |
| `thingspeak_temperatures_power`, `thingspeak_valve_pumps_fuel`, `thingspeak_fire` | `telemetry_samples.observed_at` | 20 min | thingspeak-collector |
| `fibaro_snapshot`, `fibaro_history` | `collector_state.updated_at` | 30 min | fibaro-collector |
| `emodul_alarms` | `collector_state.updated_at` | 60 min | api |
| `weather_observations` | `collector_state.updated_at` | 12 h | api |

A source with **no row yet is `unknown`, never stale** (fresh install, or a
migration not applied yet), so nothing alerts before data could have arrived. A
missing or **unreadable database is stale**. Manually entered refills are not
watched: they legitimately arrive rarely.

### Pola próbki eModul (zakres `fields`)

Same próbki mogą płynąć, a pojedyncze pola w nich znikać. Przykład z 11.12.2026
(12:43-14:24): moc kotła i temperatura podłogówki C1 pochodzą ze statystyk chmury eModul,
a nie z kafelków sterownika, więc gdy chmura zwracała puste serie, `emodul` był świeży,
a oba pola puste. Dlatego nie ma listy pól: wykrywamy **każde** pole próbki, które

- było w co najmniej połowie próbek z ostatnich 24 h (poza ostatnimi 30 min), oraz
- nie wystąpiło w żadnej próbce z ostatnich 30 min.

Takie pole trafia do `/api/health/data` jako źródło `emodul_field:<ścieżka>` (np.
`emodul_field:boiler_power_kw`) ze statusem `stale`, wiekiem od ostatniego wystąpienia
(przybliżonym, odniesienie jest co 10. próbką) i polską etykietą `label` (znane pola:
moc kotła, temperatura podłogówki C1, CO, spaliny, zewnętrzna, pokój, CWU, powrót; inne
pod ścieżką). Zero i `false` są wartościami. Pola obecne tylko czasami (poniżej połowy próbek)
nie są śledzone, a pola czasu (`*_at`) i listy są pomijane. Przy za małej historii (poniżej 30
próbek odniesienia) lub gdy milczy sam `emodul` (mniej niż 5 próbek w 30 min) nic nie
raportujemy: to wtedy zgłasza źródło `emodul`. Luka dłuższa niż okno odniesienia (ok. 12 h
przy połowie próbek) przestaje być raportowana.

Zakres `fields` **nie jest używany przez healthchecki Dockera** i nie trafia do tabeli
usługi backupu, więc luka nie oznacza kontenera jako `unhealthy` i nie wysyła webhooka. Widać ją
w `/api/health/data` (503), w plakietce stanu danych i w „Uwagach i ostrzeżeniach” na
ekranie Centrum kotłowni, po ok. 30 min od początku luki. Przy odtworzeniu na 14 dniach
danych produkcyjnych (od 27.11) zgłosiła wyłącznie dzisiejszą lukę, bez fałszywych alarmów.

## 1. Health endpoint

`GET /api/health/data` returns the per-source ages and `status` (`ok` / `stale`).
It answers **200 when ok and 503 when any source is stale**, so any uptime monitor
can alert on it. It exposes only source names and ages, no values.

## 2. Docker healthchecks

`api`, `thingspeak-collector` and `fibaro-collector` run
`python -m thermoflow_freshness <db> --scope <api|thingspeak|fibaro>` every 5 minutes
(3 retries, 10 minute start period). A stalled container shows as **unhealthy in
Portainer**. Docker only labels it; it does not restart it.

## 3. Alerts from the backup service

The backup service runs as a separate process and already has the webhook plumbing,
so it also watches the same thresholds (a test keeps both tables identical). It
posts a Discord-compatible message (`{"content": "ThermoFLOW dane: ..."}`):

- once when a source goes stale, with its age and limit;
- a reminder every 6 hours while it stays stale (`FRESHNESS_REMINDER_SECONDS`);
- a message when data flows again.

It never repeats on every check. Messages contain only source names and minutes.

**One manual step:** set `ALERT_WEBHOOK_URL` in the Portainer environment of the
`thermoflow-backup` stack (it is a secret, so it is never in the repository). Until
it is set nothing is sent; the same variable also enables the existing backup-failure
alerts. `FRESHNESS_ALERTS=false` switches the watcher off,
`FRESHNESS_INTERVAL_SECONDS` (default 300) sets the check period.

Both stacks (thermoflow and thermoflow-backup) need a redeploy for this to take effect.

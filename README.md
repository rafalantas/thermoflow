# ThermoFLOW

[![Build and publish images](https://github.com/rafalantas/thermoflow/actions/workflows/docker.yml/badge.svg?branch=main)](https://github.com/rafalantas/thermoflow/actions/workflows/docker.yml)

Nowoczesny panel do podglądu instalacji grzewczej z kotłem DEFRO i sterownikiem TECH/eModul. Pokazuje animowany schemat przepływu wody, obieg podłogowy z zaworem 3D, obieg grzejnikowy z zaworem 4D, zasobnik CWU oraz dostępne odczyty i stany sterownika.

Integracja z eModul działa tylko do odczytu. Dashboard nie steruje kotłem, pompami ani zaworami. Jeśli sterownik nie udostępnia danego odczytu, panel pokaże brak danych.

## Funkcje

- Animowany, responsywny schemat instalacji i przepływów.
- Temperatury oraz stany dostępne z kafelków eModul.
- Wykres historii temperatur i pozostałych serii eModul dla dnia, tygodnia, miesiąca i roku, z eksportem zaznaczonych serii do CSV.
- Stan pomp, wentylatora, podajnika, zaworu, zasobnika CWU i sterownika — zależnie od danych udostępnionych dla danego urządzenia.
- Tryb demonstracyjny bez tokenu eModul.
- Odczyt nazw sterowników i ich identyfikatorów przez `/api/modules`.
- Dwa obrazy Docker publikowane automatycznie w GitHub Container Registry (GHCR).

## Architektura

| Kontener | Rola | Dostęp |
| --- | --- | --- |
| `thermoflow-dashboard` | Nginx i interfejs WWW | Port `5001` na hoście |
| `thermoflow-dashboard-api` | Backend Python, odczyt eModul | Tylko wewnątrz sieci Docker |
| `thermoflow-fibaro-collector` | Historia HC3 w trybie wyłącznie GET | Tylko wewnątrz sieci Docker |
| `thermoflow-thingspeak-collector` | Backfill i przyrostowy zapis historii ThingSpeak do wspólnego SQLite | Tylko wewnątrz sieci Docker |
| `thermoflow-cloudflared` | Opcjonalny tunel Cloudflare | Profil Compose `cloudflare`, bez publikowania portu |

Przeglądarka łączy się z API przez Nginx. Token eModul pozostaje w środowisku kontenera API i nie jest wysyłany do przeglądarki. Tunel kieruje do Nginx; ścieżki `/api/...` dashboardu są dostępne przez ten sam adres, ale kontener API nie dostaje osobnego publicznego portu.

## Wdrożenie w Portainerze

Stack używa gotowych obrazów z GHCR. Workflow GitHub Actions publikuje je po każdym pushu do `main`:

- `ghcr.io/rafalantas/thermoflow-dashboard:latest`
- `ghcr.io/rafalantas/thermoflow-dashboard-api:latest`

1. W Portainerze wybierz **Stacks → Add stack → Git repository**.
2. Podaj repozytorium `https://github.com/rafalantas/thermoflow`, gałąź `main` i ścieżkę Compose `docker-compose.yml`.
3. Dodaj zmienną stacka `TECH_API_TOKEN` z aktualnym tokenem eModul.
4. Wdróż stack. Panel będzie dostępny pod `http://ADRES-DOCKERA:5001`.

### Dostęp przez Cloudflare Tunnel

Tunel jest opcjonalny i nie wymaga przekierowania portów na routerze. W Cloudflare utwórz tunel **Cloudflared**, skopiuj jego token, a następnie w Portainerze dodaj do zmiennych stacka:

- `CLOUDFLARE_TUNNEL_TOKEN` — token tunelu z Cloudflare.
- `COMPOSE_PROFILES` — wartość `cloudflare`, aby uruchomić kontener tunelu.

W konfiguracji tunelu dodaj **Public Hostname** dla swojej domeny i ustaw usługę na `http://thermoflow:80`. To wewnętrzny adres serwisu dashboardu w sieci Compose. Ustaw też w Cloudflare Access regułę logowania (np. dozwolone adresy e-mail), żeby dashboard i jego ścieżki API nie były publicznie dostępne dla każdego. Po zapisaniu zmian zaktualizuj stack w Portainerze; kontener `thermoflow-cloudflared` połączy się z Cloudflare. Port `5001` pozostaje dostępny lokalnie tak jak wcześniej.

Nie kieruj tunelu na API, Docker Engine ani Portainera. Ten stack udostępnia przez tunel tylko interfejs dashboardu wraz z jego wymaganym proxy API.

Jeśli obrazy GHCR są prywatne, dodaj GHCR w Portainerze jako registry z prawem pobierania pakietów. Nie umieszczaj tokenu eModul w repozytorium, pliku Compose ani w kodzie strony.

### Wybór sterownika

Domyślnie backend wybiera pierwszy sterownik z konta eModul. Aby wskazać konkretny, otwórz `http://ADRES-DOCKERA:5001/api/modules` i skopiuj jego `udid` do zmiennej stacka `TECH_MODULE_ID`. Zapisz stack ponownie, aby odtworzyć kontener API z wybranym sterownikiem.

### Aktualizacje obrazów

Po pushu GitHub Actions buduje i publikuje obrazy. Jeśli Portainer nie może być osiągnięty z internetu, workflow nie może sam wywołać jego webhooka. W takim układzie ręcznie wybierz stack i użyj **Pull and redeploy** / **Update the stack** z pobraniem najnowszych obrazów.

Automatyczne wdrażanie bez publicznego dostępu do Portainera można skonfigurować na dwa sposoby:

- **Portainer Business Edition:** GitOps z pollingiem repozytorium i ponownym pobieraniem obrazów.
- **Portainer Community Edition:** self-hosted GitHub Actions runner w tej samej sieci co Portainer, który uruchomi webhook lokalnie. Repozytorium jest publiczne, dlatego runner powinien wykonywać wyłącznie zaufany proces wdrożeniowy.

Obecny workflow obsługuje opcjonalny sekret `PORTAINER_WEBHOOK_URL`. Używaj go tylko wtedy, gdy GitHub Actions rzeczywiście może połączyć się z adresem webhooka. Samo ustawienie sekretu nie zapewni dostępu do prywatnej sieci.

## Uruchomienie lokalne

Wymagane: Docker z Compose.

1. Skopiuj `.env.example` do `.env`.
2. Ustaw `TECH_API_TOKEN`; opcjonalnie ustaw `TECH_MODULE_ID`.
3. Zbuduj i uruchom usługi:

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build -d
```

Panel: `http://localhost:5001`.

Zatrzymanie usług:

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml down
```

## API

| Ścieżka | Zastosowanie |
| --- | --- |
| `/api/health` | Status konfiguracji i połączenia |
| `/api/thermoflow/data-readiness?days=30` | Read-only audyt wspólnego SQLite: zakresy i źródła telemetrii, historia ThingSpeak, kolektory, integralność i gotowość ML; zakres 1–90 dni. |
| `/api/status` | Bieżące dane sterownika używane przez dashboard |
| `/api/statistics?period=day\|week\|month\|year` | Historia ThingSpeak do wykresów i CSV |
| `/api/history?hours=12&step=120&series=thermoflow-valve4d` | Historia ThingSpeak z filtrem serii, oknem 1–24 h, opcjonalnym próbkowaniem i gotową analizą cykli palnika oraz ochrony powrotu |
| `/api/modules` | Nazwy, identyfikatory i wersje sterowników na koncie |
| `/api/diagnostics` | Odczyty diagnostyczne eModul: kafelki, kompletna struktura stref, dostępność menu MU/MI/MS/MP oraz podsumowanie serii statystyk |
| `/api/fuel/stats?days=30` | Zużycie peletu: okresy między dosypkami, stopniodni, kg na stopniodzień, szacunek dzienny z mocy palnika |
| `/api/fuel/summary` | Podsumowanie do karty „Zużycie peletu”: ostatnie 7 dni, kg na stopniodzień, czas od dosypki i szacowany stan zasobnika |
| `/api/fuel/telemetry-audit` | Narzędzie administratora, bez panelu w GUI (przycisk w przeglądarce nie mógł działać: start wymaga tokenu, którego przeglądarka nie ma). `POST` z nagłówkiem `X-Api-Token` uruchamia w tle audyt jakości surowych danych ThingSpeak (odpytuje ThingSpeak bezpośrednio, do 45 zapytań przy 14 dniach); `GET` zwraca stan i wynik ostatniego audytu (`never_run`, `running`, `completed`, `failed`). Nie zmienia danych ani modelu. |
| `/api/fuel/daily?days=60` | Zużycie w pełnych dobach z licznika podajnika obok temperatury, promieniowania słonecznego i wiatru (Open-Meteo), odchyłka od modelu domu oraz stan modelu dobowego |
| `/api/fuel/refills` | Lista dosypek z kanału ThingSpeak „Pelet” |
| `POST /api/fuel/refill` | Dodanie dosypki `{"kg": 30}` lub `{"bags": 2}`, opcjonalnie `ts` i `note`; wymaga nagłówka `X-Api-Token` |
| `DELETE /api/fuel/refill/<id>` | Anulowanie błędnej dosypki (ThingSpeak nie usuwa pojedynczych wpisów); wymaga `X-Api-Token` |

Osobny kontener `thermoflow-thingspeak-collector` pobiera surowe feedy GET z dwóch głównych kanałów ThingSpeak oraz skonfigurowanych kanałów ognia i dosypek. Pierwszy backfill obejmuje domyślnie 14 dni (konfigurowalne 1–30), w dwudniowych porcjach; odpowiedzi osiągające limit 8000 rekordów są automatycznie dzielone na mniejsze przedziały. Kolektor zachowuje oryginalne znaczniki czasu i identyfikatory wpisów, zapisuje surowe feedy z oznaczeniem kanału do `telemetry_samples`, a dosypki dodatkowo do istniejącego `refill_events`. Checkpointy i nakładka 120 sekund pozwalają bezpiecznie wznowić pracę po restarcie; ponowny odczyt nie nadpisuje istniejących wpisów. Kolektor używa wyłącznie kluczy Read API, nie kluczy zapisu. Dane Fibaro pozostają osobnym, niezmienianym archiwum zdarzeń w tej samej bazie SQLite.

Backend pobiera dane eModul w tle co około 30 sekund; odpowiedź jest buforowana przez 20 sekund. Nowe próbki wysyłane są do dwóch kanałów ThingSpeak co 40 sekund (minimum 35 s), bez zapisywania historii na dysku Raspberry Pi. Wykres i CSV korzystają wyłącznie z ThingSpeak. Kanały muszą być prywatne lub publiczne z odpowiednimi kluczami odczytu; każde pole należy włączyć i nazwać zgodnie z listą poniżej. ThingSpeak zwraca starsze dane w agregowanych przedziałach: 10 minut dla miesiąca i 4 godziny dla roku; dlatego szczegóły przełączeń pomp najlepiej analizować dla krótszych zakresów. CSV używa separatora `;`, polskich przecinków dziesiętnych oraz czasu lokalnego `Europe/Warsaw` i odpowiadającego mu czasu UTC ISO 8601. Kolektor historii uzupełnia SQLite o wpisy, które faktycznie istnieją w skonfigurowanych kanałach i mieszczą się w zakresie backfillu; nie odtworzy pomiarów sprzed utworzenia kanału.

Endpoint diagnostyczny pobiera dane bezpośrednio z eModul na żądanie. Oprócz kafelków i ich surowych parametrów zwraca całą strukturę `zones` (w tym `system`, `globalSchedules` i `controllerParameters`), wykryte pozycje menu MU/MI/MS/MP z informacją, które menu konto może odczytać, oraz zwarte podsumowanie serii statystyk. Pełne próbki zapisane w ThingSpeak są dostępne przez `/api/history?hours=12`. `hours` przyjmuje 1–24; alternatywnie można podać dokładne `start` i `end` w ISO 8601 (zakres maksymalnie 24 h). Parametr `series` filtruje serie, a `step=120` łączy je w przedziały 120-sekundowe: temperatury i moc są uśredniane, zaś nastawy, otwarcie, pompy i paliwo zachowują ostatnią wartość z przedziału. `step` może wynosić 60–3600 sekund. Domyślny format `compact` jest bezstratny: serie pomiarowe zawierają punkt `[unix_timestamp_seconds, value]` tylko przy zmianie wartości (wartość obowiązuje do następnego punktu) oraz ostatnią próbkę, a pompy są zwracane jako przedziały pracy `intervals: [[start, koniec], ...]` z łącznym czasem `on_minutes`. Każda seria ma `summary` (min, max, średnia, pierwsza i ostatnia wartość). `format=full` zwraca wszystkie próbki jak wcześniej. Zakresy dłuższe niż 12 h bez `step` są automatycznie łączone w przedziały 120 s (`step_automatic: true`), żeby cała doba mieściła się w jednej odpowiedzi. Blok `analysis` (wyłączany `analysis=0`) zawiera przebiegi palnika (start, koniec, minuty, maksymalna moc) oraz cykle ochrony powrotu: czas czekania na minimalnym otwarciu, czas otwierania do 80%, zimną przerwę liczoną do chwili, gdy temperatura zaworu 4D wraca do zadanej minus 5 K, minimalny powrót i stan pompy podłogówki, a także średnie zimne przerwy z włączoną i wyłączoną podłogówką. Alias `thermoflow-valve4d` wybiera temperaturę zaworu, otwarcie, powrót i zadaną po korekcie; działają też aliasy `valve-opening`, `return` i `setpoint`. Kolejność serii: zawór 4D, temperatura zewnętrzna i pokoju, kocioł, podłogówka i CWU, na końcu pompy i paliwo; zerowe odczyty temperatury pokoju są pomijane, a duplikaty łączone po serii i czasie. Menu serwisowe lub producenta może być niedostępne bez kodu albo na koncie użytkownika; diagnostyka pokaże wtedy błąd dostępności zamiast zakładać, że dane istnieją. Przy diagnozowaniu brakujących czujników otwórz `http://ADRES-DOCKERA:5001/api/diagnostics`.

## Konfiguracja

| Zmienna | Wymagana | Opis |
| --- | --- | --- |
| `TECH_API_TOKEN` | Tak dla danych live | Token Bearer eModul. Bez niego dashboard działa w trybie demo. |
| `TECH_MODULE_ID` | Nie | `udid` sterownika wybranego z `/api/modules`. Puste pole wybiera pierwszy sterownik. |
| `CLOUDFLARE_TUNNEL_TOKEN` | Nie | Token Cloudflare Tunnel; używany tylko przy aktywnym profilu `cloudflare`. |
| `COMPOSE_PROFILES` | Nie | Ustaw `cloudflare`, aby uruchomić opcjonalny kontener tunelu. |
| `THINGSPEAK_CHANNEL_IDS` | Tak dla historii | Dwa identyfikatory kanałów, oddzielone przecinkiem, w kolejności: temperatury i moc, zawór/pompy i paliwo. |
| `THINGSPEAK_WRITE_KEYS` | Tak dla historii | Dwa klucze Write API w tej samej kolejności co kanały. Sekret Portainera. |
| `THINGSPEAK_READ_KEYS` | Nie | Dwa klucze Read API w tej samej kolejności. Dla kanałów publicznych można zostawić puste. |
| `THERMOFLOW_THINGSPEAK_HISTORY_DAYS` | Nie | Zakres pierwszego backfillu; domyślnie 14 dni, dopuszczalne 1–30. |
| `THERMOFLOW_THINGSPEAK_INITIAL_START` | Nie | Opcjonalny początek backfillu jako UTC Unix timestamp; ma zastosowanie przy pierwszym uruchomieniu lub dodaniu nowego kanału. |
| `THERMOFLOW_THINGSPEAK_INTERVAL_SECONDS` | Nie | Odstęp cyklu kolektora; domyślnie 300 sekund. |
| `THERMOFLOW_THINGSPEAK_REQUEST_INTERVAL_SECONDS` | Nie | Minimalny odstęp między żądaniami GET; domyślnie 15 sekund. |
| `THERMOFLOW_BURNER_REFRESH_ENABLED` | Nie | Automatyczne odświeżanie modelu czasu cyklu palnika z lokalnej historii FIRE (raz na dobę, bez ruchu sieciowego, tylko tryb cienia); domyślnie włączone. `false` wyłącza. |
| `THERMOFLOW_BURNER_MIN_GAIN` | Nie | Minimalny względny zysk MAE modelu nad najlepszym punktem odniesienia na holdoutcie, żeby model został zarejestrowany; domyślnie 0,15. |
| `THINGSPEAK_FIRE_WRITE_KEY` | Wymagany dla zapisu czujnika ognia | Klucz Write API osobnego kanału czujnika ognia. |
| `THINGSPEAK_FIRE_READ_KEY` | Nie | Klucz Read API kanału czujnika ognia, jeśli kanał jest prywatny. |
| `THINGSPEAK_WRITE_INTERVAL_SECONDS` | Nie | Odstęp zapisu; domyślnie 40 sekund, minimum 35. |
| `THINGSPEAK_FIRE_CHANNEL_ID` | Nie | Osobny kanał ThingSpeak na stan i jasność czujnika ognia; nie zmienia dwóch dotychczasowych kanałów. |
| `THINGSPEAK_FUEL_CHANNEL_ID` | Nie | Osobny kanał ThingSpeak na dosypki peletu. Bez niego endpointy `/api/fuel/*` zwracają pustą listę dosypek. |
| `THINGSPEAK_FUEL_WRITE_KEY` | Dla dosypek | Klucz Write API kanału „Pelet”. Sekret Portainera. |
| `THINGSPEAK_FUEL_READ_KEY` | Nie | Klucz Read API kanału „Pelet”, jeśli kanał jest prywatny. |
| `FUEL_API_TOKEN` | Dla dosypek | Token wymagany w nagłówku `X-Api-Token` przy dodawaniu i anulowaniu dosypek, np. wynik `openssl rand -hex 24`. |
| `ALERT_WEBHOOK_URL` | Nie | Adres webhooka zgodnego z Discordem (tylko `https`). Gdy ustawiony, API co 5 minut wysyła alerty o piecu: nowy alarm sterownika (np. „Brak ognia w rozpalaniu”) i cykl ze spalinami powyżej 160 °C albo CO blisko ochrony kotła. Dodatkowo przypomina o dosypce peletu: raz na okres między dosypkami, gdy do rezerwy 15% zostaje 1,5 doby lub mniej (z dopiskiem „dosyp najpóźniej…”), i drugi raz, gdy zapas spadnie poniżej rezerwy; w nocy (22:00–7:00) przypomnienie czeka do rana. Wysyła też alert, gdy z próbek pieca znika jedno pole, choć reszta danych przychodzi (np. moc kotła albo temperatura CO od ponad 30 minut), oraz jedną wiadomość o jego powrocie. Pierwszy przebieg tylko ustawia punkt odniesienia dla alarmów i cykli (historii nie wysyła). Usługa backupu używa tego samego adresu do alertów o nieświeżych źródłach danych i awarii kopii. |
| `BRIEFING_WEBHOOK_URL` | Nie | Osobny adres webhooka zgodnego z Discordem (tylko `https`) dla porannego briefingu. Gdy ustawiony, API raz na dobę od 8:45 (Europe/Warsaw) wysyła jedną wiadomość: temperatury CO i powrotu oraz liczbę rozpaleń z wczoraj, zużycie peletu i stan zasobnika, liczbę alarmów sterownika i stan backupu. Dzień ostatniej wysyłki jest w bazie, więc restart nie powtarza briefingu. |
| `PELLET_WEBHOOK_URL` | Nie | Webhook zgodny z Discordem (tylko `https`) dla kanału z pelletem. Raz na dobę od 8:50 (Europe/Warsaw) API wysyła raport: zużycie wczoraj z licznika na tle modelu dobowego, stan zasobnika (kg, %, doby do rezerwy i zakres), prognoza zużycia na 7 i 30 dni (z workami) oraz ostatnia dosypka. Dodatkowo wiadomość „Nowa dosypka: X kg” po zmianie ostatniej dosypki (pierwszy przebieg tylko ustawia punkt odniesienia) i kopia przypomnień o dosypce z alertów (ta kopia wymaga też ustawionego `ALERT_WEBHOOK_URL`). Dzień wysyłki jest w bazie, więc restart nie powtarza raportu. |
| `KOTLOWNIA_REPORT_WEBHOOK_URL` | Nie | Webhook zgodny z Discordem (tylko `https`) dla raportu kotłowni. Raz na dobę od 20:00 (Europe/Warsaw): doba od północy do teraz, czyli CO średnia i maks., powrót średni i minuty poniżej 55 °C, spaliny maks., rozpalenia i cykle, moc średnia i maks., pelet dotąd na tle modelu, alarmy sterownika z nazwami, ostrzeżenia z cykli oraz porównanie z wczoraj. Brak danych daje linię „brak danych”. Ten sam webhook dostaje w niedzielę od 18:00 podsumowanie ostatnich 7 pełnych dób: pelet łącznie i średnio na dobę z różnicą względem modelu, rozpalenia, spaliny maks., powrót poniżej 55 °C, alarmy sterownika, stan zasobnika i prognozę. |
| `FUEL_PRICE_PLN_PER_TON` | Nie | Cena peletu w zł za tonę; gdy podana, tabela zużycia w zakładce Praca kotła pokazuje koszt tygodnia. Bez niej koszt jest pomijany. |
| `PELLET_KWH_PER_KG` | Nie | Kaloryczność peletu w kWh/kg (domyślnie 4,8; u nas 4,6, jak w sterowniku). Używa jej silnik zużycia do zapasowego szacunku z mocy palnika i do „ciepła użytecznego na stopniodzień” (razem z `BOILER_EFF`, domyślnie 0,88) oraz tabela efektywności w zakładce Praca kotła. Model domu, model dobowy i prognozy liczą się z kilogramów z licznika i od niej nie zależą. |
| `FUEL_KWH_PER_KG` | Nie | Opcjonalne nadpisanie kaloryczności peletu (kWh/kg) tylko dla tabeli efektywności w zakładce Praca kotła. Gdy pusta, tabela używa `PELLET_KWH_PER_KG`, więc zwykle wystarczy ustawić jedną zmienną (u nas 4,6, jak w sterowniku). |
| `FUEL_LAT`, `FUEL_LON` | Dla pogody | Współrzędne domu (Open-Meteo: stopniodni, prognoza planowania, pogoda obserwowana). **Brak wartości domyślnych**: repozytorium jest publiczne. Bez nich funkcje pogodowe są wyłączone, a planowanie pokazuje komunikat o braku współrzędnych. Współrzędne nigdy nie są zwracane przez API. |
| `FUEL_LOCATION_NAME` | Nie | Etykieta w panelu planowania (publiczna). Domyślnie „Lokalizacja domu”; ustaw nazwę tylko, jeśli chcesz ją pokazywać. |
| `FUEL_COUNTER_EPOCH` | Nie | Chwila zmiany wydajności podajnika (ISO 8601, bez strefy to czas lokalny). Domyślnie `2026-11-13T18:27:00+01:00`. Współczynnik kg na 1 % licznika jest kalibrowany osobno dla okresów przed i po niej. |
| `PELLET_HOPPER_KG` | Nie | Pojemność zasobnika w kg do karty w dashboardzie. Domyślnie 228 kg (Gamma 40 wg instrukcji, gęstość nasypowa 0,6 kg/dm³). |
| `HDD_BASE` | Nie | Temperatura bazowa stopniodni tylko do czasu, aż model domu ma 4 okresy do dopasowania (domyślnie 14 °C). Potem baza jest dopasowywana z dosypek. |
| `FUEL_HDD_BASE_FIXED` | Nie | Opcjonalna stała temperatura bazowa stopniodni (8–22 °C, np. `15.5`). **Puste (domyślnie) = baza dopasowywana z dosypek z zakresu 12,0–16,5 °C, więc zmienia się po kolejnych dosypkach**; aktualną wartość pokazują `hdd_base` w `/api/fuel/summary` i `/api/fuel/stats` oraz stopka karty. Wszystkie wskaźniki kg na stopniodzień (karta, `/api/fuel/summary`, `/api/fuel/stats`, okresy, doby) liczą się przy tej samej bazie. Po ustawieniu stałej bazy model dopasowuje przy niej tylko stałą część i kg na stopień, a dopasowanie bazy jest podawane informacyjnie (`model.best_fit_balance_temp`). Wartość `off`/`auto` przywraca bazę dopasowywaną. |
| `PELLET_HOPPER_RESERVE_PERCENT` | Nie | Rezerwa, do której karta liczy czas; domyślnie 15% (zalecane minimum z instrukcji). |
| `PELLET_BAG_KG` | Nie | Masa worka przy dodawaniu dosypki przez `bags`; domyślnie 15 kg. |
| `PORTAINER_WEBHOOK_URL` | Nie | Sekret GitHub Actions do wywołania webhooka po publikacji obrazów; wymaga osiągalnego adresu z runnera. |

### Pola kanałów ThingSpeak

W obu kanałach włącz pola i nadaj im poniższe nazwy. Zmienne `THINGSPEAK_CHANNEL_IDS`, `THINGSPEAK_WRITE_KEYS` oraz `THINGSPEAK_READ_KEYS` muszą zachować tę samą kolejność kanałów.

| Kanał | Pola 1–8 |
| --- | --- |
| 3566081 · Temperatury i moc | Temperatura CO (°C), Temperatura CWU (°C), Temperatura spalin (°C), Temperatura zewnętrzna (°C), Temperatura pokoju (°C), Temperatura podłogówki (C1), Temperatura zaworu 4D (°C), Moc chwilowa pieca (kW) |
| 3566084 · Zawór, pompy i paliwo | Zadana zaworu 4D po korekcie (°C), Otwarcie zaworu 4D (%), Temperatura powrotu (°C), Pompa zaworu 4D (0/1), Pompa podłogowa (0/1), Pompa CWU (0/1), Pompa cyrkulacyjna (0/1), Zapas paliwa (%) |

Dodatkowy, opcjonalny kanał czujnika ognia (ID z `THINGSPEAK_FIRE_CHANNEL_ID`, klucz z `THINGSPEAK_FIRE_WRITE_KEY`): Field 1 `fire_detected` (0 = brak płomienia, 1 = płomień), Field 2 `fire_brightness` (jasność z eModul). Zapis odbywa się w tym samym interwale co pozostała telemetria. Wartość `0` jasności jest zapisywana; brak odczytu pozostaje pustym polem. Kanał nie jest wymagany do działania obecnej telemetrii.

Zadana zaworu 4D po korekcie jest wyliczana jako wartość `setTemp` plus podpisana korekta `setTempCorrection`; korekta dodatnia podwyższa, a ujemna obniża temperaturę. W Portainerze ustaw dokładnie dwa ID oraz dwa klucze zapisu w tej samej kolejności, bez spacji. Dla prywatnych kanałów ustaw również dwa klucze odczytu. Nie dodawaj starego kanału 3566098. Klucze API nie powinny trafiać do repozytorium ani do rozmowy. W ThingSpeak ustaw interwał aktualizacji kanału na co najmniej 40 sekund.

### Zużycie peletu

Wpisy dosypek oddalone o mniej niż 30 minut są scalane w jedną dosypkę (suma kg, czas ostatniego wpisu), np. 6 kg i 84 kg dodane w odstępie kilkunastu sekund to jedna dosypka 90 kg; `/api/fuel/refills` zwraca scaloną listę z polem `ids` (wpisy składowe), a `DELETE /api/fuel/refill/<id>` anuluje pojedynczy wpis. Dosypki są zapisywane w osobnym kanale ThingSpeak „Pelet”, bez zapisu na dysk Raspberry Pi. Kanał ma trzy pola: Field 1 `kg`, Field 2 `notatka`, Field 3 `anulowany_wpis`. Darmowe konto ThingSpeak przyjmuje jeden zapis na 15 sekund na kanał; przy zbyt szybkim kolejnym wpisie API zwraca HTTP 429.

Założenie: przy każdej dosypce zasobnik jest uzupełniany do tego samego poziomu, więc ilość dosypana jest zużyciem od poprzedniej dosypki. Pierwsza dosypka jest punktem startowym. Ze wszystkich okresów między dosypkami dopasowywany jest model domu: kg na dobę = stała część (CWU, cyrkulacja i straty niezależne od pogody) + kg na każdy stopień poniżej temperatury granicznej. Temperatura graniczna jest wybierana z zakresu 12–16,5 °C tak, żeby model najlepiej pasował do danych (wymaga co najmniej 4 okresów; do tego czasu baza wynosi `HDD_BASE`, domyślnie 14 °C). Karta pokazuje kg na stopniodzień samego ogrzewania, czyli po odjęciu stałej części, więc wskaźnik można porównywać między miesiącami i sezonami. Dla dni sprzed kanału temperatur Open-Meteo jest korygowane o średnią różnicę względem czujnika sterownika, liczoną z pełnych dób, w których są oba źródła. Czas do rezerwy zasobnika jest liczony z prognozy pogody na 7 dni i modelu domu. Obok wartości środkowej `hopper.days_to_reserve_range` podaje przedział [najwcześniej, najpóźniej] z dwóch jawnych źródeł niepewności: rozbieżności oszacowań zużycia od dosypki (licznik, palnik, model) i błędu modelu dobowego (`rmse_loo`, ograniczonego do 50% tempa); `hopper.days_range_basis` mówi, które z nich zadziałały. Bez żadnego z nich (jedno oszacowanie i brak modelu dobowego) przedział jest `null`, a dashboard pokazuje samą wartość środkową. Po zebraniu co najmniej 30 pełnych dób z licznika podajnika backend dopasowuje też model dobowy i sprawdza, czy suma promieniowania słonecznego i wiatr (iloczyn maksymalnej prędkości wiatru i stopniodni) poprawiają prognozę. Czynnik zostaje tylko wtedy, gdy zmniejsza błąd prognozy dla dób pominiętych przy dopasowaniu (walidacja LOO) o co najmniej 3% i ma fizycznie sensowny znak; wtedy prognoza zużycia i czas do rezerwy uwzględniają prognozę słońca i wiatru. Dla każdego okresu między dosypkami `/api/fuel/stats` liczy stopniodni dla temperatury granicznej budynku, kg na dobę, kg na stopniodzień oraz część grzewczą (`heating`). Temperatura zewnętrzna pochodzi z pierwszego kanału ThingSpeak, a dla dni sprzed jego utworzenia z archiwum Open-Meteo. Zużycie bieżące jest liczone przede wszystkim z licznika zapasu sterownika (czas pracy podajnika, pole 8 drugiego kanału), skalibrowanego w kg na 1 % do sumy dosypek z całego przedziału z danymi licznika; resety licznika do 100 % są pomijane, a moment resetu nie musi pokrywać się z dosypką. Rezerwą jest energia z serii mocy chwilowej, kalibrowana tak samo z całego przedziału, a potem model domu. Latem, przy znikomych stopniodniach, wskaźnik kg na stopniodzień nie ma sensu, a zużycie odpowiada głównie przygotowaniu CWU. Karta „Zużycie peletu” w dashboardzie odświeża się co 5 minut i pokazuje zużycie z ostatnich 7 dób, kg na stopniodzień z ostatnich dosypek, czas od ostatniej dosypki oraz szacowaną ilość w zasobniku z czasem do rezerwy 15% (zalecane minimum z instrukcji kotła; przy pustym zasobniku płomień gaśnie, a sterownik zgłasza nieudane rozpalenie, które trzeba skasować ręcznie); kafelek zmienia kolor, gdy do rezerwy zostaje mniej niż doba; karta jest ukryta, gdy kanał „Pelet” nie jest skonfigurowany. Agregaty dzienne są trzymane w pamięci. Po starcie kontenera cache dla karty „Zużycie peletu” jest rozgrzewany w tle (równolegle, kilka minut przy pełnej historii), a `/api/fuel/summary` odpowiada od razu: ostatnim wynikiem albo `{"configured": true, "warming": true}`, po czym dashboard ponawia zapytanie co 15 s, więc nginx nie zwraca 504. Kolejne odświeżenia (co 60 s) też liczą się w tle.

Po zmianie wydajności podajnika (`FUEL_COUNTER_EPOCH`) współczynnik kg na 1 % licznika jest liczony osobno: „stary” z okresów między dosypkami kończących się przed epoką, „nowy” z okresów zaczynających się po niej (okres obejmujący epokę nie kalibruje żadnego z nich). `counter_calibration` w `/api/fuel/summary`, `/api/fuel/stats` i `/api/fuel/daily` ma pola `old`, `new`, `collecting` i `message`, a pola najwyższego poziomu opisują współczynnik obowiązujący teraz. Korekta Open-Meteo do czujnika sterownika (średnia różnica z dób z obu źródeł) jest od 14 dób zamrożona i przeliczana raz w tygodniu, a nie przy każdym zapytaniu (`om_offset.frozen`); krótsza historia przelicza się co godzinę. Dzięki temu stopniodni i model domu nie przesuwają się od drobnych zmian prognoz Open-Meteo. Okres obejmujący epokę (od dosypki przed nią do pierwszej po niej) jest rozdzielany: część przed epoką liczona starym współczynnikiem, a reszta dosypanych kg przypisana części po epoce, z czego wychodzi oszacowanie nowego współczynnika (`counter_calibration.span`, niepewność ok. ±10 %, wymaga spadku licznika po epoce o co najmniej 10 pp). Dopóki nie ma pełnego okresu między dosypkami po epoce, licznik używa tego oszacowania, a gdy go jeszcze nie ma, wartości tymczasowej 3,4 kg na 1 % (±10 %). Karta oznacza to jako szacunek („kalibracja licznika po zmianie podajnika: zbieranie danych, tymczasowo 3,40 kg/% (szacunek, ±10%)” albo „szacunek z okresu obejmującego zmianę podajnika”; źródło „licznik podajnika (szacunek)”). `counter_calibration.new_effective` mówi, który współczynnik obowiązuje po epoce i skąd pochodzi. Moc palnika ma osobną kalibrację przed i po epoce (`calibration.old` i `calibration.new`); do pierwszego pełnego okresu po epoce obowiązuje oczekiwany współczynnik 0,94, także oznaczony jako szacunek. Doby w `/api/fuel/daily` używają współczynnika właściwego dla danej doby (`counter_regime`: `old`, `new`, `epoch`; `estimate: true` dla doby ze współczynnikiem tymczasowym), doba ze zmianą podajnika jest pomijana, a model dobowy nie uczy się na dobach-szacunkach. Model dobowy sprawdza też bezwładność budynku: kandydat `t_lag` = 0,6 × średnia temperatura doby + 0,4 × średnia temperatura poprzedniej doby, ze stopniodniami `hdd_lag` przy tej samej bazie co pozostałe wskaźniki (15,5 °C). Wiersze w `/api/fuel/daily` mają pola `t_lag` i `hdd_lag`. Kandydat (sam albo ze słońcem i wiatrem) zostaje tylko wtedy, gdy zmniejsza błąd prognozy dla dób, których model nie widział (LOO), o co najmniej 3 % i ma sensowny znak; wtedy `daily_model` ma `terms` z `hdd_lag`, `temperature_term: "t_lag"` i `lag_weights`, a prognoza zużycia na karcie liczy dzień z temperatury doby i wczorajszej. `daily_model.candidates` pokazuje błąd LOO wszystkich sprawdzonych kandydatów.

Gdy model dobowy jest aktywny, `/api/fuel/daily` dodaje do każdej doby `daily_model_kg` i `daily_residual_kg` (model z bezwładnością, słońcem i wiatrem, obok `model_kg` z modelu domu, który widzi tylko temperaturę), a wykres w panelu paliwa pokazuje model dobowy. Model podaje też zakres pogody z danych uczących (`wind_range_kmh`, `solar_range_mj`). Plan paliwa dla "Dziś" i "7 dni" dostaje widełki `kg_low`/`kg_high` (typowy błąd modelu dobowego na nieznanych dobach, dla tygodnia pierwiastek z liczby dób), a doby z prognozowanym wiatrem powyżej 110% maksimum z uczenia są oznaczone `low_confidence`, bo model ekstrapoluje. Miesiąc i sezon widełek nie mają, bo opierają się na normach klimatu. Widełki nigdy nie są węższe niż błąd, jaki prognozy realnie miały: z archiwum prognoz i licznika liczona jest typowa pomyłka prognozy na następną dobę (1,25 × średni błąd bezwzględny z ostatnich 30 dób, od 7 ocenionych dób), a podstawa jest w `planning.band_basis` i w podpowiedzi karty planowania.

Historię dosypek można jednorazowo zaimportować skryptem `tools/import_refills.py` z pliku z wierszami `DD.MM.YYYY<TAB>kg` (wiersze w innym formacie są pomijane):

```bash
export THINGSPEAK_FUEL_CHANNEL_ID=...
export THINGSPEAK_FUEL_WRITE_KEY=...
python3 tools/import_refills.py dosypki.txt          # podgląd
python3 tools/import_refills.py dosypki.txt --send   # zapis do ThingSpeak
```

Import wykonaj przed pierwszym wpisem dodanym przez API. Nowe dosypki najwygodniej dodawać Skrótem w iOS: „Poproś o dane wejściowe” (liczba) → „Pobierz zawartość URL” z metodą POST na `https://TWOJA-DOMENA/api/fuel/refill`, nagłówkami `X-Api-Token` i `Content-Type: application/json` oraz treścią JSON `kg` = dane wejściowe → „Pokaż powiadomienie”.

### Porównanie pracy kotła przed i po zmianie ustawień

`tools/boiler_regime_report.py` porównuje dwa okresy z lokalnej bazy (tylko odczyt, źródło `emodul`): rozpalenia na dobę, czas płomienia, udział stopni mocy, czas z CO poniżej 66 °C i powrotem poniżej 55 °C, CO przy gaśnięciu, przerwy między cyklami i szczyty spalin. Czas podaje się lokalny (Europe/Warsaw) albo ISO z przesunięciem strefy:

```bash
python3 tools/boiler_regime_report.py --db /mnt/thermoflow/db/thermoflow.sqlite3 \
  --before "2026-12-01 16:05" "2026-12-04 19:10" --after "2026-12-04 19:10" "2026-12-08 12:00"
```

Wynik jest doradczy: wskazuje zależności, nie dowodzi przyczyny (pogoda, krótka próba i inne zmiany ustawień mieszają wynik), a przy okresie krótszym niż 2 doby raport to zaznacza. Te same obliczenia (`thermoflow_boiler_regime.py`) dają doradcze flagi anomalii cykli: twarde progi (spaliny powyżej 160 °C, CO blisko ochrony kotła 85 °C) oraz odchylenia od zwykłych cykli, dopiero od 20 cykli odniesienia.

### Dziennik zmian ustawień kotła i porównanie przed/po

Każdą zmianę ustawienia w sterowniku warto zapisać, żeby system sam porównał pracę kotła przed i po. Wpisy ręczne trafiają do tabeli `boiler_setting_changes` (migracja `007`; po wdrożeniu: `python -m thermoflow_db_admin <baza> migrate`). Zmiany widoczne w telemetrii (zadana CO i CWU, histerezy) są wykrywane przy odczycie i nie są zapisywane. Zadanej zaworu i temperatury pokoju nie traktujemy jako zmian, bo zmieniają się same (krzywa pogodowa, tygodniówka).

Porównanie bierze pełne doby z okna (domyślnie 7 dób po obu stronach), pomija dobę zmiany i **paruje doby o podobnej pogodzie**, żeby nie przypisać ustawieniu efektu pogody: temperatura zewnętrzna do 2 °C, a gdy silnik paliwa podaje dobowe dane Open-Meteo, także maksymalny wiatr do 8 km/h i suma promieniowania do 1,5 MJ/m². Jeśli wiatr i słońce zostawiają mniej niż 3 pary, porównanie wraca do samej temperatury (`match_basis` w odpowiedzi i uwaga w raporcie). Brak danych o pogodzie albo błąd Open-Meteo niczego nie psuje, bo porównanie działa wtedy tylko po temperaturze. Ocenę ("poprawa", "pogorszenie", "bez wyraźnej zmiany") podaje dopiero od 3 sparowanych dób, a ostrzega o innych zmianach z dziennika w tym samym oknie.

| Ścieżka | Opis |
| --- | --- |
| `GET /api/thermoflow/v1/boiler/changes?days=60` | ręczne wpisy i zmiany wykryte w telemetrii (pod Cloudflare Access) |
| `GET /api/thermoflow/v1/boiler/compare?at=<epoka>&window=7` | porównanie przed/po dla zmiany z danego czasu |
| `POST /api/thermoflow/v1/boiler/changes` | dopisanie wpisu `{"parameter","old","new","changed_at","note"}` (`X-Api-Token`) |
| `DELETE /api/thermoflow/v1/boiler/changes/<id>` | anulowanie wpisu (`X-Api-Token`; wiersz zostaje, dostaje `cancelled_at`) |

Zakładka **Praca kotła** w GUI (`assets/js/boiler-panel.js`, tylko odczyt) pokazuje metryki z ostatnich 7 dób, tabelę 14 dób ze znacznikami zmian oraz przycisk "Porównaj przed i po" przy każdej zmianie. Dodatkowy endpoint: `GET /api/thermoflow/v1/boiler/regime?days=14` (metryki dobowe). Panel wymaga zalogowania przez Cloudflare Access, tak jak reszta `/api/thermoflow/v1/*`.

**Doradca krzywej grzewczej** (`thermoflow_curve_advisor.py`, `GET /api/thermoflow/v1/boiler/curve?days=30`, sekcja w zakładce Praca kotła) czyta korektę regulatora pokojowego (`valve.set_correction`) w przedziałach temperatury zewnętrznej po 4 °C: stale dodatnia korekta oznacza krzywą za niską, ujemna za wysoką. Zmianę proponuje ostrożnie (70% mediany, do ±6 °C na krok), dopiero od 12 h danych w przedziale i przy zgodności znaku korekty; poza zakresem danych niczego nie ekstrapoluje. Korekta jest oczyszczona z rytmu dobowego regulatora (noc/dzień/wieczór, od ok. 24 h danych w każdej porze), żeby zimne przedziały złożone głównie z nocy nie udawały „za niskiej krzywej” (pole `residual_median_c`, surowa mediana zostaje w `correction_median_c`). Propozycje sprzeczne ze stanem domu ze stref Fibaro są wstrzymane: dom cieplejszy od zadanych o ≥ 0,5 K blokuje podniesienie, chłodniejszy o ≥ 0,5 K blokuje obniżenie (pola `house_gap_mean_k`, `zones_cold_pct`, `zones_warm_pct`, `house_note`). To wskazówka, a zmianę wprowadza użytkownik w panelu sterownika.

Porównanie przed/po (`compare`) uwzględnia też metryki domu ze stref Fibaro (`thermoflow_boiler_house.py`): średnią różnicę temperatury od zadanej (całodobową i nocną), udział stref zimnych (< −0,5 K) i przegrzanych (> +1 K) oraz udział głowic żądających ciepła. Gdy brak migawek Fibaro, ocena opiera się tylko na pracy kotła i jest to zaznaczone w uwagach.

**Zużycie peletu przy tej samej pogodzie** (`thermoflow_efficiency.py`, `GET /api/thermoflow/v1/boiler/efficiency?weeks=8`): bloki po 7 dób z licznika podajnika, `kg/stopniodzień` i odchylenie od modelu domu. To najuczciwszy wskaźnik skutku strojenia: spadek kg/stopniodzień przy podobnej pogodzie oznacza mniejsze zużycie. Nie jest to sprawność kotła, bo instalacja nie mierzy ciepła oddanego do domu. Bloki z mniej niż 5 dobami danych albo poniżej 20 stopniodni (lato) nie są oceniane.

**Spaliny względem normy producenta** (`thermoflow_flue.py`, `GET /api/thermoflow/v1/boiler/flue?weeks=8`, sekcja w zakładce Praca kotła): mediana temperatury spalin przy płomieniu w blokach po 7 dób, w przedziałach mocy z eModula (poniżej 10 kW = moc minimalna, 10–25 kW średnia, 25 kW i więcej = nominalna; moc z eModula jest zaniżona ok. 1,6 raza). Obok norma z instrukcji Defro GAMMA 40 kW (tabela 3): 85 °C przy mocy minimalnej, 129 °C przy nominalnej. To wartość odniesienia, nie próg alarmowy; służy do oceny zmiany w czasie, np. po czyszczeniu. Mediana jest podawana od 20 próbek w przedziale. Ta sama linia trafia do niedzielnego podsumowania tygodnia.

**Konserwacja i przypomnienie na Discordzie** (`ALERT_WEBHOOK_URL`): producent zaleca raz w miesiącu czyścić elementy automatycznego mechanizmu czyszczenia wymiennika (ekonomizery). Po zabiegu dopisz wpis w rejestrze zmian, którego parametr zaczyna się od „Konserwacja”, np. `docker exec thermoflow-dashboard-api python -m thermoflow_boiler_changes add "Konserwacja: czyszczenie ekonomizerów" --at "2026-12-23 10:00" --note "wygaszenie 8:00, rozpalenie 13:00"`. Po 30 dobach od ostatniego takiego wpisu API wysyła przypomnienie i powtarza je co 7 dób, aż pojawi się nowy wpis. Gdy wpisu nie ma wcale, wysyła jedną prośbę o wpis. W nocy (22:00–7:00) przypomnienie czeka do rana. Przy takim wpisie działa też przycisk „Porównaj przed i po”.

Przeglądarka nie dostaje tokena, więc zapis robi administrator: curl z tokenem albo CLI w kontenerze API (nigdy nie tworzy bazy):

```bash
docker exec thermoflow-dashboard-api python -m thermoflow_boiler_changes add "Min. moc kotła" --old 30 --new 20 --at "2026-12-04 19:10"
docker exec thermoflow-dashboard-api python -m thermoflow_boiler_changes compare "2026-12-04 19:10"
# tylko po temperaturze, bez wiatru i słońca:
docker exec thermoflow-dashboard-api python -m thermoflow_boiler_changes compare "2026-12-04 19:10" --no-weather
```

CLI bierze wiatr i słońce z lokalnego API (`http://127.0.0.1:8000/api/fuel/daily`, zmienna `THERMOFLOW_LOCAL_API_URL`, tylko adresy lokalne). Gdy API nie odpowiada, liczy po samej temperaturze.


## Struktura repozytorium

```text
.
├── README.md                     # opis, wdrożenie i konfiguracja
├── .github/workflows/docker.yml  # budowanie i publikowanie obrazów
├── api.py                        # tylko-odczytowy backend eModul
├── fuel.py                       # zgodna wstecz aliasowa nazwa runtime ThermoFlow 2.0
├── thermoflow2_runtime.py        # kompozycja providerów i usług paliwa
├── tools/import_refills.py       # jednorazowy import historii dosypek
├── tools/boiler_regime_report.py # porównanie pracy kotła w dwóch okresach (tylko odczyt)
├── index.html                    # dashboard i animowany schemat
├── favicon.svg                   # ikona dashboardu
├── nginx.conf                    # serwowanie strony i proxy do API
├── Dockerfile                    # obraz frontendu
├── Dockerfile.api                # obraz backendu
├── docker-compose.yml            # konfiguracja Portainera / GHCR
│                                 # oraz opcjonalny Cloudflare Tunnel
├── docker-compose.local.yml      # lokalne budowanie obrazów
├── .env.example                  # szablon lokalnej konfiguracji
└── .gitignore
```

Repozytorium zawiera 15 plików źródłowych i konfiguracyjnych. Każdy jest używany przez aplikację, lokalne uruchomienie, CI albo ochronę sekretów; katalogu nie zaśmiecają kopie wynikowych obrazów ani wygenerowane pliki.

### Telemetria w eksperymentalnym modelu paliwa

Dobowe rekordy modelu AI są łączone z agregatami z dwóch kanałów ThingSpeak w strefie `Europe/Warsaw`. Dla ostatnich maksymalnie 14 dni do rekordu z licznikiem paliwa dołączane są średnie temperatur CO, CWU, podłogówki i powrotu, średnia moc kotła, średnie otwarcie zaworu 4D oraz czasy pracy pomp podłogowej, CWU i cyrkulacyjnej. Pompa zaworu 4D pozostaje wyłącznie w surowym audycie.

Cechy analogowe są przyjmowane tylko przy co najmniej 1000 próbek na dobę, a czasy pomp tylko przy co najmniej 20 godzinach znanego stanu. Brakujące lub niepełne dane nie są interpolowane. Model AI porównuje wariant pogodowy z wariantem rozszerzonym o telemetrię na wspólnym zbiorze kompletnych dób i chronologicznym holdoucie. Cechy telemetryczne wymagają co najmniej 90 kompletnych dób treningowych i 14 testowych (minimum 104 kompletne doby); do tego czasu API raportuje status `collecting`, liczbę kompletnych i niekompletnych dób oraz progi. Doby z brakującą albo fizycznie niepoprawną telemetrią nie są interpolowane. Daty są walidowane jako rzeczywiste daty ISO `YYYY-MM-DD`, a wszystkie rekordy dla zduplikowanego dnia są wykluczane, aby nie nadawać tej dobie podwójnej wagi. API raportuje powody odrzucenia i luki między dniami. Wariant telemetryczny jest zaakceptowany wyłącznie przy poprawie MAE o co najmniej 3% w obu protokołach.

Integracja `fuel_ai.py` działa w trybie shadow i nie zmienia produkcyjnych estymat paliwa. Obliczenia paliwa są obsługiwane przez runtime ThermoFlow 2.0, a prognoza dashboardu zachowuje dotychczasowy kontrakt. System pozostaje odczytowy i nie steruje kotłem. Publiczny audyt nadal ma limit 14 dni, natomiast wewnętrzny loader modelu pobiera historię do 120 dni i buforuje agregaty przez 6 godzin. Starsze rekordy paliwa bez dostępnej historii ThingSpeak pozostają bez cech instalacji.

### Diagnostyka cyklu rozpalenia (shadow)

Dedykowany kanał `THINGSPEAK_FIRE_CHANNEL_ID` zapisuje wyłącznie:
- Field 1: `fire_detected` (0/1),
- Field 2: jasność płomienia.

Temperatura CO pochodzi z istniejącego kanału telemetrycznego ThingSpeak. Aktualna zadana CO i histereza kotła są pobierane bezpośrednio z bieżącego snapshotu API eModul i nie są dublowane w ThingSpeak. Ponieważ zadana i histereza są stałymi nastawami instalacji, audyt stosuje ich bieżące wartości do historycznych próbek CO. Nie zapisujemy ich cyklicznie w ThingSpeak; odpowiedź audytu oznacza to jawnie jako założenie stałości nastaw.

Do odczytu kanału służy opcjonalna zmienna `THINGSPEAK_FIRE_READ_KEY` (pusty klucz dla kanału publicznego). Audyt wyznacza żądanie rozpalenia, gdy temperatura kotła przechodzi z wartości powyżej do wartości równej lub niższej niż `zadana - histereza`. Następnie koreluje je z pojawieniem się płomienia, aktywnością spalin i powrotem temperatury kotła do zadanej. Jest to wnioskowanie z próbek telemetrycznych, nie bezpośredni odczyt komendy sterownika. Diagnostyka jest wyłącznie read-only i nie zmienia sterowania ani nastaw.

### Trafność prognozy peletu (`/api/fuel/accuracy`)

`GET /api/fuel/accuracy?days=30` (3–120) ocenia produkcyjną prognozę dobową względem faktycznego zużycia.
Tylko odczyt: nic nie zapisuje i nie zmienia modelu. Wynik jest buforowany w pamięci przez 5 minut.

- **Prognozy** pochodzą z archiwum `weather_forecasts`, gdzie przy każdej zmianie prognozy zapisywane jest pole
  `estimated_pellet_kg_day` razem z chwilą wydania. Ostatni wiersz wydany nie później niż w danym momencie to dokładnie
  prognoza obowiązująca wtedy, więc każda doba jest oceniana prognozą z chwili wydania, nigdy dopasowaną po fakcie.
- **Faktyczne zużycie** to `kg_counter` z `/api/fuel/daily` (licznik podajnika).
- Porównywane są trzy prognozy: `day_ahead` (ostatnia wydana przed początkiem doby), `24h` i `48h` (ostatnie wydane
  co najmniej 24 i 48 godzin wcześniej). Dla każdej: średni błąd bezwzględny (`mae_kg`), przesunięcie (`bias_kg`),
  odsetek dób z błędem do 2 kg.
- **Odniesienie:** te same doby ocenia się też dwiema prostymi prognozami, „tyle co wczoraj” i „średnia z 7 dni”.
  `skill_vs` to `1 − błąd modelu / błąd prostej prognozy` (dodatnie: model lepszy). Model ma sens tylko wtedy,
  gdy je pokonuje.
- `assessment` to `collecting` (mniej niż 7 ocenionych dób), `better_than_naive`, `worse_than_naive` albo `inconclusive`.
- Doby z tymczasowym współczynnikiem licznika (`estimate`) są wymienione w tabeli, ale nie wchodzą do oceny.
- Doby bez zapisanej prognozy sprzed ich początku nie są oceniane (`forecast_kg` puste). Prognoza trafia do archiwum
  przy budowie podsumowania paliwa, więc długa przerwa bez żadnej budowy oznacza lukę w serii.

### Odczyt telemetrii z lokalnej bazy (SQLite)

Kolektor ThingSpeak kopiuje każdy wpis kanałów telemetrii do `telemetry_samples`. Odczyty zakresu
(`feeds.json` z parametrami `start`, `end`, `results`) są obsługiwane z tej kopii (`thermoflow_local_feeds.py`),
w dokładnie tym samym kształcie co odpowiedź ThingSpeaka, więc modele i analizy nie wiedzą o zmianie. Dotyczy
silnika paliwa (podsumowanie, model dobowy, zużycie dobowe, licznik), `/api/history` oraz odczytu kanału FIRE.
Zimny start paliwa nie pobiera już kilkunastu MB JSON z internetu.

Odpowiedź lokalna jest używana tylko wtedy, gdy jest równoważna. W każdym innym przypadku zapytanie idzie do
ThingSpeaka jak dotąd, a pierwszy taki przypadek dla kanału trafia do logu (`Local feeds not used for channel …`):

- zapytanie z agregacją po stronie ThingSpeaka (`timescale`, `average`, …) albo bez `results`;
- okno zaczyna się przed pierwszą skopiowaną próbką kanału, a ThingSpeak nie potwierdził, że nie ma tam wpisów
  (patrz niżej);
- kolektor nie dotarł jeszcze do końca okna (kopia może być spóźniona o więcej niż 15 minut);
- pasuje więcej wpisów niż `results` (nie zgadujemy reguły ucinania ThingSpeaka).

Nadal z ThingSpeaka (bez zmian): statystyki miesięczne i roczne `/api/statistics` (używają `timescale`),
dosypki z kanału „Pelet” (kolektor kopiuje tylko ostatnie dni, a dosypki sięgają kwietnia), Open-Meteo oraz
wszystkie zapisy. Bieżący stan kotła nadal pochodzi z eModul na żywo; kopia lokalna może być spóźniona do ok.
5 minut względem ThingSpeaka, co dla modeli nie ma znaczenia.

| Zmienna | Opis |
| --- | --- |
| `THERMOFLOW_READ_SOURCE` | `auto` (domyślnie): najpierw lokalna baza, ThingSpeak jako zapas. `thingspeak`: zawsze ThingSpeak (natychmiastowe wycofanie, bez zmiany obrazu). |
| `THERMOFLOW_LOCAL_FEEDS_START` | Opcjonalne, zwykle zbędne: data/czas ISO (UTC), od którego operator ręcznie deklaruje kompletność kopii. Musi być **wcześniejsza** niż okna, które mają iść z bazy. Błędna deklaracja po cichu ukrywa dane, więc normalnie nie ustawiaj jej: moduł sam sprawdza to w ThingSpeaku (niżej). |

**Okna sprzed pierwszego zapisu w bazie.** Silnik prosi o historię do 120 dni wstecz, a kanały mają dane od daty swojego utworzenia. Okno, które zaczyna się przed pierwszą skopiowaną próbką, moduł obsługuje lokalnie dopiero po sprawdzeniu w ThingSpeaku: raz na kanał pyta o wpisy sprzed pierwszej próbki w bazie (`results=1`, zakres od 2010 do chwili tuż przed pierwszą próbką). Pusta odpowiedź to dowód, więc takie okna zwracają to, co jest w bazie. Wpisy w odpowiedzi, błąd albo nieczytelna odpowiedź oznaczają dalszy odczyt z ThingSpeaka (ponowne pytanie po godzinie przy wpisach, po 5 minutach przy błędzie). Dowód jest pamiętany do restartu procesu i obejmuje także większą kopię, ale po zmniejszeniu kopii (np. usunięciu najstarszych wierszy) trzeba go zdobyć ponownie. Klucz odczytu nigdy nie trafia do logu.

Historia kolektora: `THERMOFLOW_THINGSPEAK_HISTORY_DAYS` przyjmuje najwyżej 30 dni; dłuższy start ustaw przez
`THERMOFLOW_THINGSPEAK_INITIAL_START` (Unix, sekundy).

### Zimno i dlaczego (reguły, tylko odczyt)

Endpoint `GET /api/fibaro/comfort?hours=24` (1–72 h) zasila sekcję „Zimno i dlaczego” w zakładce
Fibaro. Czyta wyłącznie lokalną bazę SQLite (nie łączy się z HC3, niczego nie zapisuje, nie wysyła
poleceń), tak jak `/api/fibaro/dashboard`, i nie wymaga tokenu. Odpowiedź jest buforowana w pamięci
przez 30 s.

Źródłem stanu są udane przebiegi kolektora Fibaro co ok. 5 minut: stan w danej chwili to ostatnia
zapisana migawka stref i głowic. Luka dłuższa niż 15 minut przerywa epizod i nie jest uzupełniana.
HC3 nie zapisuje zmian `heatRequired` ani `windowOpened` w historii zdarzeń, dlatego zapotrzebowanie i
okna są znane tylko z migawek (od początku ich zapisu).

- **Zimno** to strefa co najmniej 0,5 K poniżej aktywnej nastawy przez co najmniej 20 minut;
  krócej to „dogrzewa się”. **Przegrzanie** to co najmniej 1,0 K ponad nastawę. Progi są stałymi
  w `thermoflow_fibaro_comfort.py`.
- **Przyczyna** to hipoteza z listą dowodów i poziomem pewności, nigdy dowód przyczynowości:
  podniesiona nastawa tuż przed epizodem, otwarte okno wykryte przez głowicę, brak zapotrzebowania
  mimo niedoboru, zapotrzebowanie zgłoszone a strefa nie dogrzewa się, spadek temperatury.
  Gdy dowodów brak, wynik to „brak danych wskazujących przyczynę”.
- **Temperatura** to zmierzone `currentTemperature` strefy. **Nastawa** to `currentSetpointHeating`,
  a gdy HC3 go nie podaje (tak jest w tej instalacji), `currentTemperatureHeating`, czyli aktywna nastawa
  z harmonogramu (zmienia się np. z 20,5 na 19,5 °C w nocy). `handSetPointHeating` (ręczne nadpisanie)
  nie jest używane. Ta sama reguła (`zone_reading` w `thermoflow_fibaro_diagnostics.py`) obowiązuje w
  diagnostyce, kartach stref i tej sekcji. Źródło nastawy zwraca API w polu `setpoint_source`.
- Odczyty temperatury poza zakresem 5–40 °C (np. 0 °C z zaniku łączności) są pomijane.
- Wersja nie uwzględnia pracy kotła, zaworu 4D ani pogody, więc nie odróżnia braku mocy źródła
  ciepła od innych przyczyn. To kolejny etap.

### Fibaro HC3 Telemetry Intelligence (shadow)

Endpoint `GET /api/fibaro/telemetry` exposes a consolidated, read-only telemetry
contract for the mapped HC3 climate zones and physical FGT001 radiator heads.
It uses the same `FIBARO_HC3_API_TOKEN` Bearer authentication as the other
`/api/fibaro/*` endpoints.

The response includes:

- snapshot freshness and the completeness of the zone-to-head mapping;
- per-head `heatRequired`, `windowOpened`, battery percentage and HC3
  `dead` communication state, preserving missing values as `unknown`;
- P2 configuration compliance (expected P2 value: 322) and the Moderate
  regulator bit-6 state;
- per-zone current temperature, active heating setpoint, temperature gap and
  tri-state heat demand;
- bounded aggregate features under `ai_shadow.features`.

The compatible FGT001 head inventory is discovered dynamically from the
current HC3 climate-zone device assignments. Runtime code contains no fixed
head IDs or fixed expected head count. Mapping and P2 checks are reported as
explicit diagnostics; they do not trigger device writes.
Battery values at or below 20% are labelled low for maintenance visibility.
The endpoint is an on-demand snapshot, not a historical series: it reports
`ai_shadow.training_ready=false` and `history_available=false`. Missing or
malformed values remain unknown rather than being converted to false.

Fibaro features are shadow-only. They do not change `/api/fuel/*`, Fuel
Forecast, model training, model promotion or any boiler settings. The HC3
provider remains GET-only; there is no background polling, raw-history
persistence or device command. Return-temperature protection remains
55°C ±1°C.

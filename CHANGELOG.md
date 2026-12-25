# Changelog

All notable changes to FritzTrack4U are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Changed
- `SCHNITTSTELLE-BOARD.md` nennt TR-064 und den 5-s-Takt als Quelle der Internet-Leitung
  statt der entfallenen Seite `netMoni`. Kein Code geändert.

## [0.6.2] - 2026-12-20

### Fixed
- `fritzgps.py` 7.5.0 liest die Internet-Leitung über TR-064 (`X_AVM-DE_GetOnlineMonitor`)
  statt über die Seite `netMoni`. FRITZ!OS 8.51 kennt diese Seite nicht mehr und liefert
  stattdessen nach rund 10 s die Übersicht. Dadurch fehlte die Leitung seit 16.12.2026.
- Das Gastnetz ist dort nicht getrennt ausgewiesen und gilt als unbekannt statt als 0.

## [0.6.1] - 2026-12-13

### Fixed
- Die CI installiert pytest und führt damit auch die Hostlisten-Tests aus.
- Die fehlende Testdatei `fixtures/hostlist_beispiel.xml` ergänzt. Heimnetz und
  Gastnetz verwenden getrennte IPv4-Dokumentationsbereiche.

## [0.6.0] - 2026-12-13

### Changed
- `fritzgps.py` 7.4.0 lädt die Heimnetzliste über TR-064 mit 10 s Cache-Dauer.
  Der Geräteabruf blockiert `netMoni` nicht mehr über `data.lua`. Bei Fehlern
  bleibt der letzte gültige Stand erhalten.

## [0.5.1] - 2026-12-13

### Fixed
- `fritzgps.py` 7.3.1 nach dem Live-Befund auf R2D2. Nur der Hauptzyklus ruft
  `netDev` ab (90 s Timeout). Der Netz-Thread liest den letzten gueltigen Stand
  fuer MAC-Zuordnung und Online-Status. Bis zur ersten Liste liefert er die Leitung
  mit unbekannten Geraeten und ohne Verkehrswerte je Geraet.
- Keine gemeinsame HTTP-Sperre. `netMoni` und `ecoStat` haben je 8 s Timeout,
  der Login 15 s je Anfrage. Transportfehler behalten die SID. Der Netz-Thread
  fragt seriell ab und prueft die CPU hoechstens einmal pro Minute.
- Regressionstest mit simulierter Box (15 s `netDev`, 2 s `netMoni`). Bei
  wechselnden Messwerten wird die Netz-Datei alle 5 s atomar aktualisiert.

## [0.5.0] - 2026-12-13

### Changed
- `fritzgps.py` 7.3.0 liest Leitung und Mitschnitt-Verkehr unabhaengig vom Personenzyklus
  alle 5 s (`netz_takt_s`, mindestens 3 s). MQTT und atomare Netz-Datei werden bei
  Aenderung oder nach 30 s aktualisiert. Ein neuer Zeitstempel allein gilt nicht als Aenderung.
- Netz- und Personenzyklus teilen die Heimnetzliste (`netDev`, hoechstens ein Abruf pro Minute).
  Bei Fehlern steigt die Wartezeit bis auf 30 s. `--trocken` bleibt ein einzelner Durchlauf.

## [0.4.0] - 2026-12-13

### Added
- Verkehr je Geraet aus dem FritzBox-Paketmitschnitt (`lisa/netz_zaehler.py`): nur Bytes je MAC und Richtung,
  nur Internet-Gegenseite, nichts gespeichert. FritzBox-pcap (Kuznetzov, Satzkopf 24 Byte).
- `fritzgps.py` 7.2.0: Mitschnitt-Thread hinter `netz_mitschnitt.aktiv`, CPU-Waechter (2x ueber `cpu_max` -> 30 Min Pause),
  Ueberlast-Bremse (laesst Pakete kontrolliert aus, Fenster gilt dann als nicht gemessen), Neuanmeldung bei SID-Ablauf,
  bestaetigter Stopp auf der Box bei Dienst-Ende.
- Feed `netz.geraete[]`: `down_mbit`, `up_mbit`, `spitze_mbit`, `verlauf_mbit`; `netz.verkehr_je_geraet`.
  `None` = keine gueltige Messung (Start, Pause, Luecke).

### Fixed (ASTRA 6.3, high)
- Doppelzaehlung ueber die Bruecke, internes IPv6/Multicast/Broadcast, Doppel-VLAN, Gast mit gleichem Geraetenamen,
  Thread-Sicherheit bei MAC- und Fensterwechsel, veraltete Werte nach Unterbrechung.

### Gemessen
- Parser lokal: 170.300 Pakete/s; Strom-Test 960.000 Pakete (960 Mbit/s) ohne Auslassung.
- 10-Minuten-Test an der Master-Box: 297.440 Pakete, FritzBox-CPU max. 27 %.
- Live auf R2D2 seit 13.12.2026 03:32: `verkehr_je_geraet=True`, PC Buero 1,56/0,18 Mbit/s.
- 72 Tests gruen.

## [0.3.0] - 2026-12-13
### Added
- Internet line in the feed: `fritzgps.py` v7.1.0 reads the master box online monitor (`netMoni`, read-only)
  and the home network list, publishes HA sensor `Internet Leitung` (Mbit/s) with attributes, writes
  `~/fritzgps_netz.json`. `praesenz.netz_auswerten()` (pure, tested): current down/up Mbit/s, line maximum,
  load %, 20 x 5 s history, guest share, configured devices online/offline + connection type and link rate.
  No MAC/IP in the output.
- `praesenz_lesen.py`: new `netz` block (fresh <= 420 s).
- 5 new tests (36 total).
### Notes
- Per-device traffic is **not** available from the FritzBox (measured): only the whole line.

## [0.2.0] - 2026-12-13
### Added
- `lisa/fritzgps.py` v7.0.0: the presence daemon that actually runs on the LISA home server, now in the repo
  (credentials, boxes and people moved to a local `fritzgps.local.json`, never committed).
- `lisa/praesenz.py`: pure presence logic - person match by MAC **or** FritzBox device name
  (survives private/rotating Wi-Fi addresses), time-based hold (`abwesend_nach_s`, default 600 s),
  box outage is not "everyone left", restart-safe hold state, slim feed without MAC/IP.
- `lisa/praesenz_lesen.py`: board-side reader, Home Assistant `/api/states` -> feed `fritztrack4u.praesenz/1`.
- `tests/test_praesenz.py` (stdlib unittest), run in CI.
- `SCHNITTSTELLE-BOARD.md` (feed fields, cadence, source), `BEFUND-2026-12-13.md` (measured state).

### Fixed
- People falsely reported "away" after their phone switched to a private Wi-Fi address (3 of 5 since 2026-12-02).
- Presence flapping after 2 missed polls (~2 min) when a phone's Wi-Fi sleeps.

## [0.1.0] - 2026-06-13
First public release. Config-driven, anonymized, scales from 1 to N boxes.

### Added
- Multi-box signal collection over TR-064 (`GetGenericAssociatedDeviceInfo` per box)
- Floor detection (strongest box) and room detection (full-vector fingerprint match)
- Presence/absence detection — a phone seen by no box is "away"
- Guest detection (unknown devices) with an exclude name-list
- SQLite history with 60-day automatic cleanup
- Adaptive polling (fast on movement, slow at rest)
- Home Assistant MQTT auto-discovery (optional)
- Single-file daemon, standard library only (paho-mqtt optional)

### History before the public release
The project evolved through several private iterations:
- **v1** — single box, floor-level only ("which box is the phone on")
- **v5** — per-room fingerprint calibration (1 box + dBm)
- **v6** — multi-box data collector, presence check, SQLite history, adaptive polling
- **v6.1** — guest detection + 60-day auto-cleanup
- **0.1.0** — public, config-driven (1..N boxes), full-vector match across all boxes

# Changelog

All notable changes to FritzTrack4U are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]
### Planned
- HACS / Home Assistant custom component (one-click install)
- 3D "X-ray house" web visualization bundled with the repo
- Guided calibration UI (record room fingerprints by button press)
- 2-minute presence buffer (bridge short iPhone Wi-Fi standby gaps)

## [Unreleased]

### Added
- `lisa/netz_zaehler.py`: Verkehr je Geraet aus dem FritzBox-Paketmitschnitt (nur Bytes je MAC und Richtung,
  nur Internet-Gegenseite, nichts gespeichert). Liest das FritzBox-pcap (Kuznetzov, Satzkopf 24 Byte).
- `fritzgps.py` 7.2.0: Klasse `Mitschnitt` hinter `netz_mitschnitt.aktiv` (Standard aus), CPU-Waechter
  (zweimal ueber `cpu_max` -> 30 Min Pause), Stopp bei Dienst-Ende.
- Feed `netz.geraete[]`: `down_mbit`, `up_mbit`, `spitze_mbit`, `verlauf_mbit`; `netz.verkehr_je_geraet`.

### Gemessen
- 10-Minuten-Test 13.12.2026 03:15-03:26 an der Master-Box: 297.440 Pakete, FritzBox-CPU max. 27 %, sauber gestoppt.
- Noch nicht im Dienst auf R2D2 aktiv; ASTRA 6.3 haertet den Zaehler (Ueberlast, Thread-Sicherheit).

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

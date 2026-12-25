# Schnittstelle: Anwesenheit für das LISA-Board

Stand 13.12.2026, Schema `fritztrack4u.praesenz/1`. Für die Ansicht „Haus-Stockwerke + Familienmitglieder“.

## Weg der Daten

```
4 FritzBoxen ──TR-064, nur lesend──► fritzgps v7 (R2D2, fritzgps.service)
                                        │  MQTT, retained
                                        ▼
                     Home Assistant (R2D2): sensor.fritzbox_personen_gps_position_<id>
                                        │  GET /api/states (Board hat den HA-Zugang schon: server.ha())
                                        ▼
                     LISA-Board (C-3PO :8799): praesenz_lesen.lies(ha) ──► /praesenz.json ──► Monitor/Tablet
```

**Takt:** fritzgps misst alle 60 s, wenn jemand zuhause ist (15 s bei Stockwerkwechsel, 3 s im
Live-Modus, 300 s wenn niemand da ist). Eine Messung dauert ~5–7 s.
Das Board sollte HA höchstens alle **15–30 s** abfragen; öfter bringt nichts.

**„Weg“** heißt: 10 Minuten (`abwesend_nach_s`) von keiner Box gesehen. Kürzere Lücken
(schlafendes Handy) werden gehalten und mit `gehalten: true` markiert.

## Einbau im Board (Vorschlag für die Tablet-/Desktop-Sitzung)

`lisa/praesenz_lesen.py` nach `~/lisa-board/praesenz_lesen.py` kopieren (nur Standardbibliothek), dann in
`server.py`:

```python
import praesenz_lesen
...
        if pfad == "/praesenz.json":
            return self._json(praesenz_lesen.lies(lambda p: ha(p, timeout=5)))
```

Probe auf C-3PO (gibt nur Zählungen aus):
`/var/www/html/lisa/backend/venv/bin/python ~/lisa-board/praesenz_lesen.py`

## Feed `/praesenz.json`

```json
{
  "schema": "fritztrack4u.praesenz/1",
  "stand": "2026-12-13T01:45:02+01:00",
  "alter_s": 14,
  "frisch": true,
  "quelle": "home-assistant:sensor.fritzbox_personen_gps_position_* (fritzgps auf R2D2)",
  "zuhause_anzahl": 2,
  "stockwerke": [
    {"nr": 0, "name": "Keller",      "personen": []},
    {"nr": 1, "name": "Erdgeschoss", "personen": ["person_b"]},
    {"nr": 2, "name": "1. Etage",    "personen": []},
    {"nr": 3, "name": "2. Etage",    "personen": ["person_a"]}
  ],
  "personen": [
    {"id": "person_a", "name": "Person A", "zuhause": true, "stockwerk": "2. Etage", "stockwerk_nr": 3,
     "raum": "2. Etage", "box": "Box-Name", "signal_pct": 72, "gehalten": false, "erkannt_ueber": "name",
     "seit": "2026-12-12T18:12:53+01:00", "zuletzt_gesehen": "2026-12-13T01:44:55+01:00", "verfuegbar": true},
    {"id": "person_c", "name": "Person C", "zuhause": false, "stockwerk": null, "stockwerk_nr": null,
     "raum": null, "box": null, "signal_pct": null, "gehalten": false, "erkannt_ueber": null,
     "seit": "2026-12-12T20:27:51+01:00", "zuletzt_gesehen": null, "verfuegbar": true}
  ],
  "geraete": [ {"id": "geraet_x", "name": "Tablet", "art": "geraet", "zuhause": true, "stockwerk": "2. Etage", "...": "wie personen[]"} ],
  "gaeste_anzahl": 10
}
```

| Feld | Bedeutung |
|---|---|
| `stand` | jüngste Meldung eines Personen-Sensors (HA `last_reported`) |
| `alter_s`, `frisch` | Sekunden seit `stand`; `frisch=false` ab 600 s → Anzeige „Messung steht“ statt alter Werte |
| `stockwerke[]` | immer alle 4 Stockwerke, unten → oben, mit den IDs der Personen dort |
| `personen[].id` | Kleinbuchstaben, gleich dem Ende der HA-Entität |
| `zuhause` | `true` = von einer Box gesehen oder < 10 Min gehalten |
| `stockwerk` / `stockwerk_nr` | aus der Box, an der das Gerät hängt (0 Keller … 3 2. Etage); `null` wenn weg |
| `raum` | Raum nur, wo ein Fingerabdruck kalibriert ist, sonst = Stockwerk |
| `signal_pct` | 0–100 % von der einen Box, an der das Gerät hängt (kein dBm) |
| `gehalten` | Gerät gerade nicht gesehen, Stand wird gehalten |
| `erkannt_ueber` | `mac` oder `name` (FritzBox-Gerätename); `null` wenn nicht gesehen |
| `seit` | Beginn des jetzigen Zustands (zuhause bzw. weg seit letzter Sichtung); vor v7 HA `last_changed` |
| `zuletzt_gesehen` | letzte echte Sichtung (vor dem ersten v7-Zyklus `null`) |
| `art` | `person` (in `personen[]`) oder `geraet` (in `geraete[]`, z. B. Familien-iPad: gemessen, zählt nicht als Person) |
| `verfuegbar` | `true` nur, wenn HA den Sensor kennt und er ≤ 600 s alt ist (sonst gilt die Person nicht als zuhause) |
| `gaeste_anzahl` | ungenau (zählt unbekannte Geräte) – **nicht** prominent anzeigen |
| `fehler` | nur wenn HA nicht erreichbar; dann `frisch=false`, Listen leer |

Der Feed enthält **keine** MAC- oder IP-Adressen. Er enthält Vornamen und Stockwerke der Familie:
nur im Heimnetz ausliefern, nie an fremde Anbieter.

## Block `netz`: Internet-Leitung und Netzgeräte (ab fritzgps 7.1 / Feed 0.3.0)

Quelle: Master-Box, nur lesend über TR-064 (`X_AVM-DE_GetOnlineMonitor` und Heimnetzliste), eigener Takt
von 5 s (`netz_takt_s`). FRITZ!OS 8.51 liefert die frühere Seite `netMoni` nicht mehr. HA-Sensor `sensor.fritzbox_personen_gps_internet_leitung`
(Zustand = aktueller Download in Mbit/s, alles Weitere in den Attributen). `praesenz_lesen.py` legt ihn als `netz` in den Feed:

```json
"netz": {
  "stand": "2026-12-13T03:04:38+01:00", "frisch": true, "alter_s": 12,
  "leitung": {
    "online": true, "down_mbit": 1.5, "up_mbit": 0.1, "down_max_mbit": 1000, "up_max_mbit": 566,
    "down_pct": 0.1, "up_pct": 0.0, "gast_down_mbit": 0.0, "takt_s": 5,
    "verlauf_down_mbit": [ … 20 Werte, älteste zuerst, je 5 s … ],
    "verlauf_up_mbit":   [ … ]
  },
  "geraete": [
    {"id": "pc_buero", "name": "PC Büro", "online": true, "verbindung": "LAN", "link_mbit": 1000},
    {"id": "ps5", "name": "PS5 …", "online": false, "verbindung": null, "link_mbit": null}
  ]
}
```

- `leitung` ist die **ganze** Leitung. Verkehr **je Gerät** gibt die FritzBox nicht her (gemessen 13.12.:
  Online-Monitor nur gesamt + Gast + Upload-Prioritätsklassen). `link_mbit` ist die Verbindungsrate des Geräts
  (LAN-Port oder WLAN-Funkrate), **nicht** sein Verbrauch.
- Darstellungsidee: Leitung unter dem Haus glüht nach `down_pct`/`up_pct`, Verlauf als Lauflicht;
  Geräte als Punkte an der Leitung, hell = online.
- `frisch: false` (älter als 420 s) → `leitung: null`, `geraete: []`.
- Welche Geräte erscheinen, steht in `netz_geraete` der lokalen Konfiguration (FritzBox-Gerätenamen), keine MAC/IP im Feed.

## Block `auto` (Board, vorbereitet)

Das 3D-Haus liest `"auto": {"zuhause": bool, "ladestand": 0-100}`. Kommt, sobald BMW CarData
(BavarianData in HA) eingerichtet ist; bis dahin fehlt der Block und der Wagen steht fest in der Garage.

## Grenzen (ehrlich)

- Stockwerk = welche FritzBox das Handy hat. An Treppen/Grenzen kann es zur Nachbar-Etage springen.
- Wer ohne Handy oder mit ausgeschaltetem WLAN zuhause ist, gilt als weg.
- Eine Person ohne eindeutigen Gerätenamen und mit wechselnder privater Adresse wird nicht erkannt
  (Stand 13.12.: eine Person, siehe `BEFUND-2026-12-13.md`).

## Direkt ohne HA (Notweg)

fritzgps schreibt denselben Inhalt (Schema `fritztrack4u.praesenz/1`, ohne `alter_s`/`frisch`/`verfuegbar`,
dafür `takt_s`, `boxen_ok`, `boxen_konfiguriert`) nach `~/fritzgps_praesenz.json` auf R2D2.
Nicht im Web freigegeben; nur per SSH lesbar.

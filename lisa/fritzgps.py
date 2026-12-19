#!/usr/bin/env python3
# FritzBox Personen-GPS v7.0 - Multi-Box Datensammler, Personen per MAC ODER Geraetename
# (c) Lisa. Laeuft auf R2D2 als fritzgps.service. Nur lesend gegenueber den FritzBoxen.
#
# Neu in v7 (13.12.2026):
#  - Zugangsdaten, Boxen und Personen stehen in fritzgps.local.json (nicht im Code).
#  - Personen werden auch ueber den FritzBox-Geraetenamen erkannt (private, wechselnde
#    WLAN-Adressen von iPhone/Android machten feste MAC-Listen nach Wochen falsch).
#  - Zeitbasiertes Halten (abwesend_nach_s) statt 2 Zyklen: kein Flackern bei WLAN-Standby.
#  - Schlanker Feed ~/fritzgps_praesenz.json (ohne MACs) + neue MQTT-Attribute
#    (zuhause, seit, zuletzt_gesehen, gehalten, erkannt_ueber, signal_pct).
#  - Probelauf: --trocken (ein Zyklus, kein MQTT, keine DB, keine www-Kopie, anonyme Ausgabe).
# MQTT-Themen und HA-Entitaeten bleiben dieselben wie in v6.2.
import argparse, datetime, hashlib, json, os, re, signal, sqlite3, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import praesenz as P  # noqa: E402
import netz_zaehler as NZ  # noqa: E402

VERSION = '7.5.0'
HOME = os.path.expanduser('~')
CFG = os.environ.get('FRITZGPS_CONFIG', os.path.join(HOME, 'fritzgps.local.json'))
FP = os.path.join(HOME, 'fritzgps_fingerprints.json')
DB = os.path.join(HOME, 'fritzgps_verlauf.db')
DEBUG_JSON = os.path.join(HOME, 'fritzgps_debug.json')
MESH_JSON = os.path.join(HOME, 'fritzgps_mesh_full.json')
FEED_JSON = os.path.join(HOME, 'fritzgps_praesenz.json')
HALTER_JSON = os.path.join(HOME, 'fritzgps_halter.json')
NETZ_JSON = os.path.join(HOME, 'fritzgps_netz.json')
WWW = '/var/lib/homeassistant/homeassistant/www/roentgen/'

ETAGE_NR = P.ETAGE_NR
# Dauergeraete (kein Gast) - Substrings im Geraetenamen
DAUER_NAME = ['tv', 'telefunken', 'thermomix', 'blink', 'lwip', 'echo', 'alexa', 'drucker', 'printer', 'pc-', '-pc',
              'laptop', 'desktop', 'nas', 'shelly', 'tasmota', 'esp', 'sonos', 'wiim', 'hue', 'bridge', 'kamera',
              'camera', 'none', 'mac', 'r2d2', 'fb4040', 'fritz', 'vaillant', 'vailland', 'ebus', 'heiz',
              'heating', 'wago', 'homematic', 'roborock', 'staubsauger', 'vacuum', 'waschmasch', 'spuelmasch', 'kuehl',
              'fridge', 'rollo', 'jalousie', 'wallbox', 'smartmeter', 'zaehler', 'sensor', 'plug', 'steckdose',
              'schalter', 'switch', 'relay', 'repeater', 'powerline', 'plc']

T_NORMAL = 60; T_BEWEGUNG = 15; T_RUHE = 300; T_LIVE = 3; LIVE_DAUER = 60
NAMEN_NEU_LADEN_S = 120  # auch Umbenennungen bekannter MACs mitbekommen
NETZ_HERZSCHLAG_S = 30
NETZ_MIN_TAKT_S = 3
NETDEV_TTL_S = 10

C = {}  # Konfiguration aus fritzgps.local.json
live_until = [0.0]; kalib_req = deque(maxlen=1)
_sids = {}; _namecache = {}; _namecache_ts = [None]; _letzte_etage = {}
_sid_lock = threading.Lock()
_anmeldungen = {}
_netdev_lock = threading.Lock()
_netdev_abruf_lock = threading.Lock()
_netdev_cache = {}  # IP -> (Zeit, letzter gueltiger Stand, letzter Abruf erfolgreich)
_namen_aktuell = [False]
_wlan_dienste = {}


def lade_config(pfad=CFG):
    with open(pfad, encoding='utf-8') as f:
        c = json.load(f)
    for k in ('fritzbox', 'boxen', 'personen'):
        if k not in c:
            raise SystemExit('fritzgps.local.json: Feld %r fehlt' % k)
    c.setdefault('abwesend_nach_s', 600)
    c.setdefault('master_ip', c['boxen'][0][1])
    c.setdefault('www_kopie', True)
    if type(c.setdefault('netz_takt_s', 5)) is not int:
        raise SystemExit('fritzgps.local.json: netz_takt_s muss eine ganze Zahl sein')
    c['netz_takt_s'] = max(NETZ_MIN_TAKT_S, c['netz_takt_s'])
    c.setdefault('netz_geraete', [])
    c.setdefault('netz_mitschnitt', {})
    c['netz_mitschnitt'].setdefault('aktiv', False)
    c['netz_mitschnitt'].setdefault('schnittstelle', '1-lan')
    c['netz_mitschnitt'].setdefault('snaplen', 96)
    c['netz_mitschnitt'].setdefault('cpu_max', 85)
    return c


def http(url, data=None, timeout=15, tries=4):
    h = {'Referer': url.split('/')[0] + '//' + url.split('/')[2] + '/', 'User-Agent': 'Mozilla/5.0'}
    for versuch in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as antwort:
                r = antwort.read()
            if r:
                return r
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403) or versuch + 1 == tries:
                raise
        except OSError:
            if versuch + 1 == tries:
                raise
        if versuch + 1 < tries:
            time.sleep(2.0)
    return None


def login(ip, *, kurz=False):
    fb = C['fritzbox']
    # Die erste Anmeldung kann allein schon rund 12 s dauern.
    optionen = {'tries': 1, 'timeout': 2 if kurz else 15}
    x = http('http://' + ip + '/login_sid.lua', **optionen)
    if not x:
        return None
    ch = re.search(r'<Challenge>(.*?)</Challenge>', x.decode())
    if not ch:
        return None
    ch = ch.group(1)
    resp = ch + '-' + hashlib.md5((ch + '-' + fb['passwort']).encode('utf-16-le')).hexdigest()
    out = http('http://' + ip + '/login_sid.lua?' + urllib.parse.urlencode(
        {'username': fb['user'], 'response': resp}), **optionen)
    if not out:
        return None
    sid = re.search(r'<SID>(.*?)</SID>', out.decode())
    if not sid or sid.group(1) == '0000000000000000':
        return None
    return sid.group(1)


def get_sid(ip, *, kurz=False):
    # Haupt- und Netzzyklus teilen auch eine laufende Anmeldung. Der Mitschnitt
    # muss beim Stoppen seine kurzen Fristen einhalten.
    with _sid_lock:
        sid, ts = _sids.get(ip, (None, 0))
        if sid and time.monotonic() - ts < 900:
            return sid
        _sids.pop(ip, None)  # Abgelaufene SID auch bei fehlgeschlagenem Login sperren.
        offen = _anmeldungen.get(ip)
        if not kurz and offen is None:
            _anmeldungen[ip] = threading.Event()
    if not kurz and offen is not None:
        offen.wait()
        with _sid_lock:
            return _sids.get(ip, (None, 0))[0]
    try:
        neu = login(ip, kurz=kurz)
        with _sid_lock:
            aktuell, seit = _sids.get(ip, (None, 0))
            if aktuell and time.monotonic() - seit < 900:
                return aktuell
            if neu:
                _sids[ip] = (neu, time.monotonic())
            return neu
    finally:
        if not kurz:
            with _sid_lock:
                _anmeldungen.pop(ip).set()


def _sid_verwerfen(ip, sid):
    with _sid_lock:
        if _sids.get(ip, (None,))[0] == sid:
            _sids.pop(ip, None)


def tr064(ip, svc, ctrl, action, inner, timeout=12):
    fb = C['fritzbox']
    url = 'http://' + ip + ':49000' + ctrl
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:' + action + ' xmlns:u="' + svc
            + '">' + inner + '</u:' + action + '></s:Body></s:Envelope>')
    pm = urllib.request.HTTPPasswordMgrWithDefaultRealm(); pm.add_password(None, url, fb['user'], fb['passwort'])
    op = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(pm))
    req = urllib.request.Request(url, data=body.encode(), headers={
        'Content-Type': 'text/xml; charset="utf-8"', 'SOAPAction': '"' + svc + '#' + action + '"'})
    return op.open(req, timeout=timeout).read().decode()


def box_geraete(ip):
    """Geraete und Vollstaendigkeit getrennt: Teilantworten belegen nur Sichtungen."""
    out = {}
    erreicht = set()
    vollstaendig = True
    for w in ['1', '2', '3']:
        svc = 'urn:dslforum-org:service:WLANConfiguration:' + w; ctrl = '/upnp/control/wlanconfig' + w
        try:
            tot = int(re.search(r'<NewTotalAssociations>(\d+)</', tr064(ip, svc, ctrl, 'GetTotalAssociations', '')).group(1))
        except Exception:
            continue
        erreicht.add(w)
        for i in range(tot):
            try:
                r2 = tr064(ip, svc, ctrl, 'GetGenericAssociatedDeviceInfo',
                           '<NewAssociatedDeviceIndex>' + str(i) + '</NewAssociatedDeviceIndex>')
                mac = re.search(r'<NewAssociatedDeviceMACAddress>(.*?)</', r2)
                sig = re.search(r'<NewX_AVM-DE_SignalStrength>(-?\d+)</', r2)
                if not mac or not mac.group(1).strip():
                    vollstaendig = False
                    continue
                m = P.norm_mac(mac.group(1))
                signal = int(sig.group(1)) if sig else None
                if m not in out or (signal is not None and (out[m] is None or signal > out[m])):
                    out[m] = signal
            except Exception:
                vollstaendig = False
    # Nicht jede Box bietet alle drei Dienste an.
    bekannt = _wlan_dienste.setdefault(ip, set())
    bekannt.update(erreicht)
    return out, bool(erreicht) and erreicht == bekannt and vollstaendig


def box_etage(boxname):
    for n, _ip, et in C['boxen']:
        if n == boxname:
            return et
    return 'unbekannt'


def sammle_alle():
    boxen_ok = []; boxinfo = []
    for name, ip, _etage in C['boxen']:
        try:
            g, komplett = box_geraete(ip)
            if komplett:
                boxen_ok.append(name)
            else:
                print('WLAN-Messung unvollstaendig:', name, flush=True)
            if komplett or g:
                boxinfo.append((name, g))
        except Exception as e:
            print('Box-Fehler:', name, type(e).__name__, flush=True)
    return boxen_ok, boxinfo


def refresh_namecache():
    """MAC -> Geraetename aus der Heimnetz-Liste der Master-Box (netDev, nur lesend)."""
    _namecache_ts[0] = time.monotonic()
    ip = C['master_ip']
    try:
        dev = _netdev(ip)
        neu = {}
        for dv in dev.get('passive', []) + dev['active']:
            m = P.norm_mac(dv.get('mac'))
            if m:
                name = dv.get('name')
                neu[m] = name if isinstance(name, str) and name.strip() else '?'
        _namecache.clear()
        _namecache.update(neu)
        return True
    except Exception as e:
        print('Namensliste nicht aktualisiert:', type(e).__name__, flush=True)
        return False


def _hostliste_netdev(xml):
    """TR-064-Hostliste in das bisherige netDev-Format umsetzen."""
    liste = ET.fromstring(xml, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))
    dev = {'active': [], 'passive': []}
    anzahl = None
    if liste.tag != 'List':
        raise ValueError('Ungueltige Hostliste')
    for item in liste:
        if item.tag is ET.Comment:
            m = re.fullmatch(r'\s*devicehosts\s*:\s*(\d+)\s*', item.text)
            if m:
                anzahl = int(m.group(1))
            continue
        mac = item.findtext('MACAddress', '').strip()
        name = item.findtext('HostName')
        aktiv = item.findtext('Active', '').strip()
        if item.tag != 'Item' or not mac or name is None or not aktiv:
            raise ValueError('Unvollstaendiger Host')
        gast = item.findtext('X_AVM-DE_Guest', '').strip() == '1'
        typ = {'802.11': 'wlan', 'Ethernet': 'ethernet'}.get(item.findtext('InterfaceType'), 'unknown')
        speed = item.findtext('X_AVM-DE_Speed', '').strip()
        rate = speed + ' Mbit/s' if speed.isdigit() else ''
        port = ''
        if typ == 'ethernet':
            port = ('LAN ' + item.findtext('X_AVM-DE_Port', '')).strip()
            if rate:
                port += ' mit ' + rate
        dev['active' if aktiv == '1' else 'passive'].append({
            'name': name, 'mac': mac, 'guest': gast, 'type': typ, 'port': port,
            'state': {'class': 'globe_online_guest' if gast else 'globe_online'},
            'properties': [{'txt': rate}] if rate else []})
    gesamt = len(dev['active']) + len(dev['passive'])
    if not gesamt or (anzahl is not None and gesamt != anzahl):
        raise ValueError('Unvollstaendige Hostliste')
    return dev


def _hostliste_laden(ip):
    antwort = tr064(ip, 'urn:dslforum-org:service:Hosts:1', '/upnp/control/hosts',
                    'X_AVM-DE_GetHostListPath', '', timeout=20)
    pfad = ET.fromstring(antwort).findtext('.//{*}NewX_AVM-DE_HostListPath', '').strip()
    if not pfad.startswith('/') or pfad.startswith('//'):
        raise ValueError('Ungueltiger Hostlistenpfad')
    xml = http('http://' + ip + ':49000' + pfad, timeout=20, tries=1)
    return _hostliste_netdev(xml)


def _netdev(ip):
    """Nur Abrufe serialisieren. Der Netz-Thread liest waehrenddessen den alten Stand."""
    with _netdev_abruf_lock:
        with _netdev_lock:
            seit, dev, ok = _netdev_cache.get(ip, (None, None, False))
        if seit is not None and time.monotonic() - seit < NETDEV_TTL_S:
            if not ok:
                raise ValueError('netDev nach Fehler noch gesperrt')
            return dev

        try:
            neu = _hostliste_laden(ip)
            if not isinstance(neu, dict) or not all(
                    isinstance(zeilen, list) and all(isinstance(g, dict) for g in zeilen)
                    for zeilen in (neu.get('active'), neu.get('passive'))):
                raise ValueError('Ungueltige Heimnetzliste')
        except Exception:
            with _netdev_lock:
                _netdev_cache[ip] = (time.monotonic(), dev, False)
            raise
        with _netdev_lock:
            _netdev_cache[ip] = (time.monotonic(), neu, True)
        return neu


def _netdev_stand(ip):
    """Nur lesen, auch waehrend eines Abrufs oder nach dessen Fehlschlag."""
    with _netdev_lock:
        return _netdev_cache.get(ip, (None, None, False))[1]


def _data_lua(ip, page, extra=None):
    sid = get_sid(ip)
    if not sid:
        raise ValueError('Keine SID')
    q = {'sid': sid, 'page': page, 'xhrId': 'all'}
    q.update(extra or {})
    try:
        roh = http('http://' + ip + '/data.lua', urllib.parse.urlencode(q).encode(),
                   tries=1, timeout=8)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            _sid_verwerfen(ip, sid)
        raise
    if not roh:
        raise ValueError('Keine Antwort von data.lua')
    if roh.lstrip().startswith(b'<') and b'login' in roh.lower():
        _sid_verwerfen(ip, sid)
        raise ValueError('Anmeldung erforderlich')
    antwort = json.loads(roh)
    if not isinstance(antwort, dict):
        raise ValueError('Ungueltige Antwort von data.lua')
    if antwort.get('page') == 'login' or antwort.get('sid') == '0000000000000000':
        _sid_verwerfen(ip, sid)
        raise ValueError('Anmeldung erforderlich')
    return antwort['data']


class Mitschnitt:
    """Dauer-Mitschnitt der LAN-Bruecke der Master-Box, nur Zaehler speichern.

    Murats Ja 13.12.2026 ("ja bau das ein"). Abschalten: netz_mitschnitt.aktiv=false.
    Waechter: FritzBox-CPU ueber cpu_max zweimal in Folge -> 30 Min Pause.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.z = NZ.Zaehler()
        self._geraete = None
        self.halt = threading.Event()
        self.pause_bis = 0.0  # ausschliesslich monotone Zeit
        self.letztes_paket = None
        self.hoch = 0
        self._zustand = threading.Lock()
        self._thread = None
        self._stop_offen = None
        self._bereit_ab = None
        self.ausgelassen = 0

    def _urls(self, sid):
        ip, iface = C['master_ip'], self.cfg['schnittstelle']
        q = urllib.parse.urlencode({'ifaceorminor': iface, 'snaplen': str(self.cfg['snaplen']),
                                    'filter': '', 'capture': 'Start', 'sid': sid})
        stop = urllib.parse.urlencode({'capture': 'Stop', 'sid': sid, 'ifaceorminor': iface})
        return ('http://%s/cgi-bin/capture_notimeout?%s' % (ip, q), 'http://%s/cgi-bin/capture_notimeout?%s' % (ip, stop))

    def start(self):
        with self._zustand:
            if self._thread is None and not self.halt.is_set():
                self._thread = threading.Thread(target=self._schleife, name='mitschnitt', daemon=True)
                self._thread.start()

    def stoppen(self):
        """Endgueltiger Stopp. Nur der Leser besitzt und schliesst den HTTP-Stream."""
        self.halt.set()
        with self._zustand:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=15)
            if thread.is_alive():
                raise RuntimeError('Mitschnitt-Thread haengt, Box-Stopp unbestaetigt')
        if self._stop_offen is not None:
            raise RuntimeError('Mitschnitt-Stopp auf der FritzBox unbestaetigt')

    def _box_stoppen(self):
        """Auch nach abgelaufener Sitzung einmal mit neuer SID stoppen."""
        ip = C['master_ip']
        sid = self._stop_offen
        for versuch in range(2):
            try:
                if not sid:
                    sid = get_sid(ip, kurz=True)
                    if not sid:
                        raise ValueError('Keine SID fuer Stopp')
                r = urllib.request.urlopen(self._urls(sid)[1], timeout=2)
                try:
                    antwort = r.read(4096).lower()
                    if b'login' in antwort or b'error' in antwort or b'fehler' in antwort:
                        raise ValueError('Stop nicht bestaetigt')
                finally:
                    r.close()
                self._stop_offen = None
                return
            except Exception as e:
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                _sid_verwerfen(ip, sid)
                sid = None
                print('Mitschnitt-Stopp fehlgeschlagen, Versuch', versuch + 1, type(e).__name__, flush=True)
        raise RuntimeError('Box-Stopp unbestaetigt')

    def _aktiv(self):
        return not self.halt.is_set() and time.monotonic() >= self.pause_bis

    def _messluecke(self):
        # Erst das naechste ganze 5-s-Fenster ist belastbar.
        with self._zustand:
            self.letztes_paket = None
            jetzt = time.time()
            takt = self.z.fenster_s
            ab = jetzt - jetzt % takt + takt
            self.z.neustart(ab)
            self._bereit_ab = time.monotonic() + (ab - jetzt) + takt

    def _lesen(self, r):
        # read1 wartet nicht auf einen vollen 64-KiB-Block. Kurzer Socket-
        # Timeout begrenzt die Stoppzeit auch bei stiller Box.
        lesen = getattr(r, 'read1', r.read)
        leser = NZ.PcapLeser(self.z)
        self._messluecke()
        # Bis zu 3/4 eines Kerns fuer den Parser, 100 ms Reserve fuer Spitzen.
        # Wartezeit auf andere Threads kostet kein CPU-Budget. Bei Ueberlast
        # weiter abholen, keine Warteschlange aufbauen.
        budget = 0.1
        vorher = time.monotonic()
        warnen_ab = 0
        gestartet = False
        while self._aktiv():
            block = lesen(65536)
            if not block:
                raise EOFError('Stream beendet')
            beginn = time.monotonic()
            budget = max(-0.1, min(0.1, budget + 0.75 * (beginn - vorher)))
            vorher = beginn
            auslassen = budget <= 0
            cpu = time.thread_time()
            anzahl = leser.futter(block, auslassen=auslassen)
            budget -= time.thread_time() - cpu
            ende = time.monotonic()
            if not anzahl:
                continue
            if auslassen:
                self.ausgelassen += anzahl
                self._messluecke()
                if ende >= warnen_ab:
                    print('Mitschnitt ueberlastet, Pakete ausgelassen gesamt:', self.ausgelassen, flush=True)
                    warnen_ab = ende + 30
                continue
            if not gestartet:
                print('Mitschnitt laeuft', flush=True)
                gestartet = True
            with self._zustand:
                self.letztes_paket = ende

    def _stream(self):
        ip = C['master_ip']
        sid = get_sid(ip, kurz=True)
        if not sid:
            raise ValueError('Keine SID')
        if not self._aktiv():
            return
        req = urllib.request.Request(self._urls(sid)[0], headers={'User-Agent': 'lisa-netzzaehler'})
        # Ab hier kann die Box auch dann mitschneiden, wenn die Startantwort fehlt.
        self._stop_offen = sid
        try:
            r = urllib.request.urlopen(req, timeout=2)
            try:
                self._lesen(r)
            finally:
                r.close()
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()
            # HTML statt pcap, EOF und 403 koennen auch vor dem Cache-Ablauf auftreten.
            _sid_verwerfen(ip, sid)
            raise
        finally:
            with self._zustand:
                self.letztes_paket = None
                self._bereit_ab = None
            self._box_stoppen()

    def _schleife(self):
        while not self.halt.is_set():
            try:
                # Die CPU-Pause sperrt Starts, aber keinen ausstehenden Stopp.
                if self._stop_offen is not None:
                    self._box_stoppen()
                rest = self.pause_bis - time.monotonic()
                if rest > 0:
                    self.halt.wait(rest)
                elif not self.halt.is_set():
                    self._stream()
            except Exception as e:
                if not self.halt.is_set():
                    print('Mitschnitt unterbrochen:', type(e).__name__, flush=True)
                    self.halt.wait(30)

    def macs(self, netdev):
        # Der Hauptzyklus ersetzt die Liste als Ganzes.
        if self._geraete is netdev:
            return
        geaendert = self.z.setze_macs(P.netz_macs(netdev, C['netz_geraete']))
        self._geraete = netdev
        if geaendert and self._bereit_ab is not None:
            # Vor der ersten Zuordnung lief alles unter _rest. Auch nach einem
            # Wechsel darf die alte Zuordnung keine Messung vortaeuschen.
            self._messluecke()

    def cpu_pruefen(self):
        if not self._aktiv():
            return None
        try:
            cu = _data_lua(C['master_ip'], 'ecoStat', {'xhr': 1, 'lang': 'de', 'useajax': 1}).get('cpuutil', {})
            ser = cu.get('series') or []
            ser = ser[0] if ser and isinstance(ser[0], list) else ser
            last = float(ser[-1])
            if not 0 <= last <= 100:
                raise ValueError('Ungueltige CPU-Last')
        except Exception as e:
            self.hoch = 0
            print('Mitschnitt-CPU nicht gelesen:', type(e).__name__, flush=True)
            return None
        self.hoch = self.hoch + 1 if last > self.cfg['cpu_max'] else 0
        if self.hoch >= 2:
            with self._zustand:
                self.hoch = 0
                self.pause_bis = time.monotonic() + 1800
            print('Mitschnitt 30 Min Pause: FritzBox-CPU', last, '%', flush=True)
        return last

    def verkehr(self):
        """Keine Messung waehrend Start, Pause, Ausfall oder Wiederverbindung."""
        with self._zustand:
            jetzt = time.monotonic()
            if (not self._aktiv() or self.letztes_paket is None or jetzt < self._bereit_ab
                    or jetzt - self.letztes_paket > 120):
                return None
            return self.z.stand()


_mitschnitt = [None]


def _online_monitor(ip):
    """Leitungswerte ueber TR-064, in der Form der frueheren data.lua-Seite netMoni.

    FRITZ!OS 8.51 kennt netMoni nicht mehr und liefert dafuer nach ~10 s die Uebersicht.
    Alle *_bps-Werte der Box sind Byte/s, neueste zuerst, 20 Werte im 5-s-Abstand.
    """
    def holen(dienst, ctrl, aktion, inner=''):
        antwort = tr064(ip, 'urn:dslforum-org:service:' + dienst + ':1', '/upnp/control/' + ctrl, aktion, inner, timeout=8)
        return {e.tag.split('}')[-1]: (e.text or '').strip() for e in ET.fromstring(antwort).iter()}

    m = holen('WANCommonInterfaceConfig', 'wancommonifconfig1', 'X_AVM-DE_GetOnlineMonitor',
              '<NewSyncGroupIndex>0</NewSyncGroupIndex>')

    def reihe(feld):
        return [int(x) for x in m.get(feld, '').split(',') if x.strip()]

    down, up = reihe('Newds_current_bps'), reihe('Newus_current_bps')
    if not down or not up:
        raise ValueError('Online-Monitor ohne Messwerte')
    ppp = 'WANPPPConnection' in holen('Layer3Forwarding', 'layer3forwarding',
                                      'GetDefaultConnectionService').get('NewDefaultConnectionService', '')
    status = holen(*(('WANPPPConnection', 'wanpppconn1') if ppp else ('WANIPConnection', 'wanipconnection1')),
                   'GetStatusInfo').get('NewConnectionStatus')
    return {'sync_groups': [{'ds_bps_curr': down, 'ds_mc_bps_curr': reihe('Newmc_current_bps'),
                             'us_default_bps_curr': up,
                             'downstream': int(m.get('Newmax_ds') or 0) * 8, 'upstream': int(m.get('Newmax_us') or 0) * 8}],
            'connections': [{'connected': status == 'Connected'}], 'sampling_interval': 5000}


def lies_netz(*, cpu_pruefen=True, geraete_lesen=_netdev_stand):
    """Internet-Leitung (Online-Monitor) + Netzgeraete der Master-Box, nur lesend. None bei Fehler."""
    ip = C['master_ip']
    try:
        m = _mitschnitt[0]
        if m is not None and cpu_pruefen:
            m.cpu_pruefen()  # auch wenn netMoni oder netDev ausfaellt
        mon = _online_monitor(ip)
        try:
            dev = geraete_lesen(ip)
        except Exception as e:
            print('Heimnetzliste nicht aktualisiert:', type(e).__name__, flush=True)
            dev = _netdev_stand(ip)
        verkehr = None
        if m is not None:
            if dev is not None:
                m.macs(dev)
            elif m._geraete is not None:
                dev = m._geraete
            if dev is not None:
                verkehr = m.verkehr()
        return P.netz_auswerten(mon, dev, C['netz_geraete'], verkehr=verkehr)
    except Exception as e:
        print('Netz nicht gelesen:', type(e).__name__, flush=True)
        return None


def _netz_senden(cl, netz):
    down = (netz.get('leitung') or {}).get('down_mbit')
    try:
        schreibe_json_atomar(NETZ_JSON, netz)
    except (OSError, ValueError) as e:
        print('Netz-Datei nicht geschrieben:', type(e).__name__, flush=True)
    zustand = cl.publish('fritzgps/netz/down', str(down) if down is not None else 'unknown')
    attribute = cl.publish('fritzgps/netz/attr', json.dumps(netz))
    if zustand.rc or attribute.rc:
        raise ConnectionError('MQTT-Netzmeldung abgelehnt')


def _netz_schleife(cl, halt):
    # Nur die synchrone Schleife im Hauptthread hat keinen Personenzyklus.
    # Der Dienst startet immer einen eigenen Thread mit reinem Cache-Zugriff.
    geraete_lesen = _netdev if threading.current_thread() is threading.main_thread() else _netdev_stand
    takt = min(C['netz_takt_s'], NETZ_HERZSCHLAG_S)
    zuletzt = None
    herzschlag = cpu_ab = 0.0
    pause = takt
    faellig = time.monotonic()
    while not halt.is_set():
        start = time.monotonic()
        try:
            # CPU-Waechter beibehalten, ohne ecoStat in jedem kurzen Takt abzurufen.
            pruefen = start >= cpu_ab
            netz = lies_netz(cpu_pruefen=pruefen, geraete_lesen=geraete_lesen)
            if pruefen:
                cpu_ab = time.monotonic() + 60
            if halt.is_set():
                return
            if netz is not None:
                inhalt = {k: v for k, v in netz.items() if k != 'stand'}
                if inhalt != zuletzt or start >= herzschlag:
                    _netz_senden(cl, netz)
                    zuletzt = inhalt
                    herzschlag = faellig + NETZ_HERZSCHLAG_S
                pause = takt
                # Feste Termine ohne Drift. Zu dicht am Herzschlag beide Abfragen zusammenlegen.
                faellig += takt
                if herzschlag - faellig < NETZ_MIN_TAKT_S:
                    faellig = herzschlag
                jetzt = time.monotonic()
                if faellig <= jetzt:
                    faellig = jetzt + NETZ_MIN_TAKT_S
                halt.wait(faellig - jetzt)
                continue
        except Exception as e:
            print('Netz-Takt fehlgeschlagen:', type(e).__name__, flush=True)
        pause = min(2 * pause, NETZ_HERZSCHLAG_S)
        halt.wait(pause)
        faellig = time.monotonic()


def fremd_name(mac):
    return _namecache.get(mac.upper(), mac[-8:])


def ist_gast(mac):
    nm = fremd_name(mac).lower()
    return not any(d in nm for d in DAUER_NAME)


def load_fp():
    try:
        with open(FP, encoding='utf-8') as f:
            fp = json.load(f)
        for raeume in fp.values():
            for d in raeume.values():
                if d.get('box') is not None and not isinstance(d['box'], str):
                    raise ValueError('Ungueltige Box')
                for sig in [d.get('sig'), *(d.get('vektor') or {}).values()]:
                    if sig is not None and type(sig) not in (int, float):
                        raise ValueError('Ungueltiges Signal')
        return fp
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError, RecursionError) as e:
        print('Fingerprints unlesbar, nur Etage:', type(e).__name__, flush=True)
        return None  # defekte Datei bei Kalibrierung nicht ueberschreiben


def vektor_distanz(fp_vektor, live_vektor):
    shared = [b for b in fp_vektor if b in live_vektor and fp_vektor[b] is not None and live_vektor[b] is not None]
    if not shared:
        return None
    summe = sum(abs(fp_vektor[b] - live_vektor[b]) for b in shared)
    fehlend = [b for b in fp_vektor if b not in live_vektor]
    return (summe / len(shared)) + len(fehlend) * 8


def position(name, boxsig, fp):
    if not boxsig:
        return {'anwesend': False, 'raum': 'Abwesend', 'etage': '-', 'etage_nr': -1, 'box': None, 'signal': None, 'vektor': {}}
    box, sig = max(boxsig.items(), key=lambda x: (x[1] if x[1] is not None else -999))
    etage = box_etage(box)
    raum = etage
    cands = []
    for r, d in fp.get(name, {}).items():
        fpv = d.get('vektor') or ({d.get('box'): d.get('sig')} if d.get('box') else {})
        dist = vektor_distanz(fpv, boxsig)
        if dist is not None:
            cands.append((r, dist))
    if cands:
        bm = min(cands, key=lambda x: x[1])
        if bm[1] <= 18:
            raum = bm[0]
    return {'anwesend': True, 'raum': raum, 'etage': etage, 'etage_nr': ETAGE_NR.get(etage, -1), 'box': box,
            'signal': sig, 'vektor': boxsig}


def db_init():
    c = sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS verlauf(ts INTEGER, person TEXT, anwesend INTEGER, raum TEXT, etage TEXT, beste_box TEXT, signal INTEGER, vektor TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS gaeste(ts INTEGER, mac TEXT, name TEXT, etage TEXT, box TEXT, signal INTEGER)")
    c.commit(); c.close()


def db_write(table, rows):
    try:
        c = sqlite3.connect(DB)
        if table == 'verlauf':
            c.executemany('INSERT INTO verlauf VALUES(?,?,?,?,?,?,?,?)', rows)
        else:
            c.executemany('INSERT INTO gaeste VALUES(?,?,?,?,?,?)', rows)
        c.commit(); c.close()
    except Exception as e:
        print('DB-Fehler:', str(e)[:60], flush=True)


AUFBEWAHRUNG_TAGE = 60


def cleanup_alt():
    try:
        grenze = int(time.time()) - AUFBEWAHRUNG_TAGE * 86400
        c = sqlite3.connect(DB)
        c.execute('DELETE FROM verlauf WHERE ts<?', (grenze,))
        c.execute('DELETE FROM gaeste WHERE ts<?', (grenze,))
        c.commit()
        try:
            c.execute('VACUUM')
        except Exception:
            pass
        c.close()
    except Exception as e:
        print('Cleanup-Fehler:', str(e)[:60], flush=True)


def mqtt_discovery(cl, personen):
    dev = {'identifiers': ['fritzgps'], 'name': 'FritzBox Personen-GPS', 'manufacturer': 'Lisa'}
    for p in personen:
        cl.publish('homeassistant/sensor/fritzgps_' + p.id + '/config', json.dumps({
            'name': 'Position ' + p.name, 'unique_id': 'fritzgps_' + p.id,
            'state_topic': 'fritzgps/' + p.id + '/raum', 'json_attributes_topic': 'fritzgps/' + p.id + '/attr',
            'icon': 'mdi:map-marker-account', 'device': dev}), retain=True)
    cl.publish('homeassistant/button/fritzgps_live/config', json.dumps({
        'name': 'GPS Live verfolgen', 'unique_id': 'fritzgps_live', 'icon': 'mdi:radar',
        'command_topic': 'fritzgps/cmd/live', 'payload_press': 'go', 'device': dev}), retain=True)
    cl.publish('homeassistant/sensor/fritzgps_gaeste/config', json.dumps({
        'name': 'Gaeste im Haus', 'unique_id': 'fritzgps_gaeste',
        'state_topic': 'fritzgps/gaeste/anzahl', 'json_attributes_topic': 'fritzgps/gaeste/attr',
        'icon': 'mdi:account-question', 'device': dev}), retain=True)
    cl.publish('homeassistant/sensor/fritzgps_netz/config', json.dumps({
        'name': 'Internet Leitung', 'unique_id': 'fritzgps_netz', 'unit_of_measurement': 'Mbit/s',
        'state_topic': 'fritzgps/netz/down', 'json_attributes_topic': 'fritzgps/netz/attr',
        'icon': 'mdi:web', 'device': dev}), retain=True)


def _www(quelle, ziel):
    if C.get('www_kopie'):
        subprocess.run(['sudo', '-n', 'cp', quelle, WWW + ziel], capture_output=True, timeout=8, check=True)


def schreibe_json_atomar(pfad, daten, indent=None):
    tmp = pfad + '.' + os.urandom(8).hex() + '.tmp'
    f = open(tmp, 'x', encoding='utf-8')
    try:
        with f:
            json.dump(daten, f, ensure_ascii=False, indent=indent, allow_nan=False)
        os.replace(tmp, pfad)
    except (OSError, ValueError, TypeError, RecursionError):
        os.unlink(tmp)
        raise


def _personname_je_mac(personen):
    """MAC -> Personname fuer Debug/Mesh-Ansicht (MAC-Liste + per Name erkannte MACs)."""
    out = {}
    for p in personen:
        for m in p.macs:
            out[m] = p.name
    for m, n in _namecache.items():
        pp, _ = P.finde_person(m, n, personen)
        if pp:
            out[m] = pp.name
    return out


def schreibe_mesh_full(boxinfo, personen):
    try:
        jetzt = time.time(); namen = _personname_je_mac(personen)
        bi = dict(boxinfo); boxen = []
        for bname, bip, betage in C['boxen']:
            roh = bi.get(bname); geraete = []
            if roh:
                for mac, sig in sorted(roh.items(), key=lambda kv: -(kv[1] if kv[1] is not None else -999)):
                    nm = namen.get(mac, '')
                    geraete.append({'mac': mac, 'name': nm, 'bekannt': bool(nm), 'signal': sig if sig is not None else 0})
            boxen.append({'name': bname, 'ip': bip, 'etage': betage, 'geantwortet': roh is not None,
                          'anzahl': len(geraete), 'geraete': geraete})
        cross = {}
        for bn, sm in boxinfo:
            for mac, sig in sm.items():
                cross.setdefault(mac, {})[bn] = sig if sig is not None else 0
        mehrfach = [{'mac': m, 'name': namen.get(m, ''), 'boxen': b, 'anzahl': len(b)} for m, b in cross.items() if len(b) >= 2]
        mehrfach.sort(key=lambda x: -x['anzahl'])
        schreibe_json_atomar(MESH_JSON, {'timestamp': jetzt, 'timestamp_iso': datetime.datetime.fromtimestamp(jetzt).isoformat(timespec='seconds'),
                                         'boxen': boxen, 'mehrfach_gesehen': mehrfach, 'geraete_gesamt': sum(b['anzahl'] for b in boxen)})
        _www(MESH_JSON, 'mesh_full.json')
    except Exception as e:
        print('[mesh-full]', str(e)[:80], flush=True)


def schreibe_debug(boxinfo, boxen_ok, person_rows, dauer, personen):
    try:
        jetzt = time.time(); namen = _personname_je_mac(personen)
        bi = dict(boxinfo); boxen_dbg = []
        for bname, bip, betage in C['boxen']:
            roh = bi.get(bname); gers = []
            if roh:
                for mac, sig in sorted(roh.items(), key=lambda kv: -(kv[1] if kv[1] is not None else -999)):
                    gers.append({'mac': mac, 'name': namen.get(mac, ''), 'signal': sig if sig is not None else 0})
            boxen_dbg.append({'name': bname, 'ip': bip, 'etage': betage, 'geantwortet': roh is not None, 'gesehen': len(gers), 'geraete': gers})
        pers_dbg = []
        for r in person_rows:
            try:
                vek = json.loads(r[7]) if r[7] else {}
            except Exception:
                vek = {}
            pers_dbg.append({'person': r[1], 'anwesend': bool(r[2]), 'raum': r[3], 'etage': r[4], 'beste_box': r[5],
                             'signal': r[6], 'vektor': vek, 'box_anzahl': len(vek)})
        schreibe_json_atomar(DEBUG_JSON, {'timestamp': jetzt, 'timestamp_iso': datetime.datetime.fromtimestamp(jetzt).isoformat(timespec='seconds'),
                                          'version': VERSION, 'zyklus_dauer_s': round(float(dauer), 2), 'boxen_konfiguriert': len(C['boxen']),
                                          'boxen_ok': len(boxen_ok), 'boxen': boxen_dbg, 'personen': pers_dbg})
        _www(DEBUG_JSON, 'debug.json')
    except Exception as e:
        print('[debug-json]', str(e)[:80], flush=True)


def ein_zyklus(personen, halter, fp, jetzt=None):
    """Sammeln + Zuordnen + Halten. -> (boxen_ok, boxinfo, status{pid: pos})."""
    boxen_ok, boxinfo = sammle_alle()
    if _namecache_ts[0] is None or time.monotonic() - _namecache_ts[0] >= NAMEN_NEU_LADEN_S:
        _namen_aktuell[0] = refresh_namecache()
    treffer = P.zuordnen(boxinfo, _namecache if _namen_aktuell[0] else {}, personen)
    jetzt = time.time() if jetzt is None else jetzt
    status = {}
    for p in personen:
        t = treffer.get(p.id)
        pos = position(p.name, t['vektor'] if t else {}, fp or {})
        pos['erkannt_ueber'] = t['ueber'] if t else None
        if not t and p.namen and not _namen_aktuell[0]:
            # Eine fehlende Namensliste belegt weder Sichtung noch Abwesenheit.
            status[p.id] = halter.ohne_messung(p.id, pos, jetzt)
        else:
            status[p.id] = halter.schritt(p.id, pos, jetzt, boxen_ok)
    return boxen_ok, boxinfo, status, treffer


def trocken():
    """Ein Zyklus ohne MQTT/DB/www. Ausgabe nur anonym (Zaehlungen, Person-Nummern)."""
    personen = P.lade_personen(C['personen'])
    t0 = time.monotonic()
    boxen_ok, boxinfo, status, treffer = ein_zyklus(personen, P.Halter(C['abwesend_nach_s']), load_fp())
    print('version', VERSION, '| boxen_ok', len(boxen_ok), '/', len(C['boxen']), '| wlan_geraete',
          sum(len(g) for _b, g in boxinfo), '| namen_bekannt', len(_namecache), '| dauer_s', round(time.monotonic() - t0, 1))
    for i, p in enumerate(personen, 1):
        s = status[p.id]
        print(' P%d zuhause=%s stockwerk=%s ueber=%s' % (i, s['zuhause'], s.get('etage'), s.get('erkannt_ueber')))
    feed = P.feed(personen, status, C['boxen'], boxen_ok, T_NORMAL)
    print('feed_bytes', len(json.dumps(feed)), '| zuhause_anzahl', feed['zuhause_anzahl'])
    n = lies_netz()
    if n is None:
        print('netz: nicht gelesen')
    else:
        ln = n['leitung'] or {}
        print('netz: leitung', 'ok' if n['leitung'] else 'fehlt', '| down_mbit', ln.get('down_mbit'), '| up_mbit', ln.get('up_mbit'),
              '| max', ln.get('down_max_mbit'), '/', ln.get('up_max_mbit'), '| verlauf', len(ln.get('verlauf_down_mbit') or []),
              '| geraete konfiguriert', len(n['geraete']), 'online', sum(1 for g in n['geraete'] if g['online']))


def main():
    import paho.mqtt.client as mqtt
    personen = P.lade_personen(C['personen'])
    halter = P.Halter(C['abwesend_nach_s'])
    try:
        with open(HALTER_JSON, encoding='utf-8') as f:
            halter.laden(json.load(f), jetzt=time.time())
    except FileNotFoundError:
        print('Noch kein gespeicherter Halter-Stand', flush=True)
    except (OSError, ValueError, RecursionError) as e:
        print('Halter-Lesefehler:', type(e).__name__, flush=True)
    mq = C['mqtt']
    cl = mqtt.Client(client_id='fritzgps61')
    cl.username_pw_set(mq['user'], mq['passwort'])

    def on_msg(c, u, m):
        if m.topic == 'fritzgps/cmd/live':
            live_until[0] = time.time() + LIVE_DAUER; print('LIVE', flush=True)
        elif m.topic == 'fritzgps/cmd/kalib':
            try:
                p = m.payload.decode().strip()
                info = json.loads(p)
            except json.JSONDecodeError:
                info = p  # auch Klartext-Raumnamen unterstuetzen
            except (ValueError, RecursionError):
                print('Ungueltige Kalibrierungsnachricht', flush=True)
                return
            if isinstance(info, str):
                info = {'raum': info}
            if not isinstance(info, dict) or not isinstance(info.get('raum'), str) or not info['raum'].strip():
                print('Ungueltiger Kalibrierungsraum', flush=True)
                return
            kalib_req.append(info)

    def on_connect(c, u, flags, rc, properties=None):
        if rc != 0:
            print('MQTT-Verbindung abgelehnt:', rc, flush=True)
            return
        c.subscribe('fritzgps/cmd/live'); c.subscribe('fritzgps/cmd/kalib')
        mqtt_discovery(c, personen)

    cl.on_message = on_msg
    cl.on_connect = on_connect
    cl.on_connect_fail = lambda c, u: print('MQTT nicht erreichbar', flush=True)
    cl.connect_async(mq['host'], mq.get('port', 1883), 60)
    cl.loop_start()
    signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))
    try:
        if C['netz_mitschnitt']['aktiv']:
            _mitschnitt[0] = Mitschnitt(C['netz_mitschnitt'])
            _mitschnitt[0].start()
        _dienst(cl, personen, halter)
    finally:
        try:
            if _mitschnitt[0] is not None:
                _mitschnitt[0].stoppen()
                _mitschnitt[0] = None
        finally:
            cl.disconnect()
            cl.loop_stop()


def _geraete_schleife(halt):
    # Der Personenzyklus kann bis zu fuenf Minuten schlafen.
    while not halt.is_set():
        try:
            _netdev(C['master_ip'])
        except Exception as e:
            print('Heimnetzliste nicht aktualisiert:', type(e).__name__, flush=True)
        halt.wait(NETDEV_TTL_S)


def _dienst(cl, personen, halter):
    halt = threading.Event()
    netz = threading.Thread(target=_netz_schleife, args=(cl, halt), name='netz', daemon=True)
    geraete = threading.Thread(target=_geraete_schleife, args=(halt,), name='geraete', daemon=True)
    netz.start()
    try:
        geraete.start()
        _personen_dienst(cl, personen, halter)
    finally:
        halt.set()
        netz.join(timeout=15)
        if geraete.ident is not None:
            geraete.join(timeout=15)
        if geraete.is_alive():
            print('Geraete-Thread beim Dienstende noch aktiv', flush=True)
        if netz.is_alive():
            print('Netz-Thread beim Dienstende noch aktiv', flush=True)


def _personen_dienst(cl, personen, halter):
    db_bereit = False
    print('FritzGPS v%s gestartet, %d Personen, %d Boxen' % (VERSION, len(personen), len(C['boxen'])), flush=True)
    runde = 0; dt = T_NORMAL
    while True:
        try:
            runde += 1
            if not db_bereit:
                try:
                    db_init()
                    db_bereit = True
                except sqlite3.Error as e:
                    print('DB-Startfehler:', str(e)[:60], flush=True)
            if db_bereit and runde % 500 == 1:
                cleanup_alt()
            _t0 = time.monotonic()
            fp = load_fp()
            boxen_ok, boxinfo, status, treffer = ein_zyklus(personen, halter, fp)
            info = kalib_req.popleft() if kalib_req else None
            if info and fp is not None:
                raum = info['raum']; welches = info.get('geraet')
                aufg = {}
                for p in personen:
                    if welches and p.name.lower() != str(welches).lower():
                        continue
                    bs = (treffer.get(p.id) or {}).get('vektor') or {}
                    if bs:
                        bb = max(bs.items(), key=lambda x: (x[1] if x[1] is not None else -999))
                        fp.setdefault(p.name, {})[raum] = {'box': bb[0], 'sig': bb[1], 'vektor': bs, 'ts': int(time.time())}
                        aufg[p.name] = {'box': bb[0], 'sig': bb[1]}
                try:
                    schreibe_json_atomar(FP, fp, indent=1)
                except (OSError, ValueError) as e:
                    print('Kalibrierung nicht gespeichert:', type(e).__name__, flush=True)
                else:
                    print('KALIBRIERT', raum, ':', aufg, flush=True)
                    cl.publish('fritzgps/kalib/result', json.dumps({'raum': raum, 'aufgenommen': aufg, 'ts': int(time.time())}), retain=True)
            bewegung = False; rows = []; now = int(time.time())
            for p in personen:
                pos = status[p.id]
                cl.publish('fritzgps/' + p.id + '/raum', pos['raum'], retain=True)
                cl.publish('fritzgps/' + p.id + '/attr', json.dumps({
                    'anwesend': pos['anwesend'], 'zuhause': pos['zuhause'], 'etage': pos['etage'], 'etage_nr': pos['etage_nr'],
                    'dbm': pos['signal'], 'signal_pct': pos['signal'], 'raum': pos['raum'], 'box': pos['box'],
                    'vektor': pos['vektor'], 'boxen_befragt': boxen_ok, 'gehalten': pos['gehalten'],
                    'erkannt_ueber': pos.get('erkannt_ueber'), 'seit': pos['seit'], 'zuletzt_gesehen': pos['zuletzt_gesehen'],
                    'art': p.art, 'version': VERSION}), retain=True)
                rows.append((now, p.name, 1 if pos['anwesend'] else 0, pos['raum'], pos['etage'], pos['box'], pos['signal'], json.dumps(pos['vektor'])))
                if pos['anwesend'] and _letzte_etage.get(p.id) != pos['etage_nr']:
                    bewegung = True
                _letzte_etage[p.id] = pos['etage_nr'] if pos['anwesend'] else None
            if db_bereit:
                db_write('verlauf', rows)
            schreibe_debug(boxinfo, boxen_ok, rows, time.monotonic() - _t0, personen)
            schreibe_mesh_full(boxinfo, personen)
            gaeste = []
            try:
                person_macs = {m for t in treffer.values() for m in t['macs']}
                fremde = {}
                for bn, g in boxinfo:
                    for mac, sig in g.items():
                        if mac not in person_macs:
                            fremde.setdefault(mac, {})[bn] = sig
                grows = []
                for mac, bs in fremde.items():
                    if not bs or not ist_gast(mac):
                        continue
                    bb = max(bs.items(), key=lambda x: (x[1] if x[1] is not None else -999))
                    et = box_etage(bb[0])
                    gaeste.append({'name': fremd_name(mac), 'mac': mac, 'etage': et, 'box': bb[0], 'signal': bb[1]})
                    grows.append((now, mac, fremd_name(mac), et, bb[0], bb[1]))
                if boxen_ok and _namen_aktuell[0]:
                    cl.publish('fritzgps/gaeste/anzahl', str(len(gaeste)), retain=True)
                    cl.publish('fritzgps/gaeste/attr', json.dumps({'gaeste': gaeste, 'liste': [g['name'] for g in gaeste]}), retain=True)
                    if grows and db_bereit:
                        db_write('gaeste', grows)
            except Exception as ge:
                print('Gaeste-Fehler:', str(ge)[:60], flush=True)
            anwesend = [p.id for p in personen if status[p.id]['zuhause']]
            if time.time() < live_until[0]:
                dt = T_LIVE
            elif bewegung:
                dt = T_BEWEGUNG
            elif anwesend:
                dt = T_NORMAL
            else:
                dt = T_RUHE
            try:
                schreibe_json_atomar(HALTER_JSON, halter.speichern())
            except (OSError, ValueError) as e:
                print('Halter-Schreibfehler:', type(e).__name__, flush=True)
            anzahl = len(gaeste) if boxen_ok and _namen_aktuell[0] else None
            schreibe_json_atomar(FEED_JSON, P.feed(personen, status, C['boxen'], boxen_ok, dt, anzahl))
            print(time.strftime('%H:%M:%S'), 'boxen=' + str(len(boxen_ok)), 'zuhause=' + str(len(anwesend)),
                  'gaeste=' + str(anzahl), 'LIVE' if time.time() < live_until[0] else ('bewegung' if bewegung else 'normal'), flush=True)
        except Exception as e:
            print('Fehler:', str(e)[:100], flush=True); dt = T_NORMAL
        time.sleep(dt)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='FritzBox Personen-GPS v' + VERSION)
    ap.add_argument('--trocken', action='store_true', help='ein Zyklus ohne MQTT/DB/www, anonyme Ausgabe')
    ap.add_argument('--config', default=CFG)
    a = ap.parse_args()
    C.update(lade_config(a.config))
    trocken() if a.trocken else main()

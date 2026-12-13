"""Verkehr je Geraet aus dem FritzBox-Mitschnitt, nur Zaehler.

snaplen begrenzt den Ausschnitt, garantiert aber keine inhaltsfreien Pakete.
Keine Paketdaten oder Zieladressen protokollieren oder persistieren.
Vorbild: github.com/arn-c0de/fritzdump (MIT), github.com/iAbdurahmon/wifi-track (MIT).
"""
import ipaddress
import struct
import threading
import time
from bisect import bisect_right
from collections import OrderedDict, deque

FENSTER_S = 5
FENSTER_ANZAHL = 20
_VLAN = (0x8100, 0x88A8, 0x9100)
_TYP = struct.Struct("!H").unpack_from


def _grenzen(*netze):
    """Disjunkte Sondernetze als [Anfang, Ende) in Netzwerk-Bytefolge."""
    grenzen = []
    for netz in map(ipaddress.ip_network, netze):
        grenzen.extend((netz.network_address.packed, (netz.broadcast_address + 1).packed))
    return tuple(sorted(grenzen))


# Kein Objekt und kein Adresscache je Paket. IPv4 ab 224 wird vorab verworfen.
_LOKAL4 = _grenzen("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                   "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
                   "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24")
_LOKAL6 = _grenzen("2001:db8::/32", "2002::/16", "3fff::/20")


def _privat(ip):
    if len(ip) == 4:
        return bisect_right(_LOKAL4, ip) & 1
    if ip[0] & 0xe0 != 0x20:  # ausserhalb des globalen Unicast-Bereichs 2000::/3
        return True
    if ip[:2] == b"\x20\x01" and ip[2] < 2:  # Protokollzuweisungen mit Ausnahmen
        return not ipaddress.IPv6Address(ip).is_global
    return bisect_right(_LOKAL6, ip) & 1


def _ip_offset(rahmen):
    typ = _TYP(rahmen, 12)[0]
    off = 14
    while typ in _VLAN and len(rahmen) >= off + 4:
        typ = _TYP(rahmen, off + 2)[0]
        off += 4
    return typ, off


def _richtung(rahmen, macs):
    if len(rahmen) < 14 or (rahmen[0] | rahmen[6]) & 1:
        return None  # Ethernet-Gruppenadresse, auch Broadcast
    dst, src = rahmen[:6], rahmen[6:12]
    sender, ziel = macs.get(src), macs.get(dst)
    if src == dst or (sender is not None and ziel is not None):
        return None
    typ, off = _ip_offset(rahmen)
    if typ == 0x0800 and len(rahmen) >= off + 20:
        a, b = rahmen[off + 12:off + 16], rahmen[off + 16:off + 20]
        if a[0] >= 224 or b[0] >= 224 or not a[0] or not b[0]:
            return None
    elif typ == 0x86DD and len(rahmen) >= off + 40:
        a, b = rahmen[off + 8:off + 24], rahmen[off + 24:off + 40]
        if a[:8] == b[:8] or a[0] == 255 or b[0] == 255:
            return None  # gleiches /64 oder Multicast
    else:
        return None

    if sender is not None:
        return None if _privat(b) else (sender, 1)
    if ziel is not None:
        return None if _privat(a) else (ziel, 0)
    # Unbekannte Geraete (auch Gaeste) nur bei eindeutiger Richtung.
    lokal_a, lokal_b = _privat(a), _privat(b)
    if lokal_a != lokal_b:
        return "_rest", int(lokal_a)
    return None


class Zaehler:
    """Summen je Geraet und Richtung. Nur vollendete Zeitfenster ausgeben."""

    def __init__(self, macs=None, fenster_s=FENSTER_S, anzahl=FENSTER_ANZAHL):
        if fenster_s <= 0 or anzahl <= 0:
            raise ValueError("Fenstergroesse und Anzahl muessen positiv sein")
        self.fenster_s = fenster_s
        self.anzahl = anzahl
        self._lock = threading.Lock()
        self.macs = {}
        self.setze_macs(macs or {})
        self._fenster = deque(maxlen=anzahl)  # [(start_ts, {id: (down, up)})]
        self._aktuell_start = None
        self._aktuell = {}
        self.pakete = 0
        self.gezaehlt = 0

    def setze_macs(self, macs):
        neu = {bytes.fromhex(str(m).replace("-", "").replace(":", "")): gid
               for m, gid in macs.items() if m}
        with self._lock:
            if self.macs == neu:
                return False
            self.macs = neu
            return True

    def neustart(self, ab=None):
        """Keine alten Spitzen oder kuenstlichen Nullwerte nach einer Messluecke."""
        with self._lock:
            self._fenster.clear()
            self._aktuell_start = ab
            self._aktuell = {}

    def _rolle(self, ts):
        start = ts - ts % self.fenster_s
        if self._aktuell_start is None:
            self._aktuell_start = start
        if start - self._aktuell_start > self.anzahl * self.fenster_s:
            # Auch nach grossem Zeitsprung hoechstens anzahl Schleifendurchlaeufe.
            self._aktuell_start = start - self.anzahl * self.fenster_s
            self._aktuell = {}
        while start > self._aktuell_start:
            self._fenster.append((self._aktuell_start, self._aktuell))
            self._aktuell = {}
            self._aktuell_start += self.fenster_s
        return start

    def paket(self, ts, rahmen, laenge):
        """rahmen: gekuerzter Ethernet-Kopf, laenge: Originallaenge."""
        with self._lock:
            self.pakete += 1
            treffer = _richtung(rahmen, self.macs)
            if treffer is None:
                return
            gid, richtung = treffer
            start = self._rolle(ts)
            f = self._aktuell
            if start < self._aktuell_start:
                # stand() kann zwischen Empfangszeit und Sperre das Fenster schliessen.
                f = next((f for s, f in reversed(self._fenster) if s == start), None)
                if f is None:
                    return  # ausserhalb der Historie
            d, u = f.get(gid, (0, 0))
            f[gid] = (d, u + laenge) if richtung else (d + laenge, u)
            self.gezaehlt += 1

    def stand(self, jetzt=None):
        """Kopie der fertigen Fenster. Die Tupel darin sind unveraenderlich."""
        with self._lock:
            self._rolle(time.time() if jetzt is None else jetzt)
            fenster = [f.copy() for _, f in self._fenster]

        def mbit(b):
            return round(b * 8 / self.fenster_s / 1e6, 2)

        out = {}
        for gid in {gid for f in fenster for gid in f}:
            reihe = [mbit(sum(f.get(gid, (0, 0)))) for f in fenster]
            d, u = fenster[-1].get(gid, (0, 0))
            out[gid] = {"down_mbit": mbit(d), "up_mbit": mbit(u),
                        "spitze_mbit": max(reihe), "verlauf_mbit": reihe}
        return out


class PcapLeser:
    """Ein Leser je HTTP-Verbindung. Nur den unvollstaendigen Rest behalten."""

    def __init__(self, zaehler, uhr=time.time):
        self.z = zaehler
        self.uhr = uhr  # None = Zeitstempel aus dem pcap
        self.puffer = b""
        self.kopf = None
        self._bruecke = OrderedDict()
        self.dubletten = 0

    def _doppelt(self, frame, orig, us, iface, art):
        # Kuznetzov: ifindex und Linux-Pakettyp. Identische Daten allein sind
        # kein Beleg (z.B. TCP-Wiederholung). Nur ein passendes Paar verbrauchen.
        if len(frame) < 14:
            return False
        # VLAN kann beim Uebergang hinzugefuegt/entfernt werden. Keine Rohdaten
        # aufbewahren. Gleiche Vergleichslaenge bei snaplen=96 bis Doppel-Tag.
        if _TYP(frame, 12)[0] in _VLAN:
            _, off = _ip_offset(frame)
            key = hash((frame[:12] + frame[off - 2:off + 74], orig - (off - 14)))
            vlan = hash(frame[12:off - 2])
        else:
            key = hash((frame[:88], orig))
            vlan = None
        alt = self._bruecke.pop(key, None)
        if alt is not None:
            zeit, port, pkt, tag = alt
            if (0 <= us - zeit <= 1000 and (tag is None or vlan is None or tag == vlan)
                    and ((pkt == 4) != (art == 4) or (zeit == us and port != iface))):
                return True
        self._bruecke[key] = (us, iface, art, vlan)
        if len(self._bruecke) > 512:
            self._bruecke.popitem(last=False)
        return False

    def futter(self, daten, *, auslassen=False):
        """Vollstaendige Saetze im Block. Bei Ueberlast nur Satzgrenzen verfolgen."""
        buf = self.puffer + daten
        pos = 0
        if self.kopf is None:
            if len(buf) < 24:
                self.puffer = buf
                return 0
            arten = {b"\xd4\xc3\xb2\xa1": ("<", False, 16), b"\xa1\xb2\xc3\xd4": (">", False, 16),
                     b"\x4d\x3c\xb2\xa1": ("<", True, 16), b"\xa1\xb2\x3c\x4d": (">", True, 16),
                     b"\x34\xcd\xb2\xa1": ("<", False, 24), b"\xa1\xb2\xcd\x34": (">", False, 24)}
            if buf[:4] not in arten:
                raise ValueError("kein pcap-Stream")
            endian, ns, sk = arten[buf[:4]]
            snap, linktyp = struct.unpack_from(endian + "II", buf, 16)
            if linktyp != 1 or not snap:
                raise ValueError("kein Ethernet-pcap mit snaplen")
            lesen = struct.Struct(endian + ("IIIII2xB1x" if sk == 24 else "IIII")).unpack_from
            self.kopf = lesen, ns, sk, min(snap, 262144)
            pos = 24
        lesen, ns, sk, limit = self.kopf
        anzahl = 0
        while len(buf) - pos >= sk:
            if sk == 24:
                sek, teil, incl, orig, iface, art = lesen(buf, pos)
            else:
                sek, teil, incl, orig = lesen(buf, pos)
            if not 0 < incl <= limit or orig < incl:
                raise ValueError("Paketlaenge unplausibel")
            ende = pos + sk + incl
            if ende > len(buf):
                break
            anzahl += 1
            if auslassen:
                pos = ende
                continue
            frame = buf[pos + sk:ende]
            pos = ende
            if sk == 24:
                if art in (1, 2):  # PACKET_BROADCAST / PACKET_MULTICAST
                    continue
                if self._doppelt(frame, orig, sek * 1000000 + teil, iface, art):
                    self.dubletten += 1
                    continue
            ts = self.uhr() if self.uhr else sek + teil / (1e9 if ns else 1e6)
            self.z.paket(ts, frame, orig)
        self.puffer = buf[pos:]
        if auslassen and anzahl:
            self._bruecke.clear()
        return anzahl

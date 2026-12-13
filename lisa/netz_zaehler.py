"""Verkehr je Geraet aus dem FritzBox-Mitschnitt zaehlen (nur Paketkoepfe, nur Zaehler).

Die Master-Box streamt ueber /cgi-bin/capture_notimeout einen pcap-Mitschnitt der
LAN-Bruecke. Mit kleinem snaplen schickt die Box nur die Koepfe (Ethernet + IP), keine
Inhalte. Hier wird je Paket nur gezaehlt: welches Geraet (MAC), Richtung, Laenge -
und nur, wenn die Gegenseite im Internet liegt. Keine Zieladressen, keine Inhalte,
nichts wird gespeichert ausser den Byte-Summen je 5-s-Fenster.

Vorbild: github.com/arn-c0de/fritzdump (MIT), github.com/iAbdurahmon/wifi-track (MIT).
Reine Logik (Zaehler) ohne Netz, damit testbar; der Stream-Teil steht in fritzgps.py.
"""
import ipaddress
import struct
import threading
import time
from collections import deque

FENSTER_S = 5
FENSTER_ANZAHL = 20


def _mac(b):
    return ":".join("%02X" % x for x in b)


def _privat(ip):
    return ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_loopback or ip.is_reserved \
        or ip.is_unspecified or (ip.version == 4 and ip in _CGNAT)


_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class Zaehler:
    """Byte-Summen je MAC und Richtung in festen Zeitfenstern.

    macs: {MAC: id} - nur diese Geraete werden einzeln gezaehlt, der Rest als "_rest".
    """

    def __init__(self, macs=None, fenster_s=FENSTER_S, anzahl=FENSTER_ANZAHL):
        self.fenster_s = fenster_s
        self.anzahl = anzahl
        self.macs = {}
        self.setze_macs(macs or {})
        self._lock = threading.Lock()
        self._fenster = deque(maxlen=anzahl)   # [(start_ts, {id: [down, up]})]
        self._aktuell_start = None
        self._aktuell = {}
        self.pakete = 0
        self.gezaehlt = 0

    def setze_macs(self, macs):
        self.macs = {str(m).upper().replace("-", ":"): i for m, i in macs.items() if m}

    def _rolle(self, ts):
        start = ts - ts % self.fenster_s
        if self._aktuell_start is None:
            self._aktuell_start = start
        while start > self._aktuell_start:
            self._fenster.append((self._aktuell_start, self._aktuell))
            self._aktuell = {}
            self._aktuell_start += self.fenster_s

    def paket(self, ts, rahmen, laenge):
        """rahmen: Ethernet-Kopf ab Byte 0 (gekuerzt), laenge: Originallaenge des Pakets."""
        self.pakete += 1
        if len(rahmen) < 14:
            return
        dst, src = rahmen[0:6], rahmen[6:12]
        typ = struct.unpack("!H", rahmen[12:14])[0]
        off = 14
        while typ in (0x8100, 0x88A8) and len(rahmen) >= off + 4:   # VLAN-Tags
            typ = struct.unpack("!H", rahmen[off + 2:off + 4])[0]
            off += 4
        try:
            if typ == 0x0800 and len(rahmen) >= off + 20:
                sip = ipaddress.IPv4Address(rahmen[off + 12:off + 16])
                dip = ipaddress.IPv4Address(rahmen[off + 16:off + 20])
            elif typ == 0x86DD and len(rahmen) >= off + 40:
                sip = ipaddress.IPv6Address(rahmen[off + 8:off + 24])
                dip = ipaddress.IPv6Address(rahmen[off + 24:off + 40])
            else:
                return
        except ValueError:
            return
        smac, dmac = _mac(src), _mac(dst)
        if smac in self.macs and not _privat(dip):
            gid, richtung = self.macs[smac], 1           # Upload
        elif dmac in self.macs and not _privat(sip):
            gid, richtung = self.macs[dmac], 0           # Download
        elif not _privat(dip) and _privat(sip):
            gid, richtung = "_rest", 1
        elif not _privat(sip) and _privat(dip):
            gid, richtung = "_rest", 0
        else:
            return
        with self._lock:
            self._rolle(ts)
            z = self._aktuell.setdefault(gid, [0, 0])
            z[richtung] += laenge
            self.gezaehlt += 1

    def stand(self, jetzt=None):
        """{id: {"down_mbit", "up_mbit", "verlauf_mbit": [..aelteste zuerst..]}} aus fertigen Fenstern."""
        jetzt = time.time() if jetzt is None else jetzt
        with self._lock:
            self._rolle(jetzt)
            fenster = list(self._fenster)
        ids = {gid for _s, f in fenster for gid in f}
        out = {}
        for gid in ids:
            reihe = [f.get(gid, [0, 0]) for _s, f in fenster]
            mbit = lambda b: round(b * 8 / self.fenster_s / 1e6, 2)
            letzt = reihe[-1] if reihe else [0, 0]
            out[gid] = {"down_mbit": mbit(letzt[0]), "up_mbit": mbit(letzt[1]),
                        "spitze_mbit": max((mbit(d + u) for d, u in reihe), default=0.0),
                        "verlauf_mbit": [mbit(d + u) for d, u in reihe]}
        return out


class PcapLeser:
    """Liest einen klassischen pcap-Stream (Bytes in Stuecken) und ruft zaehler.paket()."""

    def __init__(self, zaehler, uhr=time.time):
        self.z = zaehler
        self.uhr = uhr   # Empfangszeit statt Box-Uhr (None = Zeitstempel aus dem pcap)
        self.puffer = b""
        self.kopf = None   # (endian, ns, satzkopf)

    def futter(self, daten):
        self.puffer += daten
        if self.kopf is None:
            if len(self.puffer) < 24:
                return
            magic = self.puffer[:4]
            # klassisch, Nanosekunden, und Kuznetzov-pcap (FritzBox: Satzkopf 24 statt 16 Byte)
            arten = {b"\xd4\xc3\xb2\xa1": ("<", False, 16), b"\xa1\xb2\xc3\xd4": (">", False, 16),
                     b"\x4d\x3c\xb2\xa1": ("<", True, 16), b"\xa1\xb2\x3c\x4d": (">", True, 16),
                     b"\x34\xcd\xb2\xa1": ("<", False, 24), b"\xa1\xb2\xcd\x34": (">", False, 24)}
            if magic not in arten:
                raise ValueError("kein pcap-Stream (vielleicht pcapng)")
            self.kopf = arten[magic]
            linktyp = struct.unpack(self.kopf[0] + "I", self.puffer[20:24])[0]
            if linktyp != 1:
                raise ValueError("Linktyp %d statt Ethernet" % linktyp)
            self.puffer = self.puffer[24:]
        e, ns, sk = self.kopf
        while len(self.puffer) >= sk:
            sek, teil, incl, orig = struct.unpack(e + "IIII", self.puffer[:16])
            if incl > 262144:
                raise ValueError("Paketlaenge unplausibel")
            if len(self.puffer) < sk + incl:
                return
            ts = self.uhr() if self.uhr else sek + teil / (1e9 if ns else 1e6)
            self.z.paket(ts, self.puffer[sk:sk + incl], orig)
            self.puffer = self.puffer[sk + incl:]

"""Kuenstliche Pakete fuer Tests und lokale Durchsatzmessung. Kein Netzverkehr."""
import ipaddress
import os
import struct
import sys
import time
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lisa"))
import netz_zaehler as NZ

BOX, PC, TV, GAST = [bytes.fromhex("0200000000%02x" % i) for i in range(1, 5)]
MACS = {PC.hex(":"): "pc", TV.hex("-"): "tv"}
LAN, FERN = "192.0.2.2", "192.0.2.200"
LAN6, FERN6 = "2001:db8:1::2", "2001:db8:2::1"


def testnetz():
    # Nur die Grenzen der Dokumentationsbereiche versetzen. Kein Ersatz der
    # Parser-/Zaehlerfunktionen: IPv4 ab .128 und beide IPv6-/64 gelten als global.
    v4, v6 = list(NZ._LOKAL4), list(NZ._LOKAL6)
    v4[v4.index(ipaddress.ip_address("192.0.2.0").packed) + 1] = ipaddress.ip_address("192.0.2.128").packed
    v6[v6.index(ipaddress.ip_address("2001:db8::").packed)] = ipaddress.ip_address("2001:db8:ffff::").packed
    return patch.multiple(NZ, _LOKAL4=tuple(v4), _LOKAL6=tuple(v6))


def rahmen(dst=PC, src=BOX, von=FERN, nach=LAN, tags=b""):
    a, b = ipaddress.ip_address(von), ipaddress.ip_address(nach)
    if a.version == 4:
        ip = b"\x08\x00\x45\x00\x05\xce" + bytes(8)
    else:
        ip = b"\x86\xdd\x60" + bytes(7)
    return dst + src + tags + ip + a.packed + b.packed


def kopf(endian=">"):
    return struct.pack(endian + "IHHiIII", 0xA1B2CD34, 2, 4, 0, 0, 96, 1)


def satz(frame, us=0, iface=1, typ=0, orig=1500, endian=">"):
    return struct.pack(endian + "IIIIIHBB", 100, us, len(frame), orig, iface, 0, typ, 0) + frame


def stromtest(block):
    """12 s mit 80.000 Paketen/s durch den Lesepfad des Dienstes, ohne HTTP."""
    import fritzgps
    dienst = fritzgps.Mitschnitt({})
    dienst.z.setze_macs(MACS)
    teil = block[:400 * 120]
    start = time.perf_counter()

    class Quelle:
        anzahl = 0

        def read(self, n):
            if self.anzahl == 2400:
                raise EOFError
            self.anzahl += 1
            time.sleep(max(0, start + self.anzahl / 200 - time.perf_counter()))
            return kopf() + teil if self.anzahl == 1 else teil

    with testnetz():
        try:
            dienst._lesen(Quelle())
        except EOFError:
            dauer = time.perf_counter() - start
    assert dienst.z.pakete + dienst.ausgelassen == 960000
    stand = dienst.verkehr()
    gesamt = sum(v["down_mbit"] + v["up_mbit"] for v in (stand or {}).values())
    wert = f"letztes volles Fenster {gesamt:.2f} Mbit/s" if stand is not None else "keine Messung"
    print(f"{dauer:.3f} s | verarbeitet {dienst.z.pakete} | ausgelassen {dienst.ausgelassen} | "
          f"{wert}")


if __name__ == "__main__":

    # 96 Byte snaplen, 24 Byte Satzkopf, wechselnde Richtung und IP-Version.
    frames = [rahmen(), rahmen(BOX, PC, LAN, FERN),
              rahmen(TV, BOX, FERN6, LAN6, b"\x81\x00\x00\x05"), rahmen(BOX, TV, LAN6, FERN6)]
    block = b"".join(satz((frames[i % 4] + i.to_bytes(4, "big")).ljust(96, b"\0"),
                          us=12*i, typ=4 if i % 2 else 0) for i in range(8192))
    if "--strom" in sys.argv:
        stromtest(block)
        sys.exit(0)
    stuecke = [block[i:i+65536] for i in range(0, len(block), 65536)]
    z = NZ.Zaehler(MACS)
    leser = NZ.PcapLeser(z)
    leser.futter(kopf())
    with testnetz():
        cpu = time.process_time()
        start = time.perf_counter()
        for _ in range(32):
            for stueck in stuecke:
                leser.futter(stueck)
        dauer = time.perf_counter() - start
        cpu = time.process_time() - cpu
    assert z.gezaehlt == z.pakete == 262144
    print(f"Python {sys.version.split()[0]} | {z.gezaehlt} Pakete in {dauer:.4f} s (CPU {cpu:.4f} s) | "
          f"{z.gezaehlt / dauer:.0f} Pakete/s")

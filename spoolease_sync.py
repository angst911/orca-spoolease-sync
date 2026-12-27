# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "SpoolEase Sync"
# description = "Copies opened spools and their remaining weight from a SpoolEase console into the Bambu cloud library shown by Bambu Filament Manager, and checks after slicing that the loaded spools hold enough filament."
# author = "Local"
# version = "0.4.3"
# ///
"""SpoolEase -> Bambu Filament Manager.

Three capabilities:

* "SpoolEase" (page): a tab listing the opened spools and what would change in
  the Bambu cloud library. Nothing is added or linked until Apply is pressed.
* "SpoolEase sync" (script): holds the settings; running it syncs weights now.
* "SpoolEase check" (slicing pipeline): after slicing, compares the grams needed
  with the spools the console says are in each slot, and shows a notification.
  It never blocks or changes a slice.

One background thread does all the work. It keeps the weights of linked spools
in step with the console, which counts filament used since the last weighing.

A spool is tracked by its SpoolEase id and the id of its library entry. Filament
ids name a product, not a spool (two gray PLA Basic spools share one), so they
only serve to find and to double-check matches.

The console is only read (GET). Cloud spools are never deleted.
The Bambu login is the one Open Bambu Networking keeps in obn.auth.json, the
same source Bambu Filament Manager uses. It is only sent to Bambu's API host.
"""

import csv
import http.client
import io
import json
import os
import queue
import re
import ssl
import sys
import threading
import time
import urllib.parse

try:
    import orca
except ImportError:  # offline tests
    orca = None

VERSION = "0.4.3"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {
    "console_url": "",
    "api_token": "",
    "skip_cert_check": False,
    "auto_update_weights": True,
    "notify_when_ok": True,
    "near_limit_g": 20,
}
UPDATE_INTERVAL_S = 600  # full comparison with the library
POLL_INTERVAL_S = 60     # quick look at the loaded spools
RETRY_INTERVAL_S = 120
MIN_CHANGE_G = 5         # while printing; smaller changes go out once the weight settles
TIMEOUT_S = 20
SAFE_NAME = 24           # characters; Bambu refused more than 30 in December 2026
TOO_LONG_RE = re.compile(r"too long|length|exceed|maximum", re.I)
NOTE_RE = re.compile(r"\bSpoolEase #(\d+)\b")

# Bambu's filament id -> [OrcaSlicer's id for the same product, vendor, type, name].
# OrcaSlicer 2.5 rewrites the ids printers report, so both forms turn up.
# <ID MAP>
BAMBU_IDS = {
    "GFA00": ["OFoiVqVM", "Bambu Lab", "PLA", "Bambu PLA Basic"],
    "GFA01": ["OFXIbw5D", "Bambu Lab", "PLA", "Bambu PLA Matte"],
    "GFA02": ["OFrKLeE3", "Bambu Lab", "PLA", "Bambu PLA Metal"],
    "GFA05": ["OFEGNJD4", "Bambu Lab", "PLA", "Bambu PLA Silk"],
    "GFA06": ["OFUanySo", "Bambu Lab", "PLA", "Bambu PLA Silk+"],
    "GFA07": ["OF9OlTWH", "Bambu Lab", "PLA", "Bambu PLA Marble"],
    "GFA08": ["OFDxfPgH", "Bambu Lab", "PLA", "Bambu PLA Sparkle"],
    "GFA09": ["OFaQMgRH", "Bambu Lab", "PLA", "Bambu PLA Tough"],
    "GFA10": ["OF342jVN", "Bambu Lab", "PLA", "Bambu PLA Tough+"],
    "GFA11": ["OFBSW57R", "Bambu Lab", "PLA-AERO", "Bambu PLA Aero"],
    "GFA12": ["OFEkPBwx", "Bambu Lab", "PLA", "Bambu PLA Glow"],
    "GFA13": ["OFDGigEI", "Bambu Lab", "PLA", "Bambu PLA Dynamic"],
    "GFA15": ["OFQ3e56w", "Bambu Lab", "PLA", "Bambu PLA Galaxy"],
    "GFA16": ["OFMjtqTC", "Bambu Lab", "PLA", "Bambu PLA Wood"],
    "GFA17": ["OFFbSnCD", "Bambu Lab", "PLA", "Bambu PLA Translucent"],
    "GFA18": ["OFnfxTvi", "Bambu Lab", "PLA", "Bambu PLA Lite"],
    "GFA19": ["OFTHDCqA", "Bambu Lab", "PLA", "Bambu PLA Pure"],
    "GFA50": ["OFEswT5W", "Bambu Lab", "PLA-CF", "Bambu PLA-CF"],
    "GFB00": ["OFhuaUQB", "Bambu Lab", "ABS", "Bambu ABS"],
    "GFB01": ["OFfBpSRI", "Bambu Lab", "ASA", "Bambu ASA"],
    "GFB02": ["OFXzQ4yL", "Bambu Lab", "ASA-AERO", "Bambu ASA-Aero"],
    "GFB50": ["OFknl9Iz", "Bambu Lab", "ABS-GF", "Bambu ABS-GF"],
    "GFB51": ["OF0wBGNx", "Bambu Lab", "ASA-CF", "Bambu ASA-CF"],
    "GFB60": ["OFOvv91M", "Polymaker", "ABS", "PolyLite ABS"],
    "GFB61": ["OFvrXuV7", "Polymaker", "ASA", "PolyLite ASA"],
    "GFB98": ["OFLPAxz3", "Generic", "ASA", "Generic ASA"],
    "GFB99": ["OFY9muEs", "Generic", "ABS", "Generic ABS"],
    "GFC00": ["OFKhMPeX", "Bambu Lab", "PC", "Bambu PC"],
    "GFC01": ["OFg57Nmc", "Bambu Lab", "PC", "Bambu PC FR"],
    "GFC99": ["OFLakOUI", "Generic", "PC", "Generic PC"],
    "GFG00": ["OFFvzqcd", "Bambu Lab", "PETG", "Bambu PETG Basic"],
    "GFG01": ["OFwPrlCM", "Bambu Lab", "PETG", "Bambu PETG Translucent"],
    "GFG02": ["OFovEIbw", "Bambu Lab", "PETG", "Bambu PETG HF"],
    "GFG03": ["OFdyfQvU", "Bambu Lab", "PETG", "Bambu PETG Matte"],
    "GFG50": ["OFTRZ8Y4", "Bambu Lab", "PETG-CF", "Bambu PETG-CF"],
    "GFG60": ["OF0UJcb6", "Polymaker", "PETG", "PolyLite PETG"],
    "GFG96": ["OF7lOgYF", "Generic", "PETG", "Generic PETG HF"],
    "GFG97": ["OFu1evlr", "Generic", "PCTG", "Generic PCTG"],
    "GFG98": ["OFoYSJKi", "Generic", "PETG-CF", "Generic PETG-CF"],
    "GFG99": ["OFYPdQJh", "Generic", "PETG", "Generic PETG"],
    "GFL00": ["OF5CgdDq", "Polymaker", "PLA", "PolyLite PLA"],
    "GFL01": ["OFW29a9R", "Polymaker", "PLA", "PolyTerra PLA"],
    "GFL03": ["OFqINlYj", "eSUN", "PLA", "eSUN PLA+"],
    "GFL04": ["OFc3xdm9", "Overture", "PLA", "Overture PLA"],
    "GFL05": ["OFBw6eEG", "Overture", "PLA", "Overture Matte PLA"],
    "GFL06": ["OFcytyoA", "Polymaker", "PETG", "Fiberon PETG-ESD"],
    "GFL50": ["OFkOviHk", "Polymaker", "PA6-CF", "Fiberon PA6-CF"],
    "GFL51": ["OFwaYjL6", "Polymaker", "PA-GF", "Fiberon PA6-GF"],
    "GFL52": ["OFX0ycRQ", "Polymaker", "PA-CF", "Fiberon PA12-CF"],
    "GFL53": ["OFS2tn6G", "Polymaker", "PA", "Fiberon PA612-CF"],
    "GFL54": ["OFHWSM21", "Polymaker", "PET-CF", "Fiberon PET-CF"],
    "GFL55": ["OFk8t9mz", "Polymaker", "PETG-CF", "Fiberon PETG-rCF"],
    "GFL95": ["OFmpMwxS", "Generic", "PLA", "Generic PLA High Speed"],
    "GFL96": ["OFesA6rF", "Generic", "PLA", "Generic PLA Silk"],
    "GFL98": ["OFWbdGsC", "Generic", "PLA-CF", "Generic PLA-CF"],
    "GFL99": ["OFDSrzZ8", "Generic", "PLA", "Generic PLA"],
    "GFN03": ["OFFNYwWR", "Bambu Lab", "PA-CF", "Bambu PA-CF"],
    "GFN04": ["OF2VFe4J", "Bambu Lab", "PA-CF", "Bambu PAHT-CF"],
    "GFN05": ["OFniMuTN", "Bambu Lab", "PA6-CF", "Bambu PA6-CF"],
    "GFN06": ["OF54B0S0", "Bambu Lab", "PPA-CF", "Bambu PPA-CF"],
    "GFN08": ["OFNk8bxk", "Bambu Lab", "PA-GF", "Bambu PA6-GF"],
    "GFN96": ["OF8Tlg47", "Generic", "PPA-GF", "Generic PPA-GF"],
    "GFN97": ["OF8tPByX", "Generic", "PPA-CF", "Generic PPA-CF"],
    "GFN98": ["OFQLcbps", "Generic", "PA-CF", "Generic PA-CF"],
    "GFN99": ["OFg8ndtj", "Generic", "PA", "Generic PA"],
    "GFP95": ["OFsijjtH", "Generic", "PP-GF", "Generic PP-GF"],
    "GFP96": ["OFXkm8q1", "Generic", "PP-CF", "Generic PP-CF"],
    "GFP97": ["OF1UNk9P", "Generic", "PP", "Generic PP"],
    "GFP98": ["OFd0Fv0k", "Generic", "PE-CF", "Generic PE-CF"],
    "GFP99": ["OFPklMI1", "Generic", "PE", "Generic PE"],
    "GFR98": ["OF74KeQR", "Generic", "PHA", "Generic PHA"],
    "GFR99": ["OFCD8qiU", "Generic", "EVA", "Generic EVA"],
    "GFS00": ["OFsHSVZc", "Bambu Lab", "PLA", "Bambu Support W"],
    "GFS01": ["OFQHiNJs", "Bambu Lab", "PA", "Bambu Support G"],
    "GFS02": ["OFAnyRUI", "Bambu Lab", "PLA", "Bambu Support For PLA"],
    "GFS03": ["OFMTK0UC", "Bambu Lab", "PA", "Bambu Support For PA/PET"],
    "GFS04": ["OFzyIxba", "Bambu Lab", "PVA", "Bambu PVA"],
    "GFS05": ["OFIfnzxC", "Bambu Lab", "PLA", "Bambu Support For PLA/PETG"],
    "GFS06": ["OFf6mfQO", "Bambu Lab", "ABS", "Bambu Support for ABS"],
    "GFS97": ["OFo2UF2C", "Generic", "BVOH", "Generic BVOH"],
    "GFS98": ["OFsFon5l", "Generic", "HIPS", "Generic HIPS"],
    "GFS99": ["OFDvXujf", "Generic", "PVA", "Generic PVA"],
    "GFSNL02": ["OFpW4gdi", "SUNLU", "PLA", "SUNLU PLA Matte"],
    "GFSNL03": ["OFMUWNkp", "SUNLU", "PLA", "SUNLU PLA+"],
    "GFSNL04": ["OFHmPYRy", "SUNLU", "PLA", "SUNLU PLA+ 2.0"],
    "GFSNL05": ["OFpPGSKG", "SUNLU", "PLA", "SUNLU Silk PLA+"],
    "GFSNL06": ["OFxUwUeW", "SUNLU", "PLA", "SUNLU PLA Marble"],
    "GFSNL07": ["OFLJ8S6I", "SUNLU", "PLA", "SUNLU Wood PLA"],
    "GFSNL08": ["OF2GCW1l", "SUNLU", "PETG", "SUNLU PETG"],
    "GFT01": ["OFHa48An", "Bambu Lab", "PET-CF", "Bambu PET-CF"],
    "GFT02": ["OF4RvVuU", "Bambu Lab", "PPS-CF", "Bambu PPS-CF"],
    "GFT97": ["OFq9svOz", "Generic", "PPS", "Generic PPS"],
    "GFT98": ["OF6rdQ6M", "Generic", "PPS-CF", "Generic PPS-CF"],
    "GFU00": ["OFvKUnLh", "Bambu Lab", "TPU", "Bambu TPU 95A HF"],
    "GFU01": ["OFVCkX5w", "Bambu Lab", "TPU", "Bambu TPU 95A"],
    "GFU02": ["OFIBbYO5", "Bambu Lab", "TPU-AMS", "Bambu TPU for AMS"],
    "GFU03": ["OFtkLO6q", "Bambu Lab", "TPU", "Bambu TPU 90A"],
    "GFU04": ["OFlfuj2k", "Bambu Lab", "TPU", "Bambu TPU 85A"],
    "GFU98": ["OFmN2lvw", "Generic", "TPU-AMS", "Generic TPU for AMS"],
    "GFU99": ["OFgbpcy9", "Generic", "TPU", "Generic TPU"],
}
# </ID MAP>
ORCA_TO_BAMBU = {row[0]: bambu for bambu, row in BAMBU_IDS.items()}


class SyncError(Exception):
    status = None  # HTTP status, when a server answered with an error


def log(msg):
    print("[spoolease_sync] %s" % msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------- helpers

def canon_id(fid):
    """One spelling per filament product: Bambu's id where there is one."""
    fid = str(fid or "").strip()
    return ORCA_TO_BAMBU.get(fid, fid)


def norm_hex(color):
    s = str(color or "").strip().lstrip("#")
    if len(s) in (6, 8) and all(c in "0123456789abcdefABCDEF" for c in s):
        return "#" + s[:6].upper()
    return ""


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def clamp_net(net, total):
    """Whole grams between empty and full, or None when unknown."""
    net = to_int(net)
    return None if net is None else max(0, min(net, total or net))


def to_int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError, OverflowError):
        return None


def https_json(host, port, method, path, headers, body=None, raw=False, who="server", verify=True):
    ctx = ssl.create_default_context()
    if not verify:  # only ever the console, and only if the user chose it
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT_S, context=ctx)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload, status = resp.read(), resp.status
    except PermissionError as e:
        raise SyncError("OrcaSlicer has not allowed access to %s yet. Allow it, then try again." % host) from e
    except ssl.SSLCertVerificationError as e:
        raise SyncError("The certificate of %s (%s) is not trusted: %s" % (who, host, e.verify_message)) from e
    except (OSError, http.client.HTTPException) as e:
        raise SyncError("Could not reach %s (%s): %s" % (who, host, e)) from e
    finally:
        conn.close()
    if status == 401:
        raise SyncError("%s rejected the login (401)." % who)
    if not 200 <= status < 300:
        err = SyncError("%s answered HTTP %d to %s %s: %s" % (
            who, status, method, path.split("?")[0], payload[:200].decode("utf-8", "replace")))
        err.status = status
        raise err
    if raw:
        return payload
    if not payload.strip():
        return {}
    try:
        return json.loads(payload)
    except ValueError as e:
        raise SyncError("%s sent a reply that is not JSON." % who) from e


# --------------------------------------------------------------------- console

SPOOL_FIELDS = 25


def parse_store(raw):
    """Spools from the console's store backup (bytes).

    The dump is a run of files, each announced by {"path":..., "length":...}.
    Only SPOOLS.DB is read: SPOOLS.DB1 is an older copy of the same table.
    """
    files, pos = {}, raw.find(b"\n") + 1
    while 0 < pos < len(raw):
        end = raw.find(b"\n", pos)
        end = len(raw) if end < 0 else end
        line = raw[pos:end].strip()
        pos = end + 1
        if not line:
            continue
        try:
            head = json.loads(line)
            path, length = head["path"], int(head["length"])
        except (ValueError, KeyError, TypeError) as e:
            raise SyncError("The console's backup format has changed; not reading it.") from e
        if pos + length > len(raw):
            raise SyncError("The console's backup was cut short.")
        files[path] = raw[pos:pos + length]
        pos += length
    if "/store/SPOOLS.DB" not in files:
        raise SyncError("The console's backup has no spool table.")
    try:
        version = str(json.loads(files["/store/SPOOLS.DBM"])["version"])
    except (KeyError, ValueError, TypeError) as e:
        raise SyncError("The console's backup has no spool table version.") from e
    if version.split(".")[0] != "1":
        raise SyncError("Spool table version %s is not supported." % version)

    spools = {}
    for row in csv.reader(io.StringIO(files["/store/SPOOLS.DB"].decode("utf-8"))):
        if not row or not row[0].isdigit():
            continue  # blank or a dashed-out deleted record
        if len(row) < SPOOL_FIELDS:
            raise SyncError("Spool %s has %d fields, expected %d." % (row[0], len(row), SPOOL_FIELDS))
        gross, core, new, total = (to_int(row[i]) for i in (11, 9, 10, 8))
        if core is None and new is not None and total is not None:
            core = new - total
        net = None
        if gross is not None and core is not None:
            # Same sum as the console: the last weighing minus what was printed since.
            net = clamp_net(gross - core - to_float(row[17]), total)
        spools[row[0]] = {
            "id": row[0], "type": row[2].strip(), "subtype": row[3].strip(), "color_name": row[4].strip(),
            "color": norm_hex(row[5].split(";")[0]), "brand": row[7].strip(), "total": total or 1000,
            "opened": gross is not None, "net": net, "filament_id": canon_id(row[12]),
            "count": to_int(row[23]) or 1,
        }
    return spools


def spool_name(s):
    return " ".join(x for x in (s["brand"], s["type"], s["subtype"], s["color_name"]) if x)


def slot_label(group, slot):
    gid, sid = to_int(group.get("native_id")), to_int(slot.get("native_id")) or 0
    if group.get("kind") == "External" or gid is None or gid in (254, 255):
        return "Ext" if gid != 254 else "Ext-L"
    if gid >= 128:
        return "HT-%s" % chr(ord("A") + gid - 128)
    return "%s%d" % (chr(ord("A") + gid), sid + 1)


def parse_slots(data):
    if not isinstance(data, dict) or not isinstance(data.get("printers"), list):
        raise SyncError("The console's slot list has changed format.")
    out = []
    for p in data["printers"]:
        for g in p.get("slot_groups") or []:
            for s in g.get("slots") or []:
                if s.get("spool_id"):
                    out.append({"printer": str(p.get("native_id") or ""), "label": slot_label(g, s),
                                "unit": str(g.get("native_id")), "slot": str(s.get("native_id")),
                                "spool_id": str(s["spool_id"]), "type": s.get("spool_material_type") or "",
                                "net": s.get("weight_net")})
    return out


def use_live_weights(spools, slots):
    """Loaded spools: the slot weight includes the print in progress, which the
    backup only gets later."""
    for s in slots:
        spool = spools.get(s["spool_id"])
        if spool and s["net"] is not None:
            spool["net"] = clamp_net(s["net"], spool["total"])
            spool["opened"] = True
    return spools


class Console:
    def __init__(self, cfg):
        if not str(cfg["console_url"]).strip():
            raise SyncError("No SpoolEase address yet. Add one in this plugin's settings.")
        url = urllib.parse.urlsplit(str(cfg["console_url"]).strip())
        if url.scheme != "https" or not url.hostname:
            raise SyncError("The console address must start with https://")
        if not cfg["api_token"]:
            raise SyncError("No SpoolEase API token yet. Add one in this plugin's settings.")
        self.host, self.port = url.hostname, url.port or 443
        self.headers = {"Authorization": "Bearer " + cfg["api_token"].strip()}
        self.verify = cfg.get("skip_cert_check") is not True

    def spools(self):
        return parse_store(https_json(self.host, self.port, "GET", "/api/internal/store-backup",
                                      self.headers, raw=True, who="SpoolEase", verify=self.verify))

    def slots(self):
        return parse_slots(https_json(self.host, self.port, "GET", "/api/internal/printers/slots",
                                      self.headers, who="SpoolEase", verify=self.verify))


# ----------------------------------------------------------------- Bambu cloud

def data_dir():
    p = HERE
    while os.path.dirname(p) != p:
        if os.path.basename(p).lower() == "orca_plugins":
            return os.path.dirname(p)
        p = os.path.dirname(p)
    return os.path.join(os.environ.get("APPDATA", ""), "OrcaSlicer")


class Cloud:
    PATH = "/v1/design-user-service/my/filament/v2"

    def __init__(self):
        try:
            with open(os.path.join(data_dir(), "obn.auth.json"), encoding="utf-8") as fh:
                auth = json.load(fh)
        except (OSError, ValueError) as e:
            raise SyncError("No Bambu login found. Sign in to your Bambu account in OrcaSlicer first.") from e
        if not auth.get("access_token"):
            raise SyncError("No Bambu login found. Sign in to your Bambu account in OrcaSlicer first.")
        region = str(auth.get("region") or "").lower()
        self.host = "api.bambulab.cn" if region in ("china", "cn") else "api.bambulab.com"
        self.headers = {"Authorization": "Bearer " + auth["access_token"], "Content-Type": "application/json",
                        "Accept": "application/json", "User-Agent": "OrcaSlicer-SpoolEaseSync/" + VERSION}

    def _call(self, method, path, body=None):
        return https_json(self.host, 443, method, path, self.headers, body, who="Bambu cloud")

    def list(self):
        out = []
        for _ in range(50):
            d = self._call("GET", "%s?offset=%d&limit=100" % (self.PATH, len(out)))
            if not isinstance(d, dict) or not isinstance(d.get("hits", []), list):
                raise SyncError("Bambu cloud's library reply has changed format.")
            hits = [h for h in d.get("hits") or [] if isinstance(h, dict)]
            out += hits
            if not hits or len(out) >= (to_int(d.get("total")) or 0):
                break
        return out

    def create(self, body):
        """Bambu refuses names that are too long (over 30 characters in December
        2026), so a rejected entry is sent again with a shorter one."""
        names = shorter_names(body["displayName"])
        for i, name in enumerate(names):
            try:
                return self._call("POST", self.PATH, dict(body, displayName=name))
            except SyncError as e:
                log("create %r (%d characters): %s" % (name, len(name), e))
                if i + 1 == len(names) or not (e.status in (400, 413, 422) or
                                               e.status and TOO_LONG_RE.search(str(e))):
                    raise

    def set_weight(self, spool, net, total=None):
        body = {"id": int(spool["id"]), "netWeight": int(net), "filamentName": spool.get("filamentName") or "Filament"}
        if total:
            body["totalNetWeight"] = int(total)
        self._call("PUT", self.PATH, body)


def shorter_names(name):
    """The name, then without a color code like "(10802)", then cut to SAFE_NAME."""
    plain = re.sub(r"\s*\(\d+\)$", "", name)
    short = plain if len(plain) <= SAFE_NAME else plain[:SAFE_NAME + 1].rsplit(" ", 1)[0][:SAFE_NAME]
    return list(dict.fromkeys((name, plain, short)))


def create_body(s):
    known = BAMBU_IDS.get(s["filament_id"])
    name = known[3] if known else " ".join(x for x in (s["brand"], s["type"], s["subtype"]) if x)
    return {
        "createType": "manual",
        "filamentVendor": known[1] if known else (s["brand"] or "Generic"),
        "filamentType": s["type"] or "PLA", "filamentName": name, "filamentId": s["filament_id"],
        "isSupport": False, "color": s["color"] or "#808080", "colorType": 0,
        "totalNetWeight": s["total"], "netWeight": s["net"], "rolls": 1,
        "displayName": ("%s %s" % (name, s["color_name"])).strip(),
        "note": "SpoolEase #%s" % s["id"],
    }


# ------------------------------------------------------------------------ sync

def missing_total(c, s):
    """The full-spool weight to fill in, when the library entry has none.
    Without it Filament Manager cannot show how much is left."""
    return None if (to_int(c.get("totalNetWeight")) or 0) > 0 else s["total"]


def looks_like(s, c):
    """Same filament and nearly the same color, or the same brand, type and color name."""
    name = " ".join(str(c.get(k) or "") for k in ("displayName", "filamentName", "filamentVendor")).lower()
    same_kind = canon_id(c.get("filamentId")) == s["filament_id"] or (
        s["brand"].lower() in name and str(c.get("filamentType") or "").upper() == s["type"].upper())
    named = len(s["color_name"]) > 3 and s["color_name"].lower() in name
    return bool(same_kind and s["brand"]) and (color_gap(norm_hex(c.get("color")), s["color"]) <= CLOSE_COLOR or named)


def describe(c):
    net = to_int(c.get("netWeight"))
    return "%s (%s)" % (c.get("displayName") or c.get("filamentName") or "unnamed",
                        "no weight" if not net else "%d g" % net)


def resolve_links(spools, cloud, saved):
    """SpoolEase id -> cloud id, from saved links and from our note on the cloud spool."""
    by_id = {str(c.get("id")): c for c in cloud}
    links = {sid: cid for sid, cid in saved.items() if cid in by_id and sid in spools}
    taken = set(links.values())
    for c in cloud:
        m = NOTE_RE.search(str(c.get("note") or ""))
        cid = str(c.get("id"))
        if m and m.group(1) in spools and m.group(1) not in links and cid not in taken:
            links[m.group(1)] = cid
            taken.add(cid)
    return links


def make_plan(spools, cloud, links, slots=()):
    """Rows for the sync window. Changes nothing."""
    by_id = {str(c.get("id")): c for c in cloud}
    where = {s["spool_id"]: s["label"] for s in slots}
    taken = set(links.values())

    def key(fid, color):
        return canon_id(fid), norm_hex(color)

    free, wanting = {}, {}
    for c in cloud:
        if str(c.get("id")) not in taken:
            free.setdefault(key(c.get("filamentId"), c.get("color")), []).append(c)
    todo = [s for s in spools.values() if s["opened"]]
    for s in todo:
        if s["id"] not in links:
            wanting.setdefault(key(s["filament_id"], s["color"]), []).append(s["id"])

    # Look-alikes: suggest the pairing with the closest weights; the tab offers the rest.
    suggested, used = {}, set()
    pairs = [(abs((to_int(c.get("netWeight")) or 0) - (spools[sid]["net"] or 0)), int(sid), str(c["id"]))
             for k, ids in wanting.items() if k[0] for sid in ids if spools[sid]["net"] is not None
             for c in free.get(k, [])]
    for _, sid, cid in sorted(pairs):
        if str(sid) not in suggested and cid not in used:
            suggested[str(sid)] = cid
            used.add(cid)

    rows = []
    for s in sorted(todo, key=lambda x: int(x["id"])):
        bambu = s["brand"].lower().startswith("bambu")
        known = BAMBU_IDS.get(s["filament_id"])
        row = {"spool": s["id"], "name": spool_name(s), "color": s["color"], "net": s["net"],
               "fid": known[0] if known else s["filament_id"], "linked": s["id"] in links,
               "slot": where.get(s["id"], ""), "cloud": "", "tick": False, "action": "none", "why": ""}
        rows.append(row)
        if s["net"] is None:
            row["why"] = "No empty-spool weight in SpoolEase, so what is left is unknown"
            continue
        if s["id"] in links:
            c = by_id[links[s["id"]]]
            row["cloud"] = links[s["id"]]
            old = to_int(c.get("netWeight"))
            if missing_total(c, s):
                row.update(action="update", tick=True, why="Library entry has no full-spool weight")
            elif old == s["net"]:
                row["why"] = "Up to date"
            else:
                row.update(action="update", tick=True, why="Library says %s g" % ("?" if old is None else old))
            theirs = canon_id(c.get("filamentId"))
            if theirs and s["filament_id"] and theirs != s["filament_id"]:
                row["why"] += ". Check this link: the library entry has a different filament ID"
            twins = [x for v in free.values() for x in v if looks_like(s, x)]
            if twins:
                row["why"] += ". Possible duplicate in the library: " + ", ".join(describe(x) for x in twins)
            continue
        k = key(s["filament_id"], s["color"])
        matches = free.get(k, []) if k[0] else []
        if matches:
            row["options"] = [["link", str(x["id"]), "Link to %s" % describe(x)] for x in matches] + \
                [["create", "", "Add as new"]]
            c = by_id.get(suggested.get(s["id"]))
            if c:
                row.update(action="link", cloud=str(c["id"]))
            else:
                row.update(action="create")
            if len(matches) == 1 and len(wanting[k]) == 1:
                row.update(tick=not bambu and not c.get("RFID"),
                           why="Same filament and color is already in the library")
            else:
                row["why"] = "%d opened and %d in the library look the same. Check the choice, then tick" % (
                    len(wanting[k]), len(matches))
        elif any(looks_like(s, x) for v in free.values() for x in v):
            twins = [x for v in free.values() for x in v if looks_like(s, x)]
            row.update(action="create", why="Library already has something similar: %s. Tick only if this is a different spool"
                       % ", ".join(describe(x) for x in twins))
        else:
            row.update(action="create", tick=not bambu,
                       why="Bambu spool: tick to add it" if bambu else "Not in the library")
    return rows


def apply_rows(rows, spools, cloud_api, cloud, links, save):
    """Carry out the chosen rows. Links are saved after each step, so a failure
    half way never makes the next run add the same spool twice."""
    by_id = {str(c.get("id")): c for c in cloud}
    done = {"create": 0, "link": 0, "update": 0}
    for r in rows:
        s = spools[r["spool"]]
        if r["action"] == "create":
            before = set(by_id)
            cloud_api.create(create_body(s))
            by_id = {str(c.get("id")): c for c in cloud_api.list()}
            new = [i for i in by_id if i not in before]
            marked = [i for i in new if "SpoolEase #%s" % s["id"] == str(by_id[i].get("note") or "").strip()]
            pick = marked if len(marked) == 1 else new
            if len(pick) != 1:
                raise SyncError("Spool %s was sent, but its new library entry could not be identified. "
                                "Stopped so nothing is added twice; check the library." % s["id"])
            links[s["id"]] = pick[0]
            save(links)
        elif r["action"] in ("link", "update"):
            c = by_id.get(r["cloud"])
            if c is None:
                raise SyncError("Library spool %s is gone. Sync and try again." % r["cloud"])
            if any(cid == r["cloud"] and sid != s["id"] for sid, cid in links.items()):
                raise SyncError("Two spools can't be linked to the same library entry (#%s)." % s["id"])
            if to_int(c.get("netWeight")) != s["net"] or missing_total(c, s):
                total = missing_total(c, s)
                cloud_api.set_weight(c, s["net"], total)
                c["netWeight"] = s["net"]
                if total:
                    c["totalNetWeight"] = total
            links[s["id"]] = r["cloud"]
            save(links)
        else:
            continue
        done[r["action"]] += 1
    return done


_storage = None  # set in on_load; never guessed, since losing the links could add spools twice


def storage_dir():
    if not _storage:
        raise SyncError("OrcaSlicer did not provide a storage folder for this plugin.")
    return _storage


def load_links():
    path = os.path.join(storage_dir(), "links.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            return {str(k): str(v) for k, v in json.load(fh).items()}
    except (OSError, ValueError, AttributeError) as e:
        raise SyncError("links.json is damaged; fix or remove it: %s" % path) from e


def write_json(name, data, **options):
    """Replace a file in one go. A second OrcaSlicer window runs this plugin too,
    so each uses its own temporary file and waits out a clash."""
    path = os.path.join(storage_dir(), name)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, **options)
    for attempt in range(5):
        try:
            return os.replace(tmp, path)
        except PermissionError:  # open in the other window
            if attempt == 4:
                raise
            time.sleep(0.1)


def save_links(links):
    write_json("links.json", links, indent=1)


def save_slot_map(slots, links, spools):
    """For the patched Filament Manager: which library entry sits in which slot.
    See patch_filament_manager.py."""
    printers = {}
    for s in slots:
        printers.setdefault(s["printer"], {})["%s:%s" % (s["unit"], s["slot"])] = {
            "library_id": links.get(s["spool_id"]), "net": to_int(s["net"]),
            "filament_id": spools.get(s["spool_id"], {}).get("filament_id", "")}
    write_json("slots.json", {"time": time.time(), "printers": printers, "linked": sorted(links.values())})


# ----------------------------------------------------------------- slice check

def parse_gcode(path):
    """Grams per filament from the comments OrcaSlicer writes at both ends of the file."""
    chunk = 1024 * 1024
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        raw = fh.read(chunk)
        if size > chunk:
            fh.seek(max(chunk, size - chunk))
            raw += b"\n" + fh.read()
    vals = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith("; ") and " = " in line:
            k, v = line[2:].split(" = ", 1)
            vals[k.strip()] = v.strip()

    def items(k):
        return [x.strip().strip('"') for x in vals.get(k, "").split(";")]

    def at(lst, i):
        return lst[i] if i < len(lst) else ""

    ids, colors, types = items("filament_ids"), items("filament_colour"), items("filament_type")
    names = items("filament_settings_id")
    need = {}
    for i, g in enumerate(vals.get("filament used [g]", "").split(",")):
        try:
            grams = float(g)
        except ValueError:
            continue
        if grams <= 0:
            continue
        f = {"id": canon_id(at(ids, i)), "color": norm_hex(at(colors, i)), "type": at(types, i),
             "name": at(names, i).split(" @")[0] or at(types, i) or "Filament %d" % (i + 1), "grams": 0.0}
        need.setdefault((f["id"], f["color"], f["type"]), f)["grams"] += grams
    return list(need.values())


CLOSE_COLOR = 60  # RGB distance; a project's black is often #161616, the spool's #000000


def color_gap(a, b):
    if not a or not b:
        return 999
    return sum((int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) ** 2 for i in (1, 3, 5)) ** 0.5


STATUS_ORDER = ["low", "choose", "missing", "unknown", "near", "ok"]


def check(need, slots, spools, near_g=20):
    """Compare the need with the loaded spools. When several loaded spools fit
    and only some have enough, say which, since a plugin cannot see the slot
    picked in the Send dialog."""
    loaded = [dict(s, color=spools.get(s["spool_id"], {}).get("color", ""),
                   id=spools.get(s["spool_id"], {}).get("filament_id", "")) for s in slots]
    rows = []
    for f in need:
        same_id = [s for s in loaded if f["id"] and s["id"] == f["id"]]
        same_type = [s for s in loaded if s["type"].upper() == f["type"].upper()]
        fits = []
        for pool in (same_id, same_type):  # exact color first, then a close shade
            for limit in (0, CLOSE_COLOR):
                fits = fits or [s for s in pool if color_gap(s["color"], f["color"]) <= limit]
        known = [s for s in fits if s["net"] is not None]
        enough = [s for s in known if s["net"] >= f["grams"]]
        if not fits:
            status = "missing"
        elif known and not enough:
            status = "low" if len(known) == len(fits) else "unknown"
        elif not known:
            status = "unknown"
        elif len(enough) < len(fits):
            status = "choose"
        elif min(s["net"] for s in enough) - f["grams"] <= near_g:
            status = "near"
        else:
            status = "ok"
        rows.append(dict(f, status=status, fits=fits, enough=enough))
    return min((r["status"] for r in rows), key=STATUS_ORDER.index) if rows else "ok", rows


def check_message(rows):
    def spot(s):
        return "%s (#%s, %s)" % (s["label"], s["spool_id"], "? g" if s["net"] is None else "%.0f g" % s["net"])

    parts = []
    for r in rows:
        head = "%s needs %.0f g" % (r["name"], r["grams"])
        spots = ", ".join(spot(s) for s in r["fits"])
        if r["status"] == "low":
            parts.append("NOT ENOUGH: %s, loaded: %s" % (head, spots))
        elif r["status"] == "choose":
            parts.append("%s: use %s. Not enough or unknown in %s" % (
                head, " or ".join(spot(s) for s in r["enough"]),
                ", ".join(spot(s) for s in r["fits"] if s not in r["enough"])))
        elif r["status"] == "missing":
            parts.append("%s, but no matching material and color is loaded" % head)
        elif r["status"] == "unknown":
            parts.append("%s, but SpoolEase can't confirm there is enough: %s" % (head, spots))
        elif r["status"] == "near":
            parts.append("%s, which leaves very little: %s" % (head, spots))
    return "; ".join(parts) or "enough filament loaded for this plate"


# ------------------------------------------------------------------------ tab

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark;--bg:var(--orca-bg,Canvas);--fg:var(--orca-fg,CanvasText)}
body{font:13px system-ui,sans-serif;margin:0;padding:20px 24px 0;background:var(--bg);color:var(--fg)}
h1{font-size:18px;margin:0 0 4px}p{margin:0 0 14px;opacity:.75}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #8884}
td.n{text-align:right;white-space:nowrap}td.i{font-family:ui-monospace,monospace;font-size:12px;opacity:.75}
.sw{display:inline-block;width:12px;height:12px;border:1px solid #888;border-radius:3px;margin-right:6px;vertical-align:-2px}
#bar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:8px;align-items:center}
button{padding:6px 14px}select{max-width:260px}#txt{flex:1}#msg{white-space:pre-wrap}#st{opacity:.75}#st.bad{color:#c62828;opacity:1}
</style></head><body><h1>SpoolEase</h1>
<p>Linked spools keep their weight in step with SpoolEase. Tick others to add or link them in your Bambu cloud library. Sealed stock is left out. Nothing is ever deleted.</p>
<table><thead><tr><th></th><th>#</th><th>Spool</th><th>Filament ID</th><th>Slot</th><th>Left</th><th>Linked</th><th>Action</th><th>Why</th></tr></thead><tbody id="b"></tbody></table>
<div id="bar"><div id="txt"><div id="st"></div><div id="msg">Loading...</div></div><button id="r">Sync now</button><button id="a" disabled>Apply ticked</button></div>
<script>
const $=i=>document.getElementById(i),A={create:"Add",link:"Link and set weight",update:"Update weight",none:""};
let picks={},sels={},have=false;
function busy(t){$("msg").textContent=t;$("a").disabled=$("r").disabled=true}
orca.onMessage(d=>{
  if(!d)return;
  if(d.status!==undefined){$("st").textContent=d.status;$("st").className=d.bad?"bad":""}
  if(d.rows){have=true;if(d.reset){picks={};sels={}}const b=$("b");b.textContent="";d.rows.forEach(r=>{
    const tr=document.createElement("tr"),c=()=>tr.appendChild(document.createElement("td"));
    let t=c(),box=null;if(r.action!=="none"){const i=document.createElement("input"),k=r.spool+r.action;i.type="checkbox";i.checked=k in picks?picks[k]:r.tick;i.dataset.s=r.spool;
      i.dataset.v=r.action+"|"+r.cloud;box=i;i.onchange=()=>{picks[k]=i.checked};t.append(i)}
    c().textContent=r.spool;t=c();const s=document.createElement("span");s.className="sw";s.style.background=r.color||"transparent";t.append(s,r.name);
    t=c();t.className="i";t.textContent=r.fid;c().textContent=r.slot;t=c();t.className="n";t.textContent=r.net==null?"?":r.net+" g";
    c().textContent=r.linked?"Yes":"";t=c();
    if(r.options){const o=document.createElement("select");r.options.forEach(x=>o.add(new Option(x[2],x[0]+"|"+x[1])));
      if(r.options.some(x=>x[0]+"|"+x[1]===sels[r.spool]))box.dataset.v=sels[r.spool];o.value=box.dataset.v;
      o.onchange=()=>{sels[r.spool]=box.dataset.v=o.value;box.checked=true;box.onchange()};t.append(o)}
    else t.textContent=A[r.action];c().textContent=r.why;b.append(tr)});}
  if(d.msg!==undefined){$("msg").textContent=d.msg;$("r").disabled=false;$("a").disabled=!have}
});
$("r").onclick=()=>{busy("Syncing...");orca.postMessage({do:"sync"})};
$("a").onclick=()=>{const p=[...document.querySelectorAll("input:checked")].map(i=>[i.dataset.s,...i.dataset.v.split("|")]);
  if(!p.length){$("msg").textContent="Nothing is ticked.";return}busy("Updating the library...");orca.postMessage({do:"apply",picks:p})};
orca.postMessage({do:"show"});
</script></body></html>"""

SETTINGS_PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark}body{font:13px system-ui,sans-serif;margin:16px;background:Canvas;color:CanvasText}
label{display:block;margin:0 0 12px}input[type=text],input[type=password]{display:block;width:100%;box-sizing:border-box;margin-top:4px;padding:6px}
small{display:block;opacity:.75;margin:-6px 0 12px}</style></head><body>
<label>SpoolEase API address (https://...)<input type="text" id="console_url"></label>
<label>SpoolEase API token<input type="password" id="api_token" autocomplete="off"></label>
<small>Create one in SpoolEase: gear icon, API tab. OrcaSlicer stores it unencrypted.</small>
<label><input type="checkbox" id="skip_cert_check"> Accept any certificate from SpoolEase, such as a self-signed one</label>
<small>Less safe: another device on your network could pose as the console and read your API token. Only use this on a network you trust. Bambu's certificate is always checked.</small>
<label><input type="checkbox" id="auto_update_weights"> Keep linked spools' weights up to date in the background</label>
<label><input type="checkbox" id="notify_when_ok"> Also notify when there is enough filament</label>
<button id="s">Save</button> <span id="m"></span>
<script>
const D=__DEFAULTS__,T=["console_url","api_token"],C=["skip_cert_check","auto_update_weights","notify_when_ok"],$=i=>document.getElementById(i);let cur={};
function show(c){cur=Object.assign({},D,c||{});T.forEach(k=>$(k).value=cur[k]);C.forEach(k=>$(k).checked=!!cur[k])}
show(orca.getConfig());if(orca.onConfig)orca.onConfig(show);
$("s").onclick=()=>{T.forEach(k=>cur[k]=$(k).value.trim());C.forEach(k=>cur[k]=$(k).checked);orca.saveConfig(cur);$("m").textContent="Saved"};
</script></body></html>"""


class SyncSession:
    """One comparison of the console with the library; knows nothing about OrcaSlicer."""

    def __init__(self, cfg, console=None, cloud=None, load=load_links, save=save_links):
        self.console, self.cloud_api = console or Console(cfg), cloud or Cloud()
        self.load, self.save = load, save

    def refresh(self):
        self.slots = self.console.slots()
        self.spools = use_live_weights(self.console.spools(), self.slots)
        self.cloud = self.cloud_api.list()
        self.links = resolve_links(self.spools, self.cloud, self.load())
        return self.plan()

    def plan(self):
        self.rows = make_plan(self.spools, self.cloud, self.links, self.slots)
        return self.rows

    def apply(self, picks):
        """picks: (spool id, action, library id) with the last one optional.
        A pick the current rows no longer offer is skipped."""
        by_spool, chosen = {r["spool"]: r for r in self.rows}, []
        for spool, action, *cloud in picks:
            r = by_spool.get(spool)
            if not r or action == "none":
                continue
            cloud = cloud[0] if cloud else (r["cloud"] if action == r["action"] else "")
            if (action, cloud) in [(r["action"], r["cloud"])] + [(a, c) for a, c, _ in r.get("options", [])]:
                chosen.append(dict(r, action=action, cloud=cloud))
        return apply_rows(chosen, self.spools, self.cloud_api, self.cloud, self.links, self.save)

    def update_weights(self):
        """Weight only, and only spools already linked."""
        n = self.apply([(r["spool"], "update") for r in self.rows if r["action"] == "update"])["update"]
        self.plan()
        return n


# ------------------------------------------------------------ OrcaSlicer glue

_settings_owner = None
_page = None
_jobs = queue.Queue()


def settings():
    stored = {}
    if _settings_owner is not None:
        try:
            stored = json.loads(_settings_owner.get_config() or "{}")
        except (TypeError, ValueError):
            pass
    return {**DEFAULTS, **(stored if isinstance(stored, dict) else {})}


def notify(text, important):
    level = orca.host.ui.NotificationLevel
    orca.host.ui.push_notification(
        level.ImportantNotificationLevel if important else level.RegularNotificationLevel, "SpoolEase: " + text)


def post(data):
    if _page is not None:
        _page.post_message(data)


class Worker(threading.Thread):
    """Does everything that talks to the console or the cloud, one job at a time,
    so two syncs can never add the same spool twice."""

    def __init__(self):
        super().__init__(name="spoolease-sync", daemon=True)
        self.stopping = False
        self.spools = {}      # for the slice check: color and filament id
        self.session = None
        self.sent = {}        # loaded, linked spools: weight at the last sync
        self.seen = {}        # and at the last quick look
        self.failures = 0
        self.last_need = None
        self.status = {"status": "Not synced yet.", "bad": False}
        self.next_poll = self.next_sync = time.monotonic() + 15

    def stop(self):
        self.stopping = True
        _jobs.put(None)

    def run(self):
        while not self.stopping:
            try:
                job = _jobs.get(timeout=max(0.1, min(self.next_poll, self.next_sync) - time.monotonic()))
            except queue.Empty:
                job = ("tick", None)
            if job is None or self.stopping:
                return
            try:
                getattr(self, "do_" + job[0])(job[1])
            except Exception as e:  # noqa: BLE001 - the thread has to survive anything
                log("%s: %r" % (job[0], e))

    # jobs

    def do_check(self, need):
        # The step can run more than once for one slice.
        now = time.monotonic()
        if self.last_need and self.last_need[0] == need and now - self.last_need[1] < 20:
            return
        self.last_need = (need, now)
        try:
            cfg = settings()
            console = Console(cfg)
            slots = console.slots()
            if any(s["spool_id"] not in self.spools for s in slots):
                self.spools = console.spools()
            status, rows = check(need, slots, self.spools, cfg["near_limit_g"])
            if status != "ok" or cfg["notify_when_ok"]:
                notify(check_message(rows), status != "ok")
        except SyncError as e:
            notify("Could not check the filament: %s" % e, True)

    def do_show(self, _):
        """The tab was opened."""
        if self.session:
            post({**self.status, "rows": self.session.rows, "msg": ""})
        self.sync(asked=True)

    def do_sync(self, _):
        self.sync(asked=True, write=True)

    def do_apply(self, picks):
        if not self.session:
            return self.sync(asked=True)
        try:
            done = self.session.apply(picks)
            msg = "Added %(create)d, linked %(link)d, updated %(update)d. Refresh Filament Manager to see it." % done
        except SyncError as e:
            log("apply: %s" % e)
            msg = "Stopped: %s" % e
        self.sync(asked=True, msg=msg, reset=True)

    def do_tick(self, _):
        now = time.monotonic()
        cfg = settings()
        ready = cfg["console_url"] and cfg["api_token"]
        if now >= self.next_sync:
            if ready:
                return self.sync()
            self.next_sync = now + POLL_INTERVAL_S
        if now >= self.next_poll:
            self.next_poll = now + POLL_INTERVAL_S
            if ready and self.session:
                try:
                    slots = Console(cfg).slots()
                    save_slot_map(slots, self.session.links, self.session.spools)
                    if cfg["auto_update_weights"] and self.weights_moved(slots):
                        self.sync()
                except SyncError as e:
                    log("poll: %s" % e)  # the full sync reports lasting trouble

    # work

    def weights_moved(self, slots):
        """Whether a loaded spool changed enough, or changed a little and then settled."""
        moved, seen = False, {}
        for s in slots:
            net, sent = to_int(s["net"]), self.sent.get(s["spool_id"])
            if net is None or sent is None:
                continue
            seen[s["spool_id"]] = net = max(0, net)
            moved |= abs(net - sent) >= MIN_CHANGE_G or (net != sent and self.seen.get(s["spool_id"]) == net)
        self.seen = seen
        return moved

    def sync(self, asked=False, write=False, msg="", reset=False):
        now = time.monotonic()
        self.next_poll = now + POLL_INTERVAL_S
        try:
            cfg = settings()
            session = SyncSession(cfg)
            session.refresh()
            self.session, self.spools = session, session.spools
            if write or cfg["auto_update_weights"]:
                session.update_weights()
            save_slot_map(session.slots, session.links, session.spools)
            nets = {s["spool_id"]: session.spools[s["spool_id"]]["net"] for s in session.slots
                    if s["spool_id"] in session.links and s["spool_id"] in session.spools}
            # Capped at the spool's full weight, like what was sent, or a spool
            # heavier than its label would look changed on every quick look.
            self.sent = {k: v for k, v in nets.items() if v is not None and v < session.spools[k]["total"]}
            self.failures, self.next_sync = 0, now + UPDATE_INTERVAL_S
            linked = sum(r["linked"] for r in session.rows)
            self.status = {"bad": False, "status": "Last synced %s. %d of %d opened spools linked.%s" % (
                time.strftime("%H:%M"), linked, len(session.rows),
                "" if cfg["auto_update_weights"] else " Background updates are off.")}
            post({**self.status, "rows": session.rows, "reset": reset, **({"msg": msg} if asked else {})})
        except Exception as e:  # noqa: BLE001 - shown in the tab instead
            log("sync: %r" % e)
            self.failures, self.next_sync = self.failures + 1, now + RETRY_INTERVAL_S
            self.status = {"bad": True, "status": "Sync failed at %s: %s" % (time.strftime("%H:%M"), e)}
            post({**self.status, **({"msg": msg} if asked else {})})
            if self.failures == 3 and not asked:
                notify("Weights are not syncing. %s" % e, True)


if orca is not None:

    class SpoolEaseSync(orca.script.ScriptPluginCapabilityBase):
        """Keeps this name and type because OrcaSlicer files the settings under them."""

        worker = None

        def get_name(self):
            return "SpoolEase sync"

        def get_default_config(self):
            return dict(DEFAULTS)

        def has_config_ui(self):
            return True

        def get_config_ui(self):
            return SETTINGS_PAGE.replace("__DEFAULTS__", json.dumps(DEFAULTS))

        def on_load(self):
            global _settings_owner, _storage
            _settings_owner = self
            _storage = str(orca.host.plugin.storage())
            self.worker = Worker()
            self.worker.start()

        def on_unload(self):
            if self.worker:
                self.worker.stop()

        def execute(self):
            _jobs.put(("sync", None))
            return orca.ExecutionResult.success("Syncing weights. See the SpoolEase tab.")

    class SpoolEasePage(orca.pages.PagesPluginCapabilityBase):
        def get_name(self):
            return "SpoolEase"

        def on_load(self):
            global _page
            _page = self

        def on_unload(self):
            global _page
            _page = None

        def get_ui(self):
            return PAGE

        def on_message(self, message):  # on the UI thread, so only pass it on
            if isinstance(message, dict) and message.get("do") in ("show", "sync", "apply"):
                _jobs.put((message["do"], message.get("picks") or []))

    class SpoolEaseCheck(orca.slicing.SlicingPipelineCapabilityBase):
        def get_name(self):
            return "SpoolEase check"

        def execute(self, ctx):
            path = getattr(ctx, "gcode_path", "") or ""
            if path:
                try:
                    need = parse_gcode(path)
                    if need:
                        _jobs.put(("check", need))
                except Exception as e:  # noqa: BLE001 - a check must never fail a slice
                    log("slice: %r" % e)
            return orca.ExecutionResult.success()

    @orca.plugin
    class SpoolEasePlugin(orca.base):
        def register_capabilities(self):
            orca.request_permissions(network=["https://api.bambulab.com"], threading=True)
            orca.register_capability(SpoolEasePage)
            orca.register_capability(SpoolEaseSync)
            orca.register_capability(SpoolEaseCheck)

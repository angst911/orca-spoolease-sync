# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "SpoolEase Sync"
# description = "Copies opened spools and their remaining weight from a SpoolEase console into the Bambu cloud library shown by Bambu Filament Manager, and checks after slicing that the loaded spools hold enough filament."
# author = "Local"
# version = "0.7.3"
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
The printer is only contacted when "Set K on printer" is pressed. It
is asked for its state and K profiles, and told which K profile a slot uses.
The Bambu login is the one Open Bambu Networking keeps in obn.auth.json, the
same source Bambu Filament Manager uses. It is only sent to Bambu's API host.
"""

import csv
import glob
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

VERSION = "0.7.3"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {
    "console_url": "",
    "api_token": "",
    "skip_cert_check": False,
    "auto_update_weights": True,
    "notify_when_ok": True,
    "near_limit_g": 20,
    "k_preview": False,
    "k_popup": True,
    "printer_ip": "",
    "printer_code": "",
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
            "count": to_int(row[23]) or 1, "k": spool_k(files, row[0]),
        }
    return spools


def spool_k(files, spool_id):
    """K profiles saved on a spool: {(printer, nozzle number, nozzle id): {"name", "k"}}."""
    out = {}
    for path, raw in files.items():
        if not re.fullmatch(r"/store/SPOOLS\.EXT/\d+/%s\.JSN" % spool_id, path):
            continue
        try:
            for dev, p in json.loads(raw)["k_info"]["printers"].items():
                for ext, e in p["extruders"].items():
                    for dia, d in e["diameters"].items():
                        for nozzle, k in d["nozzles"].items():
                            out[dev, int(ext), nozzle or "HS00-" + dia] = {
                                "name": str(k.get("name") or ""), "k": to_float(k.get("k_value"))}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # most spools have none
    return out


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


def console_host(cfg):
    try:
        return urllib.parse.urlsplit(str(cfg["console_url"]).strip()).hostname or ""
    except ValueError:
        return ""


def hosts_in_use(cfg):
    hosts = [console_host(cfg)] if cfg["api_token"] else []
    if cfg["k_preview"] and cfg["printer_code"]:
        hosts.append(cfg["printer_ip"].strip())
    return [h for h in hosts if h]


def hosts_at_load():
    """The addresses saved by an earlier run, as URLs. OrcaSlicer forgets permissions at every
    install, and the settings cannot be read yet when it asks for them again."""
    key = os.path.splitext(os.path.basename(HERE))[0]
    try:
        with open(os.path.join(data_dir(), "orca_plugins", "plugin_data", key, "hosts.json"), encoding="utf-8") as fh:
            return ["https://%s" % ("[%s]" % h if ":" in h else h) for h in json.load(fh) if isinstance(h, str) and h]
    except (OSError, ValueError, TypeError):
        return []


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

    def numbers(k):
        return [x.strip().strip('"') for x in vals.get(k, "").split(",")]

    sides, physical = numbers("filament_map"), numbers("physical_extruder_map")
    sizes, flows = numbers("nozzle_diameter"), numbers("nozzle_volume_type")

    def nozzle(i):
        """(printer's nozzle number, nozzle id) this filament was sliced for, or None."""
        side = to_int(at(sides, i))
        if len(sizes) == 1:
            side = 1
        if not side or not 1 <= side <= len(sizes):
            return None
        number = to_int(at(physical, side - 1))
        if number is None and len(sizes) > 1:
            return None
        return [number or 0, "H%s00-%s" % ("H" if "high" in at(flows, side - 1).lower() else "S", sizes[side - 1])]

    need = {}
    for i, g in enumerate(vals.get("filament used [g]", "").split(",")):
        try:
            grams = float(g)
        except ValueError:
            continue
        if grams <= 0:
            continue
        f = {"id": canon_id(at(ids, i)), "color": norm_hex(at(colors, i)), "type": at(types, i),
             "name": at(names, i).split(" @")[0] or at(types, i) or "Filament %d" % (i + 1), "grams": 0.0,
             "nozzles": []}
        f = need.setdefault((f["id"], f["color"], f["type"]), f)
        f["grams"] += grams
        if nozzle(i) not in f["nozzles"]:
            f["nozzles"].append(nozzle(i))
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


# ------------------------------------------------------------------- K preview
#
# With a filament track switch a slot can feed either nozzle, and it holds one K
# profile at a time. Which nozzle it feeds is only decided by the slice, so the
# profile is worked out from there. This only reports; set_k() below sends it.

LOG_LINE_RE = re.compile(rb"dev_id=([0-9A-Za-z_\-]+), .*?playload=(\{.*\})\s*$")
LOG_CHUNK = 4 * 1024 * 1024
LOG_LIMIT = 400 * 1024 * 1024
STEP_HINT = ("The process preset you slice with needs SpoolEase check selected, under Others > Slicing Pipeline Plugin. "
             "Save the preset to keep it.")
BUSY_STATES = ("PREPARE", "RUNNING", "PAUSE", "SLICING")


def lines_back(paths, needles, limit=LOG_LIMIT):
    """Log lines holding one of the needles, newest first."""
    for path in paths:
        try:
            with open(path, "rb") as fh:
                pos, rest = fh.seek(0, os.SEEK_END), b""
                while pos > 0 and limit > 0:
                    size = min(LOG_CHUNK, pos)
                    pos, limit = pos - size, limit - size
                    fh.seek(pos)
                    lines = (fh.read(size) + rest).split(b"\n")
                    rest = lines.pop(0) if pos else b""
                    for line in reversed(lines):
                        if any(n in line for n in needles):
                            yield line
        except OSError:
            continue


def read_printer(log_dir, dev, wanted):
    """The K profiles of a printer, the one each wanted (unit, slot) holds, and
    whether it is printing, from the status messages OrcaSlicer logs."""
    paths = sorted(glob.glob(os.path.join(log_dir, "debug_*.log*")), key=os.path.getmtime, reverse=True)
    if not paths or time.time() - os.path.getmtime(paths[0]) > 600:
        raise SyncError("OrcaSlicer is not logging printer messages. Set Preferences > Log Level to debug and connect the printer.")

    def messages(*needles):
        for line in lines_back(paths, needles):
            m = LOG_LINE_RE.search(line)
            if m and m.group(1).decode() == dev:
                try:
                    msg = json.loads(m.group(2)).get("print")
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    yield msg

    held, wanted = {}, set(wanted)
    for msg in messages(b'"cali_idx"'):
        for unit in (msg.get("ams") or {}).get("ams") or []:
            for tray in unit.get("tray") or []:
                key = str(unit.get("id")), str(tray.get("id"))
                if key in wanted and "cali_idx" in tray:
                    held.setdefault(key, to_int(tray["cali_idx"]))
        if wanted <= set(held):
            break
    state = next((m["gcode_state"] for m in messages(b'"gcode_state"') if m.get("gcode_state")), "")

    # A reply covers one nozzle size, or all of them when it names none.
    profiles, sizes = {}, set()
    for msg in messages(b'"extrusion_cali_get"'):
        size = str(msg.get("nozzle_diameter") or "")
        if msg.get("command") != "extrusion_cali_get" or size in sizes or not isinstance(msg.get("filaments"), list):
            continue
        for p in read_profiles(msg):
            if p["nozzle"][1].rpartition("-")[2] not in sizes:
                profiles.setdefault(p["index"], p)
        sizes.add(size)
        if not size:
            break
    if not sizes:
        raise SyncError("The printer's K profiles are not in OrcaSlicer's log yet. Open an AMS slot's settings once, then slice again.")
    return {"held": held, "profiles": list(profiles.values()), "busy": state in BUSY_STATES}


def read_profiles(msg):
    return [{"index": to_int(x.get("cali_idx")), "filament_id": canon_id(x.get("filament_id")),
             "nozzle": [to_int(x.get("extruder_id")) or 0, str(x.get("nozzle_id") or "")],
             "name": str(x.get("name") or ""), "k": to_float(x.get("k_value"))} for x in msg["filaments"]]


def find_profile(saved, choices):
    """The printer's profile for a K saved on a spool. Not by its number: the
    printer gives the number of a deleted profile to the next new one."""
    def plain(name):
        return re.sub(r"[\W_]+", "", name).lower()

    for same in (lambda p: p["name"] == saved["name"], lambda p: plain(p["name"]) == plain(saved["name"]),
                 lambda p: abs(p["k"] - saved["k"]) < 0.0005):
        found = [p for p in choices if same(p)]
        if found:
            return found[0] if len(found) == 1 else None
    return None


def plan_k(rows, spools, dev, printer):
    """What each slot that fits the sliced filaments holds now and should hold."""
    by_index = {p["index"]: p for p in printer["profiles"]}
    uses = {}
    for r in rows:
        for s in r["fits"]:
            if s.get("printer") == dev:
                use = uses.setdefault((s["unit"], s["slot"]), (s, []))[1]
                use += [n for n in r["nozzles"] if n not in use]
    out = []
    for key, (s, nozzles) in sorted(uses.items(), key=lambda x: x[1][0]["label"]):
        spool, now = spools.get(s["spool_id"], {}), printer["held"].get(key)
        row = {"slot": s["label"], "spool": s["spool_id"], "name": spool_name(spool) if spool else "", "now": now,
               "now_text": describe_k(by_index.get(now), now), "nozzle": "", "want": None, "want_text": "", "change": False,
               "dev": dev, "unit": s["unit"], "tray": s["slot"], "filament_id": spool.get("filament_id")}
        out.append(row)
        if None in nozzles or not nozzles:
            row["why"] = "The slice does not say which nozzle it uses"
            continue
        row["nozzle"] = ", ".join("%d (%s)" % tuple(n) for n in nozzles)
        if len(nozzles) > 1:
            row["why"] = "Used by both nozzles, but a slot holds only one K"
            continue
        if now is None:
            row["why"] = "The printer has not reported this slot's K"
            continue
        nozzle = nozzles[0]
        fits = [p for p in printer["profiles"] if p["nozzle"] == nozzle and p["filament_id"] == spool.get("filament_id")]
        saved = spool.get("k", {}).get((dev, *nozzle))
        match = find_profile(saved, fits) if saved else None
        if match:
            want, row["why"] = match["index"], "Saved in SpoolEase"
        else:
            row["why"] = "SpoolEase's K profile is not on the printer" if saved else "No K saved in SpoolEase for this nozzle"
            keep = any(p["index"] == now for p in fits)  # perhaps picked by hand
            want = now if keep else -1
            if now not in (want, -1):
                row["why"] += "; the slot holds another filament's or nozzle's K"
        row.update(want=want, want_text=describe_k(by_index.get(want), want), change=want != now, nozzle_key=nozzle,
                   size=nozzle[1].rpartition("-")[2], want_name=by_index[want]["name"] if want in by_index else "")
        if row["change"] and to_int(s["unit"]) in (254, 255):
            row.update(change=False, why=row["why"] + "; set the external spool by hand")
    return out


def describe_k(profile, index):
    if profile:
        return "%.3f %s" % (profile["k"], profile["name"])
    return "?" if index is None else "Printer default" if index < 0 else "Unknown profile %d" % index


# -------------------------------------------------------------------- printer
#
# Bambu printers speak MQTT over TLS on the local network. Only the few packet
# types needed here are implemented.

# Bambu's public certificate authorities, as shipped with OrcaSlicer. A printer's
# certificate is signed by one of them and names its serial number.
BAMBU_CA = """\
-----BEGIN CERTIFICATE-----
MIIFfzCCA2egAwIBAgIUXtzR6tRiL/RHBRXOoyFU0+XrliowDQYJKoZIhvcNAQEL
BQAwRjELMAkGA1UEBhMCQ04xITAfBgNVBAoMGEJCTCBUZWNobm9sb2dpZXMgQ28u
IEx0ZDEUMBIGA1UEAwwLQkJMIENBMiBSU0EwIBcNMjUwNjE3MDEzODA4WhgPMjA1
MDA2MTcwMTM4MDhaMEYxCzAJBgNVBAYTAkNOMSEwHwYDVQQKDBhCQkwgVGVjaG5v
bG9naWVzIENvLiBMdGQxFDASBgNVBAMMC0JCTCBDQTIgUlNBMIICIjANBgkqhkiG
9w0BAQEFAAOCAg8AMIICCgKCAgEAo4550G4c42gTKzQqixwKT089RizIdZpyOcGA
679rPaOdWsMqVwnYPP2FpMqXKkjFbedE+SpGloi2NKCuiPNVRbq9PHOOZwTs7YLo
bOwf53FJuO6vRFpzFfX1tlc9zlFqJvZnYO9NgHpMysidocWcgrDN/SIDywgPB5CV
bYg3Vvzua9fwZx9e5KT9xd5IpTqdTrWS47jQOVKLhdQCbJFIlMrblOwLBAx+fHok
wqh6tkI6Ktuyyjw8Dysebi1ndWjKtZ2mW47r8xZ/J+z3EZqcyJMY6MRtx/zb1jBF
uHtkjrb5Kv1DMzSKlkaNJIbvC+Mk+hI97W+SjLSRuIdC7+oJUzWaSzgu9cjXCVfm
q8t4IL/35hP69PK95LgLectIrP96CYAT/aVMG19FrFW0QWEyfT+kzG4jkumfPbHq
Y2nNkEN0+tjj3h4WdzrWgQEojK/lhfcRFVkts74+aZoMpQP+vmL17CKmSzXk5o/e
K21xgxJdzMbdztfTpibiXk0abfOpN+1VR+3NYa+bROAKNyGaReEGsyW2bjcjNx51
5Vqzj3SVxhMSp5vfF9E4A1jE99M/l9jQDM6RzkT0lMccGAd5tUSdNvDlrqtQaQiK
v/ZsXPgXLTWfOpvaLNEgwdMgZMuhjpkwvAZyoYfeF9kyydjDh7bvrX//cz/VopAU
lxUtQtMCAwEAAaNjMGEwHQYDVR0OBBYEFNVJgQad1sNTN0jxVkwbJ/XM1an1MB8G
A1UdIwQYMBaAFNVJgQad1sNTN0jxVkwbJ/XM1an1MA8GA1UdEwEB/wQFMAMBAf8w
DgYDVR0PAQH/BAQDAgEGMA0GCSqGSIb3DQEBCwUAA4ICAQBFZDKMJfp/N4gBeFHh
MiFehaUyMS6e9mzrTfMLJLJoj6Jopa9V9jIfcCEBGZuRThqFcATV+UdFHSINpUcH
upcCYnazTRC4dn1hnxnQ1ojQcHxdGp9xGw/YclAKD97d8bPShfBMT1to9zbMK7T5
L8zgqg01YIOKjQk0Hcd0+0iUr6m8zQ5P8Rl3QXqAyeWgqmYQrrjTWwPsgdfHNXKX
vDrx7/cqry5lKU802hUplKMBxelv4W8407Ytj1lfJOwvxqxxsFU5jSwcUG3zo2vk
QtjRs8m5BKup5K1OPYkkPu7Ld89X0XpU073/dNDG11uxb1eDKrtNP6vZuZjNE2Pq
8HCoI1EtP+ItyqtUMvHi6Z2zsmlA25broVioeUKxjlIecpQ9JR/FhDu9CWNF/nDW
LSORNaMMzgsMSzI+HCiUhqN+qMIvVP6rzGTJzwqz/lc5Lf+ZPCnGA9WJTT4uPIhf
ufbZmnUJ35WuWKHxovDsqBh88zQ9sZ+ei4Hi4vVzOhUgfG3aLoSQEYqRoqaboANh
wCwzyuW2Rv54u5QSBbd6Gx1OpvsWmLPWd2/iL2kISl5wfmLGVydvSJa+rbOfuAy7
ycVQacVDQCAnbhoVrQy7+454QsKSW3ZV6BcyRrorewCyCYgd7nyxflxHZTBEykXX
haGNe/KFNvJBMOIuIUzknRRmiQ==
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIB8zCCAZmgAwIBAgIUe61jGQ4RzIC8k+sNuqbI/CaNqPIwCgYIKoZIzj0EAwIw
RjELMAkGA1UEBhMCQ04xITAfBgNVBAoMGEJCTCBUZWNobm9sb2dpZXMgQ28uIEx0
ZDEUMBIGA1UEAwwLQkJMIENBMiBFQ0MwIBcNMjUwNjE3MDEzODM1WhgPMjA1MDA2
MTcwMTM4MzVaMEYxCzAJBgNVBAYTAkNOMSEwHwYDVQQKDBhCQkwgVGVjaG5vbG9n
aWVzIENvLiBMdGQxFDASBgNVBAMMC0JCTCBDQTIgRUNDMFkwEwYHKoZIzj0CAQYI
KoZIzj0DAQcDQgAEpKTF7wRSty4DXpGJzgCPwRh8ghLlxUC3qJbyEgLqTvJgbiwY
APPHK7kVbVmerkqhHOT4QeWRlTG3dOQGLA2VpaNjMGEwHQYDVR0OBBYEFKuRpsjY
REOyIKH7HwOE6jhGBd6NMB8GA1UdIwQYMBaAFKuRpsjYREOyIKH7HwOE6jhGBd6N
MA8GA1UdEwEB/wQFMAMBAf8wDgYDVR0PAQH/BAQDAgEGMAoGCCqGSM49BAMCA0gA
MEUCIErBiUm3VdtP3rz4kb8aLpI5p+BzL7M9vElBGWWJxpHMAiEA3r5tJWVGwuxi
YCrB1c40KYFRFyahGrhOJZAj/YhRdnU=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIEeTCCA2GgAwIBAgIUOq+lNIaC2xsswkFqj5JPyVBl45cwDQYJKoZIhvcNAQEL
BQAwQjELMAkGA1UEBhMCQ04xIjAgBgNVBAoMGUJCTCBUZWNobm9sb2dpZXMgQ28u
LCBMdGQxDzANBgNVBAMMBkJCTCBDQTAeFw0yNTA2MTcwMjAxMjdaFw0zNTA2MTUw
MjAxMjdaMEYxCzAJBgNVBAYTAkNOMSEwHwYDVQQKDBhCQkwgVGVjaG5vbG9naWVz
IENvLiBMdGQxFDASBgNVBAMMC0JCTCBDQTIgUlNBMIICIjANBgkqhkiG9w0BAQEF
AAOCAg8AMIICCgKCAgEAo4550G4c42gTKzQqixwKT089RizIdZpyOcGA679rPaOd
WsMqVwnYPP2FpMqXKkjFbedE+SpGloi2NKCuiPNVRbq9PHOOZwTs7YLobOwf53FJ
uO6vRFpzFfX1tlc9zlFqJvZnYO9NgHpMysidocWcgrDN/SIDywgPB5CVbYg3Vvzu
a9fwZx9e5KT9xd5IpTqdTrWS47jQOVKLhdQCbJFIlMrblOwLBAx+fHokwqh6tkI6
Ktuyyjw8Dysebi1ndWjKtZ2mW47r8xZ/J+z3EZqcyJMY6MRtx/zb1jBFuHtkjrb5
Kv1DMzSKlkaNJIbvC+Mk+hI97W+SjLSRuIdC7+oJUzWaSzgu9cjXCVfmq8t4IL/3
5hP69PK95LgLectIrP96CYAT/aVMG19FrFW0QWEyfT+kzG4jkumfPbHqY2nNkEN0
+tjj3h4WdzrWgQEojK/lhfcRFVkts74+aZoMpQP+vmL17CKmSzXk5o/eK21xgxJd
zMbdztfTpibiXk0abfOpN+1VR+3NYa+bROAKNyGaReEGsyW2bjcjNx515Vqzj3SV
xhMSp5vfF9E4A1jE99M/l9jQDM6RzkT0lMccGAd5tUSdNvDlrqtQaQiKv/ZsXPgX
LTWfOpvaLNEgwdMgZMuhjpkwvAZyoYfeF9kyydjDh7bvrX//cz/VopAUlxUtQtMC
AwEAAaNjMGEwDwYDVR0TAQH/BAUwAwEB/zAOBgNVHQ8BAf8EBAMCAQYwHQYDVR0O
BBYEFNVJgQad1sNTN0jxVkwbJ/XM1an1MB8GA1UdIwQYMBaAFI80QmjcZ06PxCKe
xXxJ5avdRL4eMA0GCSqGSIb3DQEBCwUAA4IBAQAvS8tyfagaGsFf9YncA2ko/Na5
9BVF+8TlUo+32oznwIVpS1AhSgLP6rNVekXNFKbuP5htudLQ17ZRBJI/UMVyYEDq
IN7xv7Zj+zJwF6W6haYrjb2Vk8igw1XvNULZfvVNNKIkvJUiVqEslWrC+k74crk/
Wv8ChVf+zqvfIN6LV3esaGRL02J3AprQGb7DDhR1EefQMScDkNpGJMUmvCmfknrl
iK8qgvQN1SWO7JRf6fNKHsN1ZQvyP0pgLWxpT3V0/0/WttqX3cMGuJF+jVUzm/Nh
xYhFewG8vc3KzTjnwQApMA6CW554FOJWFyOD2jn5yJLT3Vue+aYDQRp4bKMx
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICrjCCAZagAwIBAgIUOq+lNIaC2xsswkFqj5JPyVBl45gwDQYJKoZIhvcNAQEL
BQAwQjELMAkGA1UEBhMCQ04xIjAgBgNVBAoMGUJCTCBUZWNobm9sb2dpZXMgQ28u
LCBMdGQxDzANBgNVBAMMBkJCTCBDQTAeFw0yNTA2MTcwMjAxNDdaFw0zNTA2MTUw
MjAxNDdaMEYxCzAJBgNVBAYTAkNOMSEwHwYDVQQKDBhCQkwgVGVjaG5vbG9naWVz
IENvLiBMdGQxFDASBgNVBAMMC0JCTCBDQTIgRUNDMFkwEwYHKoZIzj0CAQYIKoZI
zj0DAQcDQgAEpKTF7wRSty4DXpGJzgCPwRh8ghLlxUC3qJbyEgLqTvJgbiwYAPPH
K7kVbVmerkqhHOT4QeWRlTG3dOQGLA2VpaNjMGEwDwYDVR0TAQH/BAUwAwEB/zAO
BgNVHQ8BAf8EBAMCAQYwHQYDVR0OBBYEFKuRpsjYREOyIKH7HwOE6jhGBd6NMB8G
A1UdIwQYMBaAFI80QmjcZ06PxCKexXxJ5avdRL4eMA0GCSqGSIb3DQEBCwUAA4IB
AQCg6PjUSSZV+4bvejcVMvgXmKzfD95osWn0ctnoMBxPDa+m+Gg+BcLT2IlFAe3E
KYMvu4T295WQc92rjKYqW6cirFppng9uEFW2mZLimxaSmutsTftE3sbMVMJ/SLYN
PV7TFv6mcBSIFWXwmBOIpbh4BUcVfONTvdSfIqfyAVxsq4xzc2nc6hPBpAm21Ayj
ToC1ev/TbDJ8VllFZiEVmWWlIP3aNzAm8S2mOpxPB2WnanaZHSrvXLFhstyzwrjD
yO1/isOZ7wtr7rcuTJdEvvvCimOZlkfRhaDoTew9tQ0E2FVpzzSinw02qmQ1xIE9
5/H5ZzJSPkpeAHWEPnKkxg0v
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIDZTCCAk2gAwIBAgIUV1FckwXElyek1onFnQ9kL7Bk4N8wDQYJKoZIhvcNAQEL
BQAwQjELMAkGA1UEBhMCQ04xIjAgBgNVBAoMGUJCTCBUZWNobm9sb2dpZXMgQ28u
LCBMdGQxDzANBgNVBAMMBkJCTCBDQTAeFw0yMjA0MDQwMzQyMTFaFw0zMjA0MDEw
MzQyMTFaMEIxCzAJBgNVBAYTAkNOMSIwIAYDVQQKDBlCQkwgVGVjaG5vbG9naWVz
IENvLiwgTHRkMQ8wDQYDVQQDDAZCQkwgQ0EwggEiMA0GCSqGSIb3DQEBAQUAA4IB
DwAwggEKAoIBAQDL3pnDdxGOk5Z6vugiT4dpM0ju+3Xatxz09UY7mbj4tkIdby4H
oeEdiYSZjc5LJngJuCHwtEbBJt1BriRdSVrF6M9D2UaBDyamEo0dxwSaVxZiDVWC
eeCPdELpFZdEhSNTaT4O7zgvcnFsfHMa/0vMAkvE7i0qp3mjEzYLfz60axcDoJLk
p7n6xKXI+cJbA4IlToFjpSldPmC+ynOo7YAOsXt7AYKY6Glz0BwUVzSJxU+/+VFy
/QrmYGNwlrQtdREHeRi0SNK32x1+bOndfJP0sojuIrDjKsdCLye5CSZIvqnbowwW
1jRwZgTBR29Zp2nzCoxJYcU9TSQp/4KZuWNVAgMBAAGjUzBRMB0GA1UdDgQWBBSP
NEJo3GdOj8QinsV8SeWr3US+HjAfBgNVHSMEGDAWgBSPNEJo3GdOj8QinsV8SeWr
3US+HjAPBgNVHRMBAf8EBTADAQH/MA0GCSqGSIb3DQEBCwUAA4IBAQABlBIT5ZeG
fgcK1LOh1CN9sTzxMCLbtTPFF1NGGA13mApu6j1h5YELbSKcUqfXzMnVeAb06Htu
3CoCoe+wj7LONTFO++vBm2/if6Jt/DUw1CAEcNyqeh6ES0NX8LJRVSe0qdTxPJuA
BdOoo96iX89rRPoxeed1cpq5hZwbeka3+CJGV76itWp35Up5rmmUqrlyQOr/Wax6
itosIzG0MfhgUzU51A2P/hSnD3NDMXv+wUY/AvqgIL7u7fbDKnku1GzEKIkfH8hm
Rs6d8SCU89xyrwzQ0PR853irHas3WrHVqab3P+qNwR0YirL0Qk7Xt/q3O1griNg2
Blbjg3obpHo9
-----END CERTIFICATE-----
"""


def packet(kind, body):
    n, size = len(body), b""
    while True:
        n, low = divmod(n, 128)
        size += bytes([low | (128 if n else 0)])
        if not n:
            return bytes([kind]) + size + body


def unpack(buf):
    """(type, body, rest) of the first whole packet, or None."""
    size = 0
    for i in range(1, min(5, len(buf))):
        size |= (buf[i] & 127) << 7 * (i - 1)
        if not buf[i] & 128:
            end = i + 1 + size
            return (buf[0], buf[i + 1:end], buf[end:]) if len(buf) >= end else None
    return None


def text(value):
    raw = value.encode("utf-8")
    return len(raw).to_bytes(2, "big") + raw


class Printer:
    """A short conversation with one printer."""

    def __init__(self, host, code, dev, sock=None):
        self.dev, self.buf, self.seq = dev, b"", int(time.time()) % 100000 * 100
        self.sock = sock or self.connect(host)
        try:
            self.sock.settimeout(1)
            self.sock.sendall(packet(0x10, text("MQTT") + b"\x04\xc2" + (60).to_bytes(2, "big") +
                                     text("spoolease-sync-%d" % self.seq) + text("bblp") + text(code)))
            answer = self.receive(0x20, 10)
            if answer is None or len(answer) < 2:
                raise SyncError("The printer did not answer the login.")
            if answer[1]:
                raise SyncError("The printer refused the login. Check the access code in this plugin's settings.")
            self.sock.sendall(packet(0x82, b"\x00\x01" + text("device/%s/report" % dev) + b"\x00"))
            if self.receive(0x90, 10) is None:
                raise SyncError("The printer did not answer.")
        except BaseException:
            self.close()
            raise

    def connect(self, host):
        ctx = ssl.create_default_context(cadata=BAMBU_CA)
        ctx.check_hostname = False  # the certificate names the serial, checked below
        # http.client only opens the connection, so that OrcaSlicer asks for this
        # address the way it does for the others.
        conn = http.client.HTTPSConnection(host, 8883, timeout=10, context=ctx)
        try:
            conn.connect()
        except PermissionError as e:
            raise SyncError("OrcaSlicer has not allowed access to the printer (%s) yet. Allow it, then press the button again." % host) from e
        except ssl.SSLCertVerificationError as e:
            raise SyncError("%s did not identify itself as a Bambu printer: %s" % (host, e.verify_message)) from e
        except OSError as e:
            raise SyncError("Could not reach the printer (%s): %s" % (host, e)) from e
        names = [v for part in conn.sock.getpeercert().get("subject", ()) for k, v in part if k == "commonName"]
        if names != [self.dev]:
            conn.close()
            raise SyncError("The printer at %s is not the one SpoolEase reports. Check the address in this plugin's settings." % host)
        return conn.sock

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def packets(self, seconds):
        """(type, body) as they arrive, until the time is up."""
        end = time.monotonic() + seconds
        while True:
            found = unpack(self.buf)
            if found:
                kind, body, self.buf = found
                yield kind, body
                continue
            if time.monotonic() >= end:
                return
            try:
                data = self.sock.recv(65536)
            except TimeoutError:
                continue
            except OSError as e:
                raise SyncError("Lost the connection to the printer: %s" % e) from e
            if not data:
                raise SyncError("The printer closed the connection.")
            self.buf += data

    def receive(self, kind, seconds):
        return next((body for k, body in self.packets(seconds) if k & 0xF0 == kind & 0xF0), None)

    def ask(self, group, body, wanted, seconds=10):
        """Send a request and return the first "print" message that fits, or None."""
        self.seq += 1
        body = dict(body, sequence_id=str(self.seq))
        self.sock.sendall(packet(0x30, text("device/%s/request" % self.dev) + json.dumps({group: body}).encode("utf-8")))
        for kind, raw in self.packets(seconds):
            if kind & 0xF0 != 0x30:
                continue
            start = 2 + int.from_bytes(raw[:2], "big") + (2 if kind & 6 else 0)
            try:
                msg = json.loads(raw[start:]).get("print")
            except (ValueError, AttributeError):
                continue
            if isinstance(msg, dict) and wanted(msg, body["sequence_id"]):
                return msg
        return None

    def state(self):
        """(whether it is printing, {(unit, slot): tray})"""
        msg = self.ask("pushing", {"command": "pushall", "version": 1, "push_target": 1},
                       lambda m, _: m.get("gcode_state") and (m.get("ams") or {}).get("ams"))
        if not msg:
            raise SyncError("The printer did not report its state.")
        return msg["gcode_state"] in BUSY_STATES, {
            (str(u.get("id")), str(t.get("id"))): t for u in msg["ams"]["ams"] for t in u.get("tray") or []}

    def profiles(self, size):
        msg = self.ask("print", {"command": "extrusion_cali_get", "filament_id": "", "nozzle_diameter": size},
                       lambda m, _: m.get("command") == "extrusion_cali_get" and str(m.get("nozzle_diameter")) == size
                       and isinstance(m.get("filaments"), list))
        if not msg:
            raise SyncError("The printer did not list its K profiles.")
        return read_profiles(msg)

    def select(self, unit, slot, index, filament_id, size):
        """Tell the printer which K profile a slot uses; -1 is its default."""
        msg = self.ask("print", {
            "command": "extrusion_cali_sel", "cali_idx": index, "filament_id": filament_id, "nozzle_diameter": size,
            "ams_id": int(unit), "slot_id": int(slot), "tray_id": int(unit) * 4 + int(slot)},
            lambda m, seq: m.get("command") == "extrusion_cali_sel" and str(m.get("sequence_id")) == seq)
        if not msg:
            raise SyncError("The printer did not confirm the change.")
        if str(msg.get("result")).lower() != "success":
            raise SyncError("The printer refused the change%s" % (": %s" % msg["reason"] if msg.get("reason") else "."))


def set_k(printer, rows, slots):
    """Send the planned K values. Everything is checked against the printer and the
    console as they are now, since the plan may be old. Returns {row number: outcome}."""
    loaded = {(s["printer"], s["unit"], s["slot"]): s["spool_id"] for s in slots}
    busy, trays = printer.state()
    if busy:
        raise SyncError("A print is running. Nothing was sent; try again when it ends.")
    known, done, sent = {}, {}, {}
    for i, r in enumerate(rows):
        key, size = (r["unit"], r["tray"]), r["size"]
        tray = trays.get(key) or {}
        if loaded.get((printer.dev, *key)) != r["spool"] or canon_id(tray.get("tray_info_idx")) != r["filament_id"]:
            done[i] = "Not sent: the slot has changed since the slice. Slice again."
            continue
        if r["want"] >= 0:
            if size not in known:
                known[size] = printer.profiles(size)
            if not any(p["index"] == r["want"] and p["name"] == r["want_name"] and p["filament_id"] == r["filament_id"]
                       and p["nozzle"] == r["nozzle_key"] for p in known[size]):
                done[i] = "Not sent: the K profiles on the printer have changed. Slice again."
                continue
        if to_int(tray.get("cali_idx")) == r["want"]:
            done[i] = "Already set"
            continue
        try:
            printer.select(*key, r["want"], tray["tray_info_idx"], size)
            sent[i] = key
        except SyncError as e:
            done[i] = str(e)
            break  # do not keep trying a printer that says no
    if sent:
        for wait in (1, 3, 5):
            time.sleep(wait)
            try:
                trays = printer.state()[1]
            except SyncError:
                trays = {}
                break
            if all(to_int((trays.get(k) or {}).get("cali_idx")) == rows[i]["want"] for i, k in sent.items()):
                break
        for i, k in sent.items():
            ok = to_int((trays.get(k) or {}).get("cali_idx")) == rows[i]["want"]
            done[i] = "Set" if ok else "Sent, but not confirmed. Check the slot in OrcaSlicer"
    return done


# ------------------------------------------------------------------------ tab

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark;--bg:var(--orca-bg,Canvas);--fg:var(--orca-fg,CanvasText)}
body{font:13px system-ui,sans-serif;margin:0;padding:20px 24px 0;background:var(--bg);color:var(--fg)}
h1{font-size:18px;margin:0 0 4px}h2{font-size:15px;margin:24px 0 4px}tr.ch td{font-weight:600}p{margin:0 0 14px;opacity:.75}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #8884}
td.n{text-align:right;white-space:nowrap}td.i{font-family:ui-monospace,monospace;font-size:12px;opacity:.75}
.sw{display:inline-block;width:12px;height:12px;border:1px solid #888;border-radius:3px;margin-right:6px;vertical-align:-2px}
#bar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:8px;align-items:center}
button{padding:6px 14px}select{max-width:260px}#txt{flex:1}#msg{white-space:pre-wrap}#st{opacity:.75}#st.bad{color:#c62828;opacity:1}
</style></head><body><h1>SpoolEase</h1>
<p>Linked spools keep their weight in step with SpoolEase. Tick others to add or link them in your Bambu cloud library. Sealed stock is left out. Nothing is ever deleted.</p>
<table><thead><tr><th></th><th>#</th><th>Spool</th><th>Filament ID</th><th>Slot</th><th>Left</th><th>Linked</th><th>Action</th><th>Why</th></tr></thead><tbody id="b"></tbody></table>
<div id="k" hidden><h2>K values for the last slice</h2><p id="kt"></p>
<table><thead><tr><th>Slot</th><th>#</th><th>Spool</th><th>Nozzle</th><th>K now</th><th>K it should have</th><th>Why</th></tr></thead><tbody id="kb"></tbody></table>
<p style="margin-top:12px"><button id="ks" disabled>Set K on printer</button> <span id="kn"></span></p></div>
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
  if(d.k){$("k").hidden=false;$("kt").textContent=d.k.text;const b=$("kb");b.textContent="";d.k.rows.forEach(r=>{const tr=document.createElement("tr");if(r.change)tr.className="ch";
    [r.slot,r.spool,r.name,r.nozzle,r.now_text,r.want_text||"-",r.why].forEach(x=>{tr.appendChild(document.createElement("td")).textContent=x});b.append(tr)});
    const n=d.k.rows.filter(r=>r.change).length;$("ks").disabled=!n||!d.k.ready;$("kn").textContent=n&&!d.k.ready?"Add the printer's address and access code in this plugin's settings to use this.":n?"Changes "+n+(n>1?" slots.":" slot."):""}
  if(d.msg!==undefined){$("msg").textContent=d.msg;$("r").disabled=false;$("a").disabled=!have}
});
$("r").onclick=()=>{busy("Syncing...");orca.postMessage({do:"sync"})};
$("a").onclick=()=>{const p=[...document.querySelectorAll("input:checked")].map(i=>[i.dataset.s,...i.dataset.v.split("|")]);
  if(!p.length){$("msg").textContent="Nothing is ticked.";return}busy("Updating the library...");orca.postMessage({do:"apply",picks:p})};
$("ks").onclick=()=>{$("ks").disabled=true;$("kn").textContent="Checking the printer...";orca.postMessage({do:"k"})};
orca.postMessage({do:"show"});
</script></body></html>"""

POPUP = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark}body{font:13px system-ui,sans-serif;margin:0;padding:16px 20px;background:var(--orca-bg,Canvas);color:var(--orca-fg,CanvasText)}
p{margin:0 0 12px}table{border-collapse:collapse;width:100%;margin-bottom:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #8884}
button{padding:6px 14px;margin-right:8px}
</style></head><body><p id="t">Loading...</p>
<table><thead><tr><th>Slot</th><th>Spool</th><th>Nozzle</th><th>K now</th><th>K it should have</th></tr></thead><tbody id="b"></tbody></table>
<button id="s" disabled>Set K on printer</button><button id="c">Not now</button>
<script>
const $=i=>document.getElementById(i);let shown=0,timer;
orca.onMessage(d=>{if(!d||!d.k)return;clearTimeout(timer);const rows=d.k.rows.filter(r=>r.change);
  if(rows.length||!shown){$("b").textContent="";rows.forEach(r=>{const tr=document.createElement("tr");
    [r.slot,"#"+r.spool+" "+r.name,r.nozzle,r.now_text,r.want_text].forEach(x=>{tr.appendChild(document.createElement("td")).textContent=x});$("b").append(tr)})}
  shown=rows.length;$("t").textContent=d.k.text;$("s").disabled=!shown||!d.k.ready;$("c").textContent=shown?"Not now":"Close";
  if(!shown)timer=setTimeout(()=>orca.close(),4000)});
$("s").onclick=()=>{$("s").disabled=true;$("t").textContent="Checking the printer...";orca.postMessage({do:"k"})};
$("c").onclick=()=>orca.close();
orca.postMessage({do:"k_show"});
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
<label><input type="checkbox" id="k_preview"> After slicing, show which K value each slot should have</label>
<label><input type="checkbox" id="k_popup"> Open a window when a slot's K should change</label>
<small>Needs SpoolEase check selected in the process preset, under Others > Slicing Pipeline Plugin, and Preferences > Log Level set to debug.</small>
<label>Printer IP address<input type="text" id="printer_ip"></label>
<label>Printer LAN access code<input type="password" id="printer_code" autocomplete="off"></label>
<small>Only for the "Set K on printer" button. Nothing is sent until you press it. OrcaSlicer stores the code unencrypted.</small>
<button id="s">Save</button> <span id="m"></span>
<script>
const D=__DEFAULTS__,T=["console_url","api_token","printer_ip","printer_code"],C=["skip_cert_check","auto_update_weights","notify_when_ok","k_preview","k_popup"],$=i=>document.getElementById(i);let cur={};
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
_popup = None  # the window with K changes
_refused = set()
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


def log_folder():
    """<data folder>/log, from <data folder>/orca_plugins/plugin_data/<this plugin>."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(_storage)))), "log")


def post(data):
    if _page is not None:
        _page.post_message(data)
    if _popup is not None and "k" in data and _popup.is_open():
        _popup.post(data)


def open_popup():
    global _popup
    if _popup is None or not _popup.is_open():  # an open one is updated by post()
        _popup = orca.host.ui.create_window(html=POPUP, title="SpoolEase: K values", width=720, height=300,
                                            on_message=popup_message)


def popup_message(message):  # on the UI thread
    if isinstance(message, dict) and message.get("do") == "k":
        _jobs.put(("k", None))
    elif isinstance(message, dict) and message.get("do") == "k_show":
        _jobs.put(("k_show", None))


def allowed(host, port):
    """Let OrcaSlicer ask for permission and wait for the answer. That only works on the
    UI thread, inside a call to one of this plugin's capabilities, such as the tab's
    on_message. On the worker the first try always fails, and in the callback of a
    window OrcaSlicer does not ask at all."""
    try:
        sys.audit("http.client.connect", None, host, port)
    except PermissionError:
        return False
    return True


def start(job, picks=None):
    """The tab asked for a job."""
    cfg = settings()
    console, printer, used = console_host(cfg), cfg["printer_ip"].strip(), hosts_in_use(cfg)
    host, port = (printer, 8883) if job == "k" else (console, 443)
    if host in used and not allowed(host, port):
        return _jobs.put(("denied", (job, host)))
    if job == "show" and printer in used and printer not in _refused and not allowed(printer, 8883):
        _refused.add(printer)  # asked now so that the window's button works at once; a no can wait for the button
    _jobs.put((job, picks))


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
        self.k = None         # K preview of the last slice
        self.hosts = None     # the addresses in hosts.json
        self.offered = None   # the changes the window was last opened for
        self.step_due = float("inf")  # when to conclude that a slice ran without the check step
        self.step_ran = float("-inf")
        self.status = {"status": "Not synced yet.", "bad": False}
        self.next_poll = self.next_sync = time.monotonic() + 15

    def stop(self):
        self.stopping = True
        _jobs.put(None)

    def run(self):
        while not self.stopping:
            try:
                job = _jobs.get(timeout=max(0.1, min(self.next_poll, self.next_sync, self.step_due) - time.monotonic()))
            except queue.Empty:
                job = ("tick", None)
            if job is None or self.stopping:
                return
            try:
                self.remember_hosts()
                getattr(self, "do_" + job[0])(job[1])
            except Exception as e:  # noqa: BLE001 - the thread has to survive anything
                log("%s: %r" % (job[0], e))

    def remember_hosts(self):
        hosts = hosts_in_use(settings())
        if hosts != self.hosts:
            self.hosts = hosts  # first, so that a full disk is reported once
            write_json("hosts.json", hosts)

    # jobs

    def do_check(self, need):
        # The step can run more than once for one slice.
        now = self.step_ran = time.monotonic()
        if self.last_need and self.last_need[0] == need and now - self.last_need[1] < 20:
            return
        self.last_need = (need, now)
        try:
            cfg = settings()
            console = Console(cfg)
            slots = console.slots()
            if cfg["k_preview"] or any(s["spool_id"] not in self.spools for s in slots):
                self.spools = console.spools()
            status, rows = check(need, slots, self.spools, cfg["near_limit_g"])
            if status != "ok" or cfg["notify_when_ok"]:
                notify(check_message(rows), status != "ok")
        except SyncError as e:
            if settings()["k_preview"]:
                self.show_k([], "%s: Could not work out the K values: %s" % (time.strftime("%H:%M"), e))
            return notify("Could not check the filament: %s" % e, True)
        if cfg["k_preview"]:
            self.preview_k(rows, slots)

    def do_sliced(self, _):
        """OrcaSlicer finished a slice. Only the check step may read its G-code,
        and that step has to be selected in each process preset."""
        self.step_due = time.monotonic() + 5

    def do_k_show(self, _):
        """The window has loaded."""
        if self.k:
            post(self.k)

    def do_denied(self, what):
        job, host = what
        if job == "k":
            return self.show_k((self.k or {}).get("k", {}).get("rows", []),
                               "OrcaSlicer was not allowed to contact the printer. Nothing was sent.")
        self.status = {"bad": True, "status": "OrcaSlicer was not allowed to contact SpoolEase (%s)." % host}
        post({**self.status, "msg": ""})

    def do_k(self, _):
        """The "Set K on printer" button."""
        rows = [r for r in (self.k or {}).get("k", {}).get("rows", []) if r["change"]]
        if not rows:
            return post(self.k or {})
        every, results = self.k["k"]["rows"], []
        try:
            cfg = settings()
            if not (cfg["printer_ip"] and cfg["printer_code"]):
                raise SyncError("Add the printer's address and access code in this plugin's settings first.")
            if len({r["dev"] for r in rows}) > 1:
                raise SyncError("The slots are on different printers, and this plugin has the address of only one.")
            slots = Console(cfg).slots()
            printer = Printer(cfg["printer_ip"].strip(), cfg["printer_code"].strip(), rows[0]["dev"])
            try:
                done = set_k(printer, rows, slots)
            finally:
                printer.close()
            for i, r in enumerate(rows):
                r["why"] = done.get(i, "Not sent")
                if r["why"] in ("Set", "Already set"):
                    r.update(now=r["want"], now_text=r["want_text"], change=False)
                results.append("%s: %s" % (r["slot"], r["why"]))
            log("K: %s" % "; ".join(results))
            message = "; ".join(results)
        except Exception as e:  # noqa: BLE001 - shown in the tab instead
            log("K: %r" % e)
            message = str(e)
        self.show_k(every, "%s: %s" % (time.strftime("%H:%M"), message))

    def waiting_k(self, cfg):
        """The tab always says where the K preview stands."""
        if not cfg["k_preview"]:
            self.k = None
        elif self.k is not None:
            self.k["k"]["ready"] = bool(cfg["printer_ip"] and cfg["printer_code"])
        else:
            self.show_k([], "Waiting for a slice. " + STEP_HINT)

    def show_k(self, rows, text):
        cfg = settings()
        self.k = {"k": {"rows": rows, "text": text, "ready": bool(cfg["printer_ip"] and cfg["printer_code"])}}
        post(self.k)

    def preview_k(self, rows, slots):
        out, busy = [], False
        try:
            for dev in sorted({s["printer"] for r in rows for s in r["fits"]}):
                printer = read_printer(log_folder(), dev, [(s["unit"], s["slot"]) for s in slots if s["printer"] == dev])
                out += plan_k(rows, self.spools, dev, printer)
                busy = busy or printer["busy"]
            n = sum(r["change"] for r in out)
            text = "%d of %d matching slots would change. Nothing has been sent.%s" % (
                n, len(out), " A print is running, so changes have to wait until it ends." if busy else "")
            if not out:
                text = "No loaded spool matches the filaments of this slice."
        except Exception as e:  # noqa: BLE001 - shown in the tab instead
            log("K preview: %r" % e)
            return self.show_k([], "%s: Could not work out the K values: %s" % (time.strftime("%H:%M"), e))
        self.show_k(out, "%s: %s" % (time.strftime("%H:%M"), text))
        changes = [(r["dev"], r["slot"], r["spool"], r["now"], r["want"]) for r in out if r["change"]]
        if changes and settings()["k_popup"] and self.k["k"]["ready"] and not busy and changes != self.offered:
            try:
                open_popup()
                self.offered = changes
                return
            except Exception as e:  # noqa: BLE001 - the notification is the fallback
                log("K window: %r" % e)
        if changes:
            notify("K values to set in the SpoolEase tab: " + "; ".join(
                "%s should have %s, has %s" % (r["slot"], r["want_text"], r["now_text"]) for r in out if r["change"]), False)
        else:
            self.offered = None

    def do_show(self, _):
        """The tab was opened."""
        self.waiting_k(settings())
        if self.session:
            post({**self.status, "rows": self.session.rows, "msg": ""})
        if self.k:
            post(self.k)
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
        if now >= self.step_due:
            self.step_due = float("inf")
            if cfg["k_preview"] and now - self.step_ran > 30:
                self.show_k([], "%s: You sliced, but the SpoolEase check step did not run, so the K values are unknown. %s" % (
                    time.strftime("%H:%M"), STEP_HINT))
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

        def on_lifecycle_event(self, event, ctx):  # on the slicing thread, so only pass it on
            if event == orca.LifecycleEvent.GCodeExportFinished:
                _jobs.put(("sliced", None))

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
            if isinstance(message, dict) and message.get("do") in ("show", "sync", "apply", "k"):
                start(message["do"], message.get("picks") or [])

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
            urls = ["https://api.bambulab.com"]
            try:
                orca.request_permissions(network=urls + hosts_at_load(), threading=True)
            except ValueError as e:  # a mistyped address must not keep the plugin from loading
                log("permissions: %r" % e)
                orca.request_permissions(network=urls, threading=True)
            orca.register_capability(SpoolEasePage)
            orca.register_capability(SpoolEaseSync)
            orca.register_capability(SpoolEaseCheck)

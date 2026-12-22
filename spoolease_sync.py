# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "SpoolEase Sync"
# description = "Copies opened spools and their remaining weight from a SpoolEase console into the Bambu cloud library shown by Bambu Filament Manager, and checks after slicing that the loaded spools hold enough filament."
# author = "Local"
# version = "0.1.2"
# ///
"""SpoolEase -> Bambu Filament Manager.

Two capabilities:

* "SpoolEase sync" (script): opens a window listing what would change in the
  Bambu cloud library. Nothing is added or linked until Apply is pressed. Spools
  linked that way then get weight-only updates in the background.
* "SpoolEase check" (slicing pipeline): after slicing, compares the grams needed
  with the spools the console says are in each slot, and shows a notification.
  It never blocks or changes a slice.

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

VERSION = "0.1.2"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {
    "console_url": "",
    "api_token": "",
    "auto_update_weights": True,
    "notify_when_ok": True,
    "near_limit_g": 20,
}
UPDATE_INTERVAL_S = 600
MIN_AUTO_CHANGE_G = 5
TIMEOUT_S = 20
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
    pass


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


def to_int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError, OverflowError):
        return None


def https_json(host, port, method, path, headers, body=None, raw=False, who="server"):
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT_S, context=ctx)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload, status = resp.read(), resp.status
    except PermissionError as e:
        raise SyncError("OrcaSlicer has not allowed access to %s yet. Allow it, then try again." % host) from e
    except (OSError, http.client.HTTPException) as e:
        raise SyncError("Could not reach %s (%s): %s" % (who, host, e)) from e
    finally:
        conn.close()
    if status == 401:
        raise SyncError("%s rejected the login (401)." % who)
    if not 200 <= status < 300:
        raise SyncError("%s answered HTTP %d to %s %s: %s" % (
            who, status, method, path.split("?")[0], payload[:200].decode("utf-8", "replace")))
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
        gross, core, total = to_int(row[11]), to_int(row[9]), to_int(row[8])
        net = None
        if gross is not None and core is not None:
            net = max(0, gross - core)
            if total:
                net = min(net, total)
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
                                "spool_id": str(s["spool_id"]), "type": s.get("spool_material_type") or "",
                                "net": s.get("weight_net")})
    return out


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

    def spools(self):
        return parse_store(https_json(self.host, self.port, "GET", "/api/internal/store-backup",
                                      self.headers, raw=True, who="SpoolEase"))

    def slots(self):
        return parse_slots(https_json(self.host, self.port, "GET", "/api/internal/printers/slots",
                                      self.headers, who="SpoolEase"))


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
        self._call("POST", self.PATH, body)

    def set_weight(self, spool, net, total=None):
        body = {"id": int(spool["id"]), "netWeight": int(net), "filamentName": spool.get("filamentName") or "Filament"}
        if total:
            body["totalNetWeight"] = int(total)
        self._call("PUT", self.PATH, body)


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

    rows = []
    for s in sorted(todo, key=lambda x: int(x["id"])):
        bambu = s["brand"].lower().startswith("bambu")
        row = {"spool": s["id"], "name": spool_name(s), "color": s["color"], "net": s["net"],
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
            twins = [x for v in free.values() for x in v if looks_like(s, x)]
            if twins:
                row["why"] += ". Possible duplicate in the library: " + ", ".join(describe(x) for x in twins)
            continue
        k = key(s["filament_id"], s["color"])
        matches = free.get(k, []) if k[0] else []
        if matches:
            c = matches[0]
            if len(matches) == 1 and len(wanting[k]) == 1:
                row.update(action="link", cloud=str(c["id"]), tick=not bambu and not c.get("RFID"),
                           why="Same filament and color is already in the library (%s g)" % to_int(c.get("netWeight")))
            else:
                row.update(action="create",
                           why="%d similar library spools; tick only if this one is not among them" % len(matches))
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
                raise SyncError("Library spool %s is gone. Refresh and try again." % r["cloud"])
            if to_int(c.get("netWeight")) != s["net"] or missing_total(c, s):
                cloud_api.set_weight(c, s["net"], missing_total(c, s))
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


def save_links(links):
    path = os.path.join(storage_dir(), "links.json")
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(links, fh, indent=1)
    os.replace(path + ".tmp", path)


_sync_lock = threading.Lock()


def update_linked_weights(cfg):
    """Background pass: weight only, and only spools already linked."""
    with _sync_lock:
        saved = load_links()
        if not saved:
            return 0
        spools, api = Console(cfg).spools(), Cloud()
        n = 0
        by_id = {str(c.get("id")): c for c in api.list()}
        for sid, cid in saved.items():
            s, c = spools.get(sid), by_id.get(cid)
            if not s or not c or s["net"] is None:
                continue
            if abs((to_int(c.get("netWeight")) or 0) - s["net"]) >= MIN_AUTO_CHANGE_G:
                api.set_weight(c, s["net"], missing_total(c, s))
                n += 1
        return n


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


# ---------------------------------------------------------------- sync window

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark}
body{font:13px system-ui,sans-serif;margin:16px;background:Canvas;color:CanvasText}
h1{font-size:17px;margin:0 0 4px}p{margin:0 0 12px;opacity:.75}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #8884}
td.n{text-align:right;white-space:nowrap}.sw{display:inline-block;width:12px;height:12px;border:1px solid #888;border-radius:3px;margin-right:6px;vertical-align:-2px}
#bar{position:sticky;bottom:0;background:Canvas;padding:12px 0;display:flex;gap:8px;align-items:center}
button{padding:6px 14px}#msg{flex:1;white-space:pre-wrap}
</style></head><body><h1>SpoolEase to Bambu Filament Manager</h1>
<p>Ticked rows will be changed in your Bambu cloud library. Sealed stock is left out. Nothing is ever deleted.</p>
<table><thead><tr><th></th><th>#</th><th>Spool</th><th>Slot</th><th>Left</th><th>Action</th><th>Why</th></tr></thead><tbody id="b"></tbody></table>
<div id="bar"><span id="msg">Loading...</span><button id="r">Refresh</button><button id="a" disabled>Apply ticked</button></div>
<script>
const $=i=>document.getElementById(i),A={create:"Add",link:"Link and set weight",update:"Update weight",none:""};
function busy(t){$("msg").textContent=t;$("a").disabled=$("r").disabled=true}
orca.onMessage(d=>{
  if(d.rows){const b=$("b");b.textContent="";d.rows.forEach(r=>{
    const tr=document.createElement("tr"),c=()=>tr.appendChild(document.createElement("td"));
    let t=c();if(r.action!=="none"){const i=document.createElement("input");i.type="checkbox";i.checked=r.tick;i.dataset.s=r.spool;t.append(i)}
    c().textContent=r.spool;t=c();const s=document.createElement("span");s.className="sw";s.style.background=r.color||"transparent";t.append(s,r.name);
    c().textContent=r.slot;t=c();t.className="n";t.textContent=r.net==null?"?":r.net+" g";c().textContent=A[r.action];c().textContent=r.why;b.append(tr)});}
  $("msg").textContent=d.msg||"";$("r").disabled=false;$("a").disabled=!d.rows;
});
$("r").onclick=()=>{busy("Loading...");orca.postMessage({do:"refresh"})};
$("a").onclick=()=>{const p=[...document.querySelectorAll("input:checked")].map(i=>i.dataset.s);
  if(!p.length){$("msg").textContent="Nothing is ticked.";return}busy("Updating the library...");orca.postMessage({do:"apply",spools:p})};
orca.postMessage({do:"refresh"});
</script></body></html>"""

SETTINGS_PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root{color-scheme:light dark}body{font:13px system-ui,sans-serif;margin:16px;background:Canvas;color:CanvasText}
label{display:block;margin:0 0 12px}input[type=text],input[type=password]{display:block;width:100%;box-sizing:border-box;margin-top:4px;padding:6px}
small{display:block;opacity:.75;margin:-6px 0 12px}</style></head><body>
<label>SpoolEase API address (https://...)<input type="text" id="console_url"></label>
<label>SpoolEase API token<input type="password" id="api_token" autocomplete="off"></label>
<small>Create one in SpoolEase: gear icon, API tab. OrcaSlicer stores it unencrypted.</small>
<label><input type="checkbox" id="auto_update_weights"> Keep linked spools' weights up to date in the background</label>
<label><input type="checkbox" id="notify_when_ok"> Also notify when there is enough filament</label>
<button id="s">Save</button> <span id="m"></span>
<script>
const D=__DEFAULTS__,T=["console_url","api_token"],C=["auto_update_weights","notify_when_ok"],$=i=>document.getElementById(i);let cur={};
function show(c){cur=Object.assign({},D,c||{});T.forEach(k=>$(k).value=cur[k]);C.forEach(k=>$(k).checked=!!cur[k])}
show(orca.getConfig());if(orca.onConfig)orca.onConfig(show);
$("s").onclick=()=>{T.forEach(k=>cur[k]=$(k).value.trim());C.forEach(k=>cur[k]=$(k).checked);orca.saveConfig(cur);$("m").textContent="Saved"};
</script></body></html>"""


class SyncSession:
    """What the window shows and does; separate from OrcaSlicer so it can be tested."""

    def __init__(self, cfg, console=None, cloud=None, load=load_links, save=save_links):
        self.console, self.cloud_api = console or Console(cfg), cloud or Cloud()
        self.load, self.save = load, save

    def refresh(self):
        self.spools = self.console.spools()
        self.cloud = self.cloud_api.list()
        try:
            slots = self.console.slots()
        except SyncError as e:
            log("slots: %s" % e)
            slots = []
        self.links = resolve_links(self.spools, self.cloud, self.load())
        self.rows = make_plan(self.spools, self.cloud, self.links, slots)
        return self.rows

    def apply(self, ids):
        chosen = [r for r in self.rows if r["spool"] in ids and r["action"] != "none"]
        done = apply_rows(chosen, self.spools, self.cloud_api, self.cloud, self.links, self.save)
        return "Added %(create)d, linked %(link)d, updated %(update)d." % done


# ------------------------------------------------------------ OrcaSlicer glue

_settings_owner = None
_checks = queue.Queue()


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


class Worker(threading.Thread):
    """Runs slice checks and the background weight updates off the UI and slicing threads."""

    def __init__(self):
        super().__init__(name="spoolease-sync", daemon=True)
        self.stopping = False
        self.spools = {}

    def stop(self):
        self.stopping = True
        _checks.put(None)

    def run(self):
        next_update, last = time.monotonic() + 30, None
        while not self.stopping:
            try:
                need = _checks.get(timeout=max(1, next_update - time.monotonic()))
            except queue.Empty:
                need = None
            if self.stopping:
                return
            if need:
                # The step can run more than once for one slice.
                if last and last[0] == need and time.monotonic() - last[1] < 20:
                    continue
                last = (need, time.monotonic())
                self.guard(lambda: self.slice_check(need), "Could not check the filament: ")
            if time.monotonic() >= next_update:
                next_update = time.monotonic() + UPDATE_INTERVAL_S
                cfg = settings()
                if cfg["auto_update_weights"] and cfg["console_url"] and cfg["api_token"]:
                    self.guard(lambda: update_linked_weights(cfg), None)

    def guard(self, fn, prefix):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - the thread has to survive anything
            log("%s%r" % (prefix or "background update: ", e))
            if prefix and not self.stopping:
                try:
                    notify(prefix + str(e), True)
                except Exception as e2:  # noqa: BLE001
                    log("notify: %r" % e2)

    def slice_check(self, need):
        cfg = settings()
        console = Console(cfg)
        slots = console.slots()
        if any(s["spool_id"] not in self.spools for s in slots):
            self.spools = console.spools()  # only for each spool's color and filament id
        status, rows = check(need, slots, self.spools, cfg["near_limit_g"])
        if status != "ok" or cfg["notify_when_ok"]:
            notify(check_message(rows), status != "ok")


if orca is not None:

    class SpoolEaseSync(orca.script.ScriptPluginCapabilityBase):
        worker = None
        commands = None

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
            self.on_cancelled()

        def on_cancelled(self):
            if self.commands is not None:
                self.commands.put(None)

        def execute(self):
            commands = self.commands = queue.Queue()
            window = orca.host.ui.create_window(PAGE, "SpoolEase sync", 980, 640,
                                                on_message=commands.put, on_close=lambda: commands.put(None))
            session = None
            try:
                while True:
                    cmd = commands.get()
                    if cmd is None:
                        break
                    if isinstance(cmd, str):
                        cmd = json.loads(cmd)
                    msg = ""
                    try:
                        with _sync_lock:
                            if cmd.get("do") == "apply" and session:
                                try:
                                    msg = session.apply(set(cmd.get("spools") or [])) + \
                                        " Press refresh in Filament Manager to see it."
                                except SyncError as e:
                                    msg = "Stopped: %s" % e
                            else:
                                session = SyncSession(settings())
                            window.post({"rows": session.refresh(), "msg": msg})
                    except SyncError as e:
                        window.post({"msg": (msg + "\n" if msg else "") + str(e)})
            finally:
                self.commands = None
                if window.is_open():
                    window.close()
            return orca.ExecutionResult.success("SpoolEase sync closed")

    class SpoolEaseCheck(orca.slicing.SlicingPipelineCapabilityBase):
        def get_name(self):
            return "SpoolEase check"

        def execute(self, ctx):
            path = getattr(ctx, "gcode_path", "") or ""
            if path:
                try:
                    need = parse_gcode(path)
                    if need:
                        _checks.put(need)
                except Exception as e:  # noqa: BLE001 - a check must never fail a slice
                    log("slice: %r" % e)
            return orca.ExecutionResult.success()

    @orca.plugin
    class SpoolEasePlugin(orca.base):
        def register_capabilities(self):
            orca.request_permissions(network=["https://api.bambulab.com"], threading=True)
            orca.register_capability(SpoolEaseSync)
            orca.register_capability(SpoolEaseCheck)

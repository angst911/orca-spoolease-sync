"""Make a copy of the installed Bambu Filament Manager plugin that finds library
spools in the AMS again.

    python patch_filament_manager.py [installed-plugin.py] [output.py]

OrcaSlicer 2.5 reports its own filament ids (OF...) for AMS slots, while Bambu's
library stores Bambu's (GF...). The manager compares the two as they are, so a
slot without a Bambu RFID tag never matches. The copy compares both in Bambu's
form. When SpoolEase Sync is running it also uses the console's slot list, which
tells apart spools of the same product and color.

The original is only read. It carries no license, so the copy is for your own use.
"""
import glob
import json
import os
import re
import sys

import spoolease_sync

MARK = "# ---------------------------------------------------------------------------\n# OrcaSlicer bindings\n"
NEEDED = ("def build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match=True):",
          "def build_printers_view(printers, catalog, spools, device_names, selected, soft_match=True, now=None):",
          "def build_create_from_tray(tray, catalog, total_override=None):",
          "def catalog_lookup(catalog, filament_id):", "def parse_slice_gcode(path,", "def norm_hex(")

SHIM = r'''# ---------------------------------------------------------------------------
# Added by patch_filament_manager.py: match AMS slots to library spools
# ---------------------------------------------------------------------------
_ORCA_TO_BAMBU = __IDS__
_SLOT_MAP_MAX_AGE_S = 900


def _bambu_id(fid):
    fid = str(fid or "")
    return _ORCA_TO_BAMBU.get(fid, fid)


def _slot_map():
    """SpoolEase Sync's note of which library spool is in which slot, if fresh."""
    root = HERE
    while os.path.basename(root).lower() != "orca_plugins":
        if os.path.dirname(root) == root:
            return {}
        root = os.path.dirname(root)
    try:
        with open(os.path.join(root, "plugin_data", "spoolease_sync", "slots.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if 0 <= time.time() - data["time"] < _SLOT_MAP_MAX_AGE_S else {}
    except Exception:  # noqa: BLE001 - not installed, or being written
        return {}


_orig_catalog_lookup, _orig_build_tray_view = catalog_lookup, build_tray_view
_orig_build_printers_view, _orig_build_create = build_printers_view, build_create_from_tray
_orig_parse_slice_gcode = parse_slice_gcode


def catalog_lookup(catalog, filament_id):
    return _orig_catalog_lookup(catalog, _bambu_id(filament_id))


def build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match=True):
    tray = dict(tray, tray_info_idx=_bambu_id(tray.get("tray_info_idx")))
    known = printer.get("_slots", {}).get("%s:%s" % (unit_id, tray.get("id", "0"))) or {}
    spool = printer.get("_by_id", {}).get(str(known.get("library_id")))
    # Only trust the note while it agrees with what the printer reports for the slot.
    if spool and tray["tray_info_idx"] in ("", spool.get("filamentId")):
        if known.get("net") is not None:
            spool = dict(spool, netWeight=max(0, known["net"]))
        spools_by_soft = {(tray["tray_info_idx"], norm_hex(tray.get("tray_color"))): spool}
    else:
        spool = None
        # The console knows the spool, but it is not linked: borrow a look-alike's
        # entry as before, though never one that is linked to another spool.
        if known and tray["tray_info_idx"] == known.get("filament_id"):
            other = spools_by_soft.get((tray["tray_info_idx"], norm_hex(tray.get("tray_color"))))
            if other and known.get("net") is not None and str(other.get("id")) not in printer.get("_linked", ()):
                spool = dict(other, netWeight=max(0, known["net"]))
            spools_by_soft = {(tray["tray_info_idx"], norm_hex(tray.get("tray_color"))): spool} if spool else {}
    view = _orig_build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match)
    if spool and (view.get("match") or {}).get("kind") == "soft":
        view["match"]["kind"] = "spoolease"
    return view


def build_printers_view(printers, catalog, spools, device_names, selected, soft_match=True, now=None):
    note = _slot_map()
    spools = [dict(s, filamentId=_bambu_id(s.get("filamentId"))) for s in spools]
    by_id = {str(s.get("id")): s for s in spools}
    # The first of several look-alikes wins, so put those known to be elsewhere last.
    linked = set(note.get("linked") or [])
    spools.sort(key=lambda s: str(s.get("id")) in linked)
    printers = {dev: dict(p, _slots=(note.get("printers") or {}).get(dev) or {}, _by_id=by_id, _linked=linked)
                for dev, p in printers.items()}
    return _orig_build_printers_view(printers, catalog, spools, device_names, selected, soft_match, now)


def build_create_from_tray(tray, catalog, total_override=None):
    return _orig_build_create(dict(tray, tray_info_idx=_bambu_id(tray.get("tray_info_idx"))), catalog, total_override)


def parse_slice_gcode(*args, **kwargs):
    info = _orig_parse_slice_gcode(*args, **kwargs)
    for f in info["filaments"]:
        f["filament_id"] = _bambu_id(f["filament_id"])
    return info


'''


# The slot card only showed the printer's own estimate, which needs a Bambu RFID tag.
PAGE_EDITS = (
    ("  var m = s.match;\n",
     "  var m = s.match;\n  var fromLib = rem==null && m && m.total>0 && m.net!=null;\n"
     "  if(fromLib) rem = Math.max(0, Math.min(100, Math.round(100*m.net/m.total)));\n"),
    ("(m.kind==='soft'?'Colour match: ':'In library: ')",
     "(m.kind==='soft'?'Colour match: ':m.kind==='spoolease'?'SpoolEase: ':'In library: ')"),
    ("rem+'%'+(s.remain_g!=null?", "rem+'%'+(!fromLib&&s.remain_g!=null?"),
)


def patch(text):
    text = text.replace("\r\n", "\n")
    if "_ORCA_TO_BAMBU" in text:
        raise SystemExit("This file is already patched.")
    missing = [x for x in NEEDED if text.count(x) != 1]
    if text.count(MARK) != 1 or missing:
        raise SystemExit("This version of the plugin is laid out differently; not patching it.")
    text, n = re.subn(r'(?m)^# name = "Bambu Filament Manager"$', '# name = "Bambu Filament Manager (AMS match)"', text)
    if n != 1:
        raise SystemExit("Unexpected plugin header; not patching it.")
    for old, new in PAGE_EDITS:
        if text.count(old) != 1:
            raise SystemExit("The slot card is laid out differently; not patching it.")
        text = text.replace(old, new)
    return text.replace(MARK, SHIM.replace("__IDS__", json.dumps(spoolease_sync.ORCA_TO_BAMBU)) + MARK)


def main(argv):
    if argv:
        src = argv[0]
    else:
        found = [f for f in glob.glob(os.path.join(spoolease_sync.data_dir(), "orca_plugins", "_subscribed", "*", "*", "*.py"))
                 if '# name = "Bambu Filament Manager"\n' in open(f, encoding="utf-8", errors="replace").read(4000)]
        if len(found) != 1:
            raise SystemExit("Found %d installed copies; give the file's path." % len(found))
        src = found[0]
    out = argv[1] if len(argv) > 1 else "filament_manager_ams_match.py"
    with open(src, encoding="utf-8") as fh:
        text = patch(fh.read())
    compile(text, out, "exec")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("Wrote %s" % out)


if __name__ == "__main__":
    main(sys.argv[1:])

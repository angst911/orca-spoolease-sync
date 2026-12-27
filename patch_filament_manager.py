"""Make a copy of the installed Bambu Filament Manager plugin (0.3.2) that knows
which spool is in each AMS slot.

    python patch_filament_manager.py [installed-plugin.py] [output.py]

By itself the manager can only guess between spools of the same product and color.
SpoolEase Sync writes down every minute which library spool is in which slot
(slots.json). The copy reads that file and matches by it. Nothing goes to the cloud.

The original is only read. It carries no license, so the copy is for your own use.
"""
import glob
import os
import re
import sys

import spoolease_sync

MARK = "# ---------------------------------------------------------------------------\n# OrcaSlicer bindings\n"
NEEDED = ("def build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match=True,\n"
          "                    spools_by_slot=None, spools_by_type=None):",
          "def build_printers_view(printers, catalog, spools, device_names, selected, soft_match=True, now=None):",
          "def spool_slot(spool):")

SHIM = r'''# ---------------------------------------------------------------------------
# Added by patch_filament_manager.py: take AMS slots from SpoolEase Sync
# ---------------------------------------------------------------------------
_SLOT_MAP_MAX_AGE_S = 900
_orig_build_tray_view, _orig_build_printers_view = build_tray_view, build_printers_view


def _slot_map():
    """{printer: {"unit:slot": {library_id, net, ...}}} from SpoolEase Sync, if fresh."""
    root = HERE
    while os.path.basename(root).lower() != "orca_plugins":
        if os.path.dirname(root) == root:
            return {}
        root = os.path.dirname(root)
    try:
        with open(os.path.join(root, "plugin_data", "spoolease_sync", "slots.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data["printers"] if 0 <= time.time() - data["time"] < _SLOT_MAP_MAX_AGE_S else {}
    except Exception:  # noqa: BLE001 - not installed, or being written
        return {}


def build_printers_view(printers, catalog, spools, device_names, selected, soft_match=True, now=None):
    """The manager already honors a slot recorded on a spool, so record SpoolEase's
    slots on copies made for this view."""
    note = _slot_map()
    at = {}         # library id -> (place, net)
    for dev, slots in note.items():
        for key, known in slots.items():
            if known.get("library_id"):
                at[str(known["library_id"])] = ((dev,) + tuple(key.split(":")), known.get("net"))
    taken = {(dev,) + tuple(key.split(":")) for dev, slots in note.items() for key in slots}
    placed = []
    for s in spools:
        place, net = at.get(str(s.get("id")), (None, None))
        if place:
            s = dict(s, devId=place[0], amsId=place[1], slotId=place[2], inPrinter=True)
            if net is not None:
                s["netWeight"] = max(0, net)
        elif spool_slot(s) in taken:
            s = dict(s, inPrinter=False)
        placed.append(s)
    printers = {dev: dict(p, _slots=note.get(dev) or {}) for dev, p in printers.items()}
    return _orig_build_printers_view(printers, catalog, placed, device_names, selected, soft_match, now)


def build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match=True,
                    spools_by_slot=None, spools_by_type=None):
    known = (printer.get("_slots") or {}).get("%s:%s" % (unit_id, tray.get("id", "0")))
    if known and not known.get("library_id"):
        soft_match = False      # SpoolEase knows this spool and it is not linked: no guessing
    return _orig_build_tray_view(tray, unit_id, printer, catalog, spools_by_rfid, spools_by_soft, soft_match,
                                 spools_by_slot, spools_by_type)


'''


def patch(text):
    text = text.replace("\r\n", "\n")
    if "Added by patch_filament_manager.py" in text:
        raise SystemExit("This file is already patched.")
    if text.count(MARK) != 1 or any(text.count(x) != 1 for x in NEEDED):
        raise SystemExit("This version of the plugin is laid out differently; not patching it. "
                         "The patch is made for Bambu Filament Manager 0.3.2.")
    text, n = re.subn(r'(?m)^# name = "Bambu Filament Manager"$', '# name = "Bambu Filament Manager (AMS match)"', text)
    if n != 1:
        raise SystemExit("Unexpected plugin header; not patching it.")
    return text.replace(MARK, SHIM + MARK)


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

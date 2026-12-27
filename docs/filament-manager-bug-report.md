# AMS slots without RFID never match library spools on OrcaSlicer 2.5.4 (OF… vs GF… filament IDs)

**Fixed in Bambu Filament Manager 0.3.2.** Kept for reference.

**Versions:** Bambu Filament Manager 0.3.0 (plugin header), OrcaSlicer 2.5.4, Windows 11, Bambu X2D
with AMS 2 Pro and AMS HT

## Problem

Slots holding spools without a readable RFID tag aren't matched to the library, even when a spool
with the same filament and color is there. The cards also show only the generic type ("PLA")
instead of the product name.

## Cause

OrcaSlicer now translates Bambu's filament IDs to its own before the plugin sees them, while Bambu's
cloud library and catalog use Bambu's IDs. For example:

| Filament | `tray_info_idx` from Orca | `filamentId` in the cloud |
|---|---|---|
| Bambu PLA Basic | `OFoiVqVM` | `GFA00` |
| SUNLU PLA+ 2.0 | `OFHmPYRy` | `GFSNL04` |

`build_printers_view()` / `build_tray_view()` compare `(filamentId, color)` as they are, and
`catalog_lookup()` has the same problem.

## To reproduce

1. Load a spool without RFID and set its filament and color on the slot.
2. Add a library spool with the same filament (Bambu's `GF…` ID) and color.
3. Open Filament Manager. The slot shows no match.

With my AMS data and a test library, 0 of 5 loaded slots matched. After converting the IDs, all 5 did.

## Suggested fix

Convert to Bambu's IDs before comparing. OrcaSlicer ships the mapping in
`resources/printers/bambu_filament_ids.json`:

```python
ORCA_TO_BAMBU = {orca_id: row["bambu_id"] for orca_id, row in data["filaments"].items()}

def bambu_id(fid):
    return ORCA_TO_BAMBU.get(fid, fid)
```

Places that need it:

- `tray_info_idx` in `build_tray_view()`
- both sides of the soft-match key in `build_printers_view()`
- `catalog_lookup()`
- `filament_id` in `parse_slice_gcode()`, since one G-code file can contain both kinds
- `build_create_from_tray()`. From reading the code (not tested), "Add" on a slot would otherwise
  save an `OF…` ID to the Bambu cloud.

## Two smaller things

- A matched slot without RFID still says "remaining unknown". It could use the library's
  `netWeight / totalNetWeight`.
- Two spools with the same filament and color both match the first library entry, so both slots show
  the same weight. Marking the match as ambiguous would help.

I have this working in a local copy and am happy to share the changes.

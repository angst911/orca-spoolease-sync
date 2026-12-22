# SpoolEase Sync for OrcaSlicer

An OrcaSlicer 2.5 plugin that copies opened spools and their remaining weight from a
[SpoolEase](https://www.spoolease.io) console into the Bambu cloud filament library, where the
Bambu Filament Manager plugin shows them. It also checks after slicing that the loaded spools
hold enough filament.

Unofficial; not affiliated with SpoolEase, Bambu Lab or OrcaSlicer.

## Parts

- **SpoolEase** is a tab listing your opened spools and what would change in the library. Nothing is
  added or linked until you press *Apply ticked*.
- **SpoolEase sync** holds the settings. Running it syncs weights right away.
- **SpoolEase check** runs after each slice, compares the grams needed with what the console says is
  in each slot, and shows a notification. It never blocks a slice or a print.

## How weights stay in step

- What is left is the last weighing minus the empty spool and the filament printed since, the same
  sum the console shows.
- While OrcaSlicer is open, loaded spools are looked at every minute and linked spools are fully
  compared every 10 minutes. During a print a change of 5 g is sent; the rest follows when it settles.
- SpoolEase wins: a weight edited by hand in the library is overwritten.
- Each spool is tracked by its SpoolEase number and the id of its library entry. A filament ID names
  a product, not a spool, so it is only used to find and double-check matches.
- When several opened spools look like the same library entry, the tab suggests the closest weights
  and lets you pick the entry for each.

## Requirements

- OrcaSlicer 2.5 (used with 2.5.4 on Windows), signed in to a Bambu account through the Open Bambu
  Networking plugin
- The Bambu Filament Manager plugin, to see the library
- A SpoolEase console with an API token, reachable over HTTPS with a certificate your computer
  trusts. The console's own self-signed certificate is not accepted; a reverse proxy works.

## Install

1. In OrcaSlicer's Plugins window, choose *Install local plugin* and pick `spoolease_sync.py`.
2. In the plugin's *Config* tab, under *SpoolEase sync*, enter the SpoolEase API address and token, then save.
3. Open the *SpoolEase* tab. OrcaSlicer asks to allow access to your console's address the first
   time; allow it, then press *Sync now*. With many plugin tabs it may be under the small arrow at
   the end of the tab bar.
4. For the check, select *SpoolEase check* under Process settings > Others > Slicing Pipeline Plugin.

## Matching AMS slots in Bambu Filament Manager

OrcaSlicer 2.5 reports its own filament IDs for AMS slots (`OF...`) while Bambu's library stores
Bambu's (`GF...`). Bambu Filament Manager 0.3.0 compares them as they are, so slots without a Bambu
RFID tag never match a library spool. This makes a corrected copy of your installed version:

```
python patch_filament_manager.py
```

Install the resulting `filament_manager_ams_match.py` as a local plugin and turn the original off,
so that only one of them is active. While SpoolEase Sync is running, the copy also uses the
console's slot list, which tells apart spools of the same product and color. The copy does not
update itself. The original has no license, so please do not redistribute the copy.

## Good to know

- The console is only read. Library spools are never deleted.
- Bambu-branded spools are listed but not ticked, because Filament Manager can add tagged ones itself.
- Sealed stock is left out.
- OrcaSlicer stores the API token unencrypted in its plugin settings.
- The plugin reads the Bambu login saved in `obn.auth.json` and sends it only to Bambu's API.
- It relies on Bambu's unofficial library API and SpoolEase's internal API and backup format. Either
  can change without notice. If the backup format is not recognized, the sync stops with an error.

## Development

```
python test_spoolease_sync.py
```

The tests are offline and use a stand-in for the Bambu cloud. Optional arguments (a store backup, a
slots reply and a sliced G-code file, in that order) also print what the plugin makes of real data.

`build_map.py` refreshes the filament ID table from an installed OrcaSlicer:

```
python build_map.py "<OrcaSlicer>/resources/printers/bambu_filament_ids.json" spoolease_sync.py
```

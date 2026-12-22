# SpoolEase Sync for OrcaSlicer

An OrcaSlicer 2.5 plugin that copies opened spools and their remaining weight from a
[SpoolEase](https://www.spoolease.io) console into the Bambu cloud filament library, where the
Bambu Filament Manager plugin shows them. It also checks after slicing that the loaded spools
hold enough filament.

Unofficial; not affiliated with SpoolEase, Bambu Lab or OrcaSlicer.

## Parts

- **SpoolEase sync** opens a window listing what would change in the library. Nothing is added or
  linked until you press *Apply ticked*. Linked spools then get weight-only updates about every
  10 minutes while OrcaSlicer is open, once the weight has changed by at least 5 g.
- **SpoolEase check** runs after each slice, compares the grams needed with what the console says is
  in each slot, and shows a notification. It never blocks a slice or a print.

## Requirements

- OrcaSlicer 2.5 (used with 2.5.4 on Windows), signed in to a Bambu account through the Open Bambu
  Networking plugin
- The Bambu Filament Manager plugin, to see the library
- A SpoolEase console with an API token, reachable over HTTPS with a certificate your computer
  trusts. The console's own self-signed certificate is not accepted; a reverse proxy works.

## Install

1. In OrcaSlicer's Plugins window, choose *Install local plugin* and pick `spoolease_sync.py`.
2. In the plugin's *Config* tab, enter the SpoolEase API address and token, then save.
3. Use the run icon on the *SpoolEase sync* row. OrcaSlicer asks to allow access to your console's
   address the first time; allow it, then press *Refresh*.
4. For the check, select *SpoolEase check* under Process settings > Others > Slicing Pipeline Plugin.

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

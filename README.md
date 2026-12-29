# SpoolEase Sync for OrcaSlicer

An OrcaSlicer 2.5 plugin that keeps your Bambu cloud filament library in step with a
[SpoolEase](https://www.spoolease.io) console, including third-party filament. After slicing, it can
also check that the loaded spools hold enough filament, and set each slot's K value (pressure advance)
[from SpoolEase](#optional-k-values-after-slicing).

Unofficial; not affiliated with SpoolEase, Bambu Lab or OrcaSlicer.

![The SpoolEase tab, listing opened spools with their weight and what would change](docs/spoolease-tab.png)

*The SpoolEase tab, shown here with sample data.*

## How it works

```
SpoolEase console  --->  SpoolEase Sync  --->  Bambu cloud library  --->  Bambu Filament Manager
 (weights, slots)        (this plugin)         (one entry per spool)      (shows the library in Orca)
```

SpoolEase knows what each spool weighs and how much has been printed since. This plugin reads that
and updates the matching entries in your Bambu cloud library. The separate Bambu Filament Manager
plugin then shows them in OrcaSlicer.

The plugin has three parts:

| Part | What it does |
|---|---|
| **SpoolEase** (tab) | Lists your opened spools and what would change. This is where you add or link spools. |
| **SpoolEase sync** | Holds the settings. Running it syncs weights right away. |
| **SpoolEase check** | Optional. After each slice, compares the grams needed with what is loaded and shows a notification. It never blocks a slice or a print. |

**Linking.** Each SpoolEase spool is linked to one library entry. New links and new entries are made
only when you press *Apply ticked*, with one exception: an entry whose note says `SpoolEase #12` is
linked to spool 12 automatically. The plugin writes that note on entries it adds, so it can find them
again.

**Weights.** What is left is the last weighing, minus the empty spool, minus the filament printed
since. That is the same sum the console shows. SpoolEase wins: a weight you edit by hand on a linked
library entry is overwritten.

**Look-alikes.** A filament ID names a product, not a spool, so two gray PLA Basic spools share one.
When several spools look the same, the tab suggests the closest weights and lets you pick.

## Requirements

- OrcaSlicer 2.5. Used with 2.5.5 on Windows; other systems are untested.
- The Open Bambu Networking plugin, signed in to your Bambu account
- The Bambu Filament Manager plugin, to see the library. Use 0.3.2 or later.
- A SpoolEase console reachable over HTTPS. The console's own certificate is self-signed, so either put
  it behind a reverse proxy with a trusted certificate, or turn on
  [*Accept any certificate from SpoolEase*](#self-signed-certificates).

## Install

1. Download `spoolease_sync.py` from this page: open the file, then use *Download raw file*.
2. In SpoolEase, create an API token: gear icon, *API* tab.
3. In OrcaSlicer's Plugins window, choose *Install local plugin* and pick the file. Turn it on and
   allow what it asks for: access to `api.bambulab.com` and running in the background. After an update it
   also lists the console and printer addresses you entered, because OrcaSlicer forgets permissions at
   every install. If you say no, OrcaSlicer does not load the plugin.
4. In the plugin's *Config* tab, under *SpoolEase sync*, enter the SpoolEase API address
   (`https://...`) and the token, then save. If you connect straight to the console, see
   [Self-signed certificates](#self-signed-certificates).
5. Open the *SpoolEase* tab. OrcaSlicer asks to allow access to your console's address, and to your
   printer's if you entered it; allow it, then press *Sync now*. With many plugin tabs, it may be under
   the small arrow at the end of the tab bar.
6. Check the list, tick the spools you want, and press *Apply ticked*. Bambu-branded spools start
   unticked, because Filament Manager can add tagged ones itself.
7. For the filament check, select *SpoolEase check* under Process settings > Others > Slicing
   Pipeline Plugin.

If you own several spools of the same filament and color, see
[the Filament Manager patch](#optional-filament-manager-patch).

**Update:** install the new file the same way. If OrcaSlicer reports "Access is denied", try again.

**Remove:** remove it in the Plugins window. Entries already in your Bambu library stay there. The
plugin's data folder (see below) may be left behind and can be deleted.

### Self-signed certificates

By default the plugin connects only if your computer trusts the console's certificate. If yours is
self-signed, the tab says "The certificate of SpoolEase ... is not trusted". You can:

- put the console behind a reverse proxy with a trusted certificate, or add its certificate to your
  computer's trust store (safest), or
- turn on *Accept any certificate from SpoolEase* in the *Config* tab.

That option is less safe. The connection is still encrypted, but the plugin can no longer tell whether
it is really talking to your console, so another device on the network could pose as it and read your
API token. Use it only on a network you trust. It never applies to Bambu's cloud, whose certificate is
always checked.

## What runs in the background

One background thread starts when OrcaSlicer loads the plugin and stops when OrcaSlicer closes or the
plugin is turned off. Nothing runs outside OrcaSlicer. Without an address and token it does nothing.

| When | What it does | Contacts |
|---|---|---|
| About 15 seconds after start, then every 10 minutes | Full sync: reads all spools and the library, then updates the weights of linked spools | SpoolEase, Bambu cloud |
| Every minute | Reads the loaded slots. If a linked spool changed by 5 g or more, or by less and then settled, it does a full sync | SpoolEase |
| After a failed sync | Tries again after 2 minutes. One notification after three failures in a row | SpoolEase, Bambu cloud |
| When you open the tab | Full sync | SpoolEase, Bambu cloud |
| After a slice, if *SpoolEase check* is selected | Compares the slice with the loaded spools | SpoolEase |
| When you press *Set K on printer* | Checks the slots, then sets their K values | SpoolEase, your printer |

Turning off *Keep linked spools' weights up to date in the background* stops the automatic weight
changes, but the plugin still reads from both on the same schedule. To stop everything, turn the
plugin off.

## Your data

- **SpoolEase** is only read. A full sync downloads the console's whole store backup, because that is
  where the spool list is. Only the spool table and the K values in it are used, and the backup is not saved.
- **Bambu cloud** gets the product, color, weight and SpoolEase number of spools you add, and the
  weight of spools you link. Library entries are never deleted.
- **Your Bambu login** is read from OrcaSlicer's `obn.auth.json` and sent only to Bambu's API.
- **Your SpoolEase token** is stored unencrypted in OrcaSlicer's plugin settings and sent only to the
  address you entered.
- **Your printer** is only contacted when you press *Set K on printer*. Its access code is stored
  unencrypted in the plugin settings and sent only to the address you entered, after the printer proves its
  serial number with its Bambu certificate.
- **Three small files** are kept in `orca_plugins/plugin_data/spoolease_sync` in OrcaSlicer's data
  folder (`%APPDATA%\OrcaSlicer` on Windows): `links.json` (which spool is linked to which entry),
  `slots.json` (what is in each slot, for the patch below) and `hosts.json` (the console and printer
  addresses, to ask for permission after an update).

## Optional: Filament Manager patch

### Do you need it?

Only if you load spools **without a readable Bambu RFID tag** and own **several of the same filament and
color**. Filament Manager 0.3.2 matches such slots by filament and color, so between look-alikes it can
only guess. The slot then says "1 of 3 alike" and may show the wrong spool's weight, and its check after
slicing uses that weight too.

Syncing the library works without the patch, and *SpoolEase check* always uses the right spool.

If slots don't match your library at all, or show only "PLA", update Filament Manager first. Versions
before 0.3.2 had a bug with OrcaSlicer 2.5.4's filament IDs
([details](docs/filament-manager-bug-report.md)).

### How it works

SpoolEase Sync knows from the console which spool is in which slot, and writes that to `slots.json`
every minute. The patch makes a copy of Filament Manager that reads this file:

- A slot with a linked spool shows that spool and its current weight.
- A slot with a spool that isn't linked shows "Not in library" instead of a guess.
- If the file is missing or more than 15 minutes old, or the printer reports another material in the
  slot, the copy works like the original.

This only changes what is shown. The patch sends nothing to Bambu's cloud.

### Install it

You need [Python 3](https://www.python.org/downloads/) on your computer; it was tested with 3.12.

1. On this page, choose *Code > Download ZIP* and unzip it. `patch_filament_manager.py` and
   `spoolease_sync.py` must stay in the same folder.
2. Open a terminal in that folder and run:

   ```
   python patch_filament_manager.py
   ```

   It finds the Filament Manager you installed from OrcaSlicer's plugin catalog, only reads it, and
   writes `filament_manager_ams_match.py` beside the script.
3. In OrcaSlicer's Plugins window, turn **off** the original Bambu Filament Manager, so that only one
   is active.
4. Choose *Install local plugin*, pick `filament_manager_ams_match.py`, and turn it on. It is listed as
   *Bambu Filament Manager (AMS match)*.

**If it says "Found 0 installed copies"** (or more than one), give the path yourself. This is also
needed on macOS and Linux. The installed file is under `orca_plugins` in OrcaSlicer's data folder:

```
python patch_filament_manager.py "path/to/the/installed/plugin.py"
```

**If it says the plugin is laid out differently,** your version isn't supported and nothing is written.
The patch is made for 0.3.2.

### Update or undo it

The copy does not update itself. After a Filament Manager update, run the script again and install the
new copy.

To undo it, turn the copy off or remove it, and turn the original back on. The original is never
changed.

Bambu Filament Manager has no license, so please don't share the patched copy.

## Optional: K values after slicing

With a filament track switch installed, SpoolEase 0.8 sets a slot's filament but not its K value
(pressure advance), because the slot could feed either nozzle. The slot then keeps the K of the
spool that was there before.

Turn on **After slicing, show which K value each slot should have** in the settings. After each slice,
the **SpoolEase** tab lists the slots that match the sliced filaments, the nozzle the slice uses, the K
profile each slot holds now, and the one saved on its spool in SpoolEase.

If a slot needs a different K, a small window opens with the change. Press **Set K on printer** there or in
the tab to apply it. Nothing is sent until you do. The window does not open during a print, or twice in a
row for the same change; you get a notification instead. You can turn the window off in the settings.

- **Needs the printer's IP address and LAN access code** in the settings, and a printer that accepts
  commands over the local network. On recent firmware that usually means LAN Only mode with Developer Mode
  on. Only one printer is supported.
- **Checks first.** It sends nothing during a print, or to a slot if its spool, filament or the
  printer's K profiles changed since the slice. Afterwards it reads the slots back.
- **Press it for the plate you are about to print.** Slicing another plate for the other nozzle can change
  which K a slot needs.
- **A spool without a saved K** keeps the slot's profile if it is for the same filament and nozzle.
  Otherwise the slot goes back to the printer's default.
- **Needs the *SpoolEase check* step** in every process preset you slice with: **Others > Slicing Pipeline
  Plugin**, then save the preset. OrcaSlicer only lets a plugin read a slice through that step. The tab says
  so if a slice ran without it.
- **Needs Preferences > Log Level** set to *debug*, because the plugin reads the printer's slots and K
  profiles from OrcaSlicer's log. If it says the profiles are missing, open an
  AMS slot's settings once.
- **One K per slot.** If a plate uses the same filament on both nozzles, no single K fits, and it says so.

## Good to know

- Filament Manager has its own check after slicing, so you may see two notifications. The one from this
  plugin starts with "SpoolEase:" and names the spool numbers.
- For spools with a Bambu RFID tag, Filament Manager's *Auto-update remaining* writes the printer's own
  estimate to the library. Turn it off if you want SpoolEase's weights to stay.
- Sealed stock is left out.
- The plugin relies on Bambu's unofficial library API and SpoolEase's internal API and backup format.
  Either can change without notice. If the backup format is not recognized, the sync stops with an
  error.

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

## License

[GNU Affero General Public License v3.0](LICENSE). The filament ID table in `spoolease_sync.py` comes
from [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer), which uses the same license. Bambu
Filament Manager is a separate work and is not included or covered.

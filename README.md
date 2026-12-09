# Filament Tracker

Self-hosted filament inventory for Bambu Lab printers with an AMS:

- **[Spoolman](https://github.com/Donkie/Spoolman)** (your existing instance) holds the inventory:
  spools, filaments, vendors, locations, weights.
- **Tracker service** (`server/`) connects to the printer over LAN MQTT. It knows which spool sits in
  which AMS slot, moves spools between their storage location and the AMS in Spoolman, and books the
  grams of every print onto the right spool.
- **Tag library and writer**: keeps your Bambu tag dumps and writes them to magic tags with the
  Android companion app (`android/`), which shows the same web UI plus native NFC.

```
 phone (Android app = web UI + NFC)  ──►  tracker :7913  ──►  Spoolman (your server)
                                              │
                                              └── MQTT 8883 / FTPS 990 ──► Bambu printer
```

## Setup

```bash
cp config.example.yaml config.yaml   # then fill in spoolman_url + printer IP, serial, access code
docker compose up -d --build
```

The web UI is at `http://<server>:7913`. You need a running Spoolman. If you don't have one yet:
`docker run -d -p 7912:8000 -v spoolman-data:/home/app/.local/share/spoolman ghcr.io/donkie/spoolman:latest`.
On first start the tracker adds four custom fields to Spoolman: *Tag UID*, *Tag dump* and
*Home location* on spools, and *Bambu filament ID* on filaments.

The printer values are on its screen: IP and access code under *Settings → Network*, serial under
*Settings → Device*. You don't need LAN-only mode.

### Android app

```bash
./android/build-apk.sh        # builds inside Docker, no Android SDK needed
```

This writes `dist/filament-tracker.apk`. The web UI serves it at `http://<server>:7913/app.apk`, so you
can open that address on the phone and install it from there. You also need to allow installing apps
from unknown sources. Alternatively, with USB debugging on:

```bash
adb install -r dist/filament-tracker.apk
```

All builds are signed with the key in `android/keystore/` (created on the first build, ignored by
git), so a new APK installs over the old one as an update. If that folder is lost, the next APK gets
a new key, and you have to uninstall the old app once before installing it.

On first start the app asks for the server address (`http://<server>:7913`). The ⚙ button in the
header changes it later.

**Phone requirements:** writing MIFARE Classic needs an **NXP NFC chip**. Many Samsung phones have
one, while Pixels and some others don't. The Tags tab tells you whether your phone can write.

## Using it

### AMS tab
Shows each slot with the spool assigned to it. When a spool goes into the AMS:

| What the AMS reads | What happens |
|---|---|
| Tag linked to exactly one spool | Assigned automatically |
| Genuine Bambu tag not seen before | Spool is **created in Spoolman** (vendor *Bambu Lab*) and assigned. You can turn this off with `auto_create_bambu_spools` |
| Copied tag (UID matches a dump in your library) but no spool linked | Asks which spool it is. Your answer links the tag to that spool, so it's automatic next time |
| Same tag on several spools | Picks the one that isn't loaded elsewhere, or asks |
| No tag | Asks which spool it is, suggesting spools with the same material and similar color |

A loaded spool gets the location `"<printer> A1"` etc. in Spoolman. When it's taken out, it goes back
to its previous location, which is remembered in the *Home location* field.

### Printer tab
Everything the printer reports over MQTT, refreshed every 3 seconds:
- **Print job:** stage, layers, remaining time and ETA, speed level, plate, which AMS slot each filament comes from, error and HMS codes.
- **Temperatures:** each nozzle, bed and chamber.
- **Fans and nozzles:** fan speeds; nozzle type, diameter, wear and loaded slot.
- **AMS units:** humidity, temperature and dryer state, plus each slot's material, remaining % and print/drying temperatures.
- **Camera and AI detection** settings and storage.
- **System:** Wi-Fi, IP address, lights, SD card and updates.
- **Firmware** versions of every module.

**All data** at the bottom is a searchable tree of every raw field, including ones the cards don't decode.

### Usage tracking
When a print finishes (or fails or is cancelled), the tracker downloads the `.3mf` from the printer over
FTPS and reads the exact grams per filament from `slice_info.config`. It matches each filament to the
slot(s) that fed it during the print, using type, color and Bambu filament ID. Failed prints are
scaled by their progress %. If the download fails, it falls back to the AMS *remaining %* (Bambu tags
only). Every print appears on the **History** tab.

**The printer needs a microSD card for exact usage.** Without one, the printer doesn't keep a copy of the print
file, so the tracker can only use the AMS remaining %. That only changes in 1 % steps (about 10 g on a 1 kg spool),
so small prints show no usage. When a print couldn't be measured, History says why, and **Enter usage** lets you
book the grams by hand (Bambu Studio shows them per filament in the slice preview).

### Adding spools
**Spools → + New spool**:
1. Pick the filament: one already in your Spoolman, or any 1.75 mm filament from SpoolmanDB (the community
   database Spoolman ships with, ~8,000 filaments). A SpoolmanDB filament and its maker are only added to your
   Spoolman when you create the spool. You can filter by vendor (the choice is remembered) and search. Search
   tolerates typos and accents: "anycubik mate blak" finds ANYCUBIC Matte Black, "trcek" finds Trček.
2. The app suggests the closest Bambu tag variant to write. It matches by material, by finish words in the
   name (matte, silk, wood, CF, high speed…) and by colour, using both the colour words in the name and the hex.
   Take the suggestion, search all tags with **Other tag…**, or pick **No tag**.
3. Set the size, how full it is and the location. In the Android app, both tags are then written right away.

After that, the printer recognises the spool by its tags and usage is tracked automatically. If a filament isn't
in Spoolman yet, use **Start from a Bambu tag**: the spool is added as that Bambu Lab filament.

**AMS → Sync from AMS** sets loaded spools' remaining weight from the AMS's remaining % estimate. It's a
rough guess, but useful for spools that were already partly used. You see before → after and tick which to apply.

### Spools you don't know the amount of
Open a spool → **Update how much is left**. You can:
- weigh the whole spool and enter the empty spool weight (most accurate; the empty weight is remembered on the spool)
- use the AMS reading, if the spool is loaded with a Bambu tag
- pick a rough guess (full, ¾, ½, ¼, nearly empty)
- type the exact grams left

### Tags tab: writing magic tags
1. On first start the tracker downloads the community
   [Bambu-Lab-RFID-Library](https://github.com/queengooborg/Bambu-Lab-RFID-Library) (about 9,600 real
   tag dumps, 160 MB on disk) into `dumps/bambu-library/`. **Update** on the Tags tab pulls new dumps.
   Dumps are listed by type and color name (e.g. "PLA Matte · Ivory White") and can be searched or
   filtered by material. You can also add your own: upload them in the UI or copy them into `dumps/`
   (Proxmark3 `.bin` / `.json` / `.eml`, MCT `.mct`, Flipper `.nfc`). Set `dump_library_url: ""` in
   `config.yaml` to turn the library off.
2. Dumps are grouped by filament variant (material, type and color, e.g. "PLA Matte · Ash Gray, 172
   dumps"). Open a spool, tap **Write a tag for this spool**, and pick the variant the tag should
   show. Variants with the spool's material and the closest color are listed first. You can also open
   a variant on the Tags tab and tap **Write next tag**.
   - **Rotation:** the app picks the next dump of that variant for you. It prefers dumps that are on
     no spool and have never been written, then the least recently written one. Every tag you write
     is remembered in `data/tracker/state.json`, so the next tag gets a different UID. **Use
     another** skips to the next candidate.
3. Hold a blank **Gen2 / CUID** tag to the phone, then tap it again to verify. The spool gets the
   tag's UID, so the AMS recognises it from then on.

Things to know:

- **Bambu tags are signed.** You can only clone real dumps, not make tags with your own data. The AMS
  shows whatever material/color the dump contains.
- **Each spool gets two tags**, one per side, so the AMS reads it whichever way round it sits. The
  two tags of a real Bambu spool have different UIDs but the same *tray UUID* (block 9). The tracker
  recognises spools by that ID, so either side works. After the first tag the app offers the
  second: the partner dump (other tag of the same real spool) when the library has it, otherwise the
  same dump again. About 2,000 library dumps come as complete pairs, and rotation prefers those.
- **Tags can be reused.** Bambu's access bits (`87 87 87`) lock the data and keys, but key B may
  still change the access bits. When you write over a tag this app wrote before, the app fetches
  its old keys from the server, sets the access bits to `7F 07 88` (keys writable with key B),
  resets the sector to factory keys, and writes the new dump. Keys are only served for tags this
  app wrote, so a genuine Bambu tag is never unlocked by accident. If block 0 then refuses the new
  UID, sector 0 is locked again as it was.
- **Gen1a tags can't be written from Android.** They need special unlock commands. Use a Proxmark or
  Flipper for those, or download the `.bin`.
- **Use one dump per spool when you can.** Two spools with the same dump (or with the two halves
  of one pair) look identical to the AMS, so the app would have to ask which spool is loaded.
  Rotation takes care of this.
- The writer writes block 0 (UID) first. A tag that isn't magic fails at that step, before anything
  is written, and an interrupted write resumes when you tap again.

Without the app you can still download any dump as `.mct` / `.bin` for MIFARE Classic Tool.

## Tag holder for any spool
[`hardware/tag-holder`](hardware/tag-holder) has printable holders for the tags. The universal one has spring arms,
so one print fits spools with a 50–82 mm centre hole and puts the tag where the AMS reads it. Check the tag position
notes there before printing a batch.

## Builds (GitHub Actions)

Every push to `main` runs [`.github/workflows/build.yml`](.github/workflows/build.yml):

1. **test**: unit tests plus the integration test against a real Spoolman (service container).
2. **apk**: builds the Android app. The version code is the run number, so each build installs as an
   update.
3. **image**: builds the server image with that APK inside and pushes it to
   `ghcr.io/unknownhero99/filament-tracker` (`latest`, `sha-…`, and `X.Y.Z` for `vX.Y.Z` tags).
4. **release** (tags `v*` only): a GitHub release with the APK attached.

The APK must always be signed with the same key, or it won't install over the app on your phone.
Add the key once as a repository secret named **`ANDROID_KEYSTORE_B64`** (Settings → Secrets and
variables → Actions), containing the base64 of `android/keystore/debug.keystore`:

```bash
base64 -w0 android/keystore/debug.keystore
```

Without the secret, CI still builds, but with a throwaway key and a warning.

## Deploying to TrueNAS (Arcane + BunkerWeb)

`deploy/` holds the Arcane project as it runs on the server: Spoolman and the tracker in one project
(`spoolman`), with the tracker using the published image, so nothing is built on the server:

- `compose.yaml`: the joint project. The tracker reaches Spoolman as `http://spoolman:8000` and keeps
  its data in `/mnt/Apps/filament-tracker/{dumps,data}`.
- `.env.example`: the printer settings, entered in the project's `.env` in Arcane.
- `bunkerweb-site.env`: the `filament.bajta.net` site, modelled on `spoolman.bajta.net`.

1. Optional: create the dataset **Apps/filament-tracker** in TrueNAS, so the data gets snapshots.
   Docker creates the folders otherwise.
2. In Arcane, put `compose.yaml` into the **spoolman** project and fill the project's `.env` with
   your printer's IP, serial number and access code.
3. Deploy it. To update later, redeploy, which pulls `latest`.
4. Add `filament.bajta.net` to BunkerWeb's sites and regenerate.
5. On the phone, set the app's server (⚙) to `https://filament.bajta.net`.

To move written-tag records from another instance, `GET /api/written` there and `POST` the result
to `/api/written/import` on the new one.

Only run one tracker per printer. Two trackers would both book every print's usage on Spoolman.

## Configuration

See [`config.example.yaml`](config.example.yaml). Several printers are supported. Data:

- Inventory: your Spoolman instance
- Slot assignments and print history: `data/tracker/state.json`
- Tag dumps: `dumps/`

## Development

```bash
cd server
pip install -r requirements.txt pytest
pytest                                   # unit tests
docker run -d --rm --name spoolman-test -p 17912:8000 ghcr.io/donkie/spoolman:latest
SPOOLMAN_TEST_URL=http://localhost:17912 pytest   # + integration test against a real Spoolman
```

The web UI is plain HTML/JS in `server/app/static/` with no build step. In the Android app it talks to
the `window.AndroidNfc` bridge (`writeTag`, `verifyTag`, `scanTag`, `cancel`), and results come back
through `window.nfcEvent(...)`.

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

### Usage tracking
When a print finishes (or fails or is cancelled), the tracker downloads the `.3mf` from the printer over
FTPS and reads the exact grams per filament from `slice_info.config`. It matches each filament to the
slot(s) that fed it during the print, using type, color and Bambu filament ID. Failed prints are
scaled by their progress %. If the download fails, it falls back to the AMS *remaining %* (Bambu tags
only). Every print appears on the **History** tab.

### Tags tab: writing magic tags
1. On first start the tracker downloads the community
   [Bambu-Lab-RFID-Library](https://github.com/queengooborg/Bambu-Lab-RFID-Library) (about 9,600 real
   tag dumps, 160 MB on disk) into `dumps/bambu-library/`. **Update** on the Tags tab pulls new dumps.
   Dumps are listed by type and color name (e.g. "PLA Matte · Ivory White") and can be searched or
   filtered by material. You can also add your own: upload them in the UI or copy them into `dumps/`
   (Proxmark3 `.bin` / `.json` / `.eml`, MCT `.mct`, Flipper `.nfc`). Set `dump_library_url: ""` in
   `config.yaml` to turn the library off.
2. Open a spool, tap **Write a tag for this spool**, and pick a dump. Dumps with the matching material
   that aren't used yet are listed first. You can also start from a dump on the Tags tab.
3. Hold a blank **Gen2 / CUID** tag to the phone, then tap it again to verify. The spool gets the
   tag's UID, so the AMS recognises it from then on.

Things to know:

- **Bambu tags are signed.** You can only clone real dumps, not make tags with your own data. The AMS
  shows whatever material/color the dump contains.
- **Writing is permanent.** Bambu's sector trailers make every sector read-only, so a written tag
  can't be rewritten with another dump.
- **Gen1a tags can't be written from Android.** They need special unlock commands. Use a Proxmark or
  Flipper for those, or download the `.bin`.
- **Use one dump per spool when you can.** Two spools with the same dump have the same UID, and the
  AMS can't tell them apart. The app still works but has to ask you which spool is loaded.
- The writer writes block 0 (UID) first. A tag that isn't magic fails at that step, before anything
  is written, and an interrupted write resumes when you tap again.

Without the app you can still download any dump as `.mct` / `.bin` for MIFARE Classic Tool.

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

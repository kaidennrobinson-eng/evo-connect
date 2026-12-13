# Evo Connect v0.1

Independent, unofficial TI-84 Evo desktop utility for Linux Mint / Ubuntu.
Built on the original, unchanged `evo_cli_v7.py` (bundled). The GUI uses
Tkinter, the Python standard library, and Pillow. USB access uses PyUSB/libusb.

## Install and run

Extract the ZIP into a directory of your choice. From that directory:

```sh
sudo apt update
sudo apt install python3-tk python3-usb python3-pil python3-pil.imagetk libusb-1.0-0
python3 evo_connect.py
```

If you use a custom Python environment, use `/usr/bin/python3 evo_connect.py`
so the apt-installed modules are visible. Do not run the GUI as root.

### USB permissions (only if normal user access fails)

The optional `99-ti84-evo.rules` grants access to the specific USB device
0451:E018 via the active local desktop session (uaccess) and plugdev group.
The rule does not change calculator firmware. On a personal Linux machine,
with permission from its administrator:

```sh
sudo install -m 644 99-ti84-evo.rules /etc/udev/rules.d/99-ti84-evo.rules
sudo udevadm control --reload-rules
```

Unplug/replug the calculator and close other calculator-link applications.
If necessary check `id` and `getent group plugdev`; a machine administrator
can add the user to plugdev and have them log out and back in. To remove
the rule, remove the installed file and reload rules, then replug.

## Usage

- **Refresh device:** manually read the variable directory; filter by name/type.
- **Device info:** read attributes into the protocol console.
- **Download CBOR:** retain the raw validated envelope in a fresh subdirectory
  of the selected local folder. Unknown or malformed responses preserve the
  v7 diagnostic files in that subdirectory.
- **Open selected:** download and open type-15 Python source or preview a
  supported type-5 image. Other variables are raw CBOR only. Temporary files
  from preview are removed when the application closes; use Download CBOR
  for permanent copies, including diagnostics.
- **Capture screen:** acquire one 320x240 screenshot; use Save PNG to export.
- **Open local file:** open `.py`, `.cbor`, or `.png` without a calculator.
  You can also launch with `python3 evo_connect.py --open Image1.cbor`.
- **Python editor:** edit, syntax-highlight, save a new local file, or use
  Upload as new. Uploads require a new calculator name of 1–8 ASCII letters,
  nonempty ASCII source, and explicit confirmation. The CLI uses policy=0,
  checks directory collisions, and compares the returned internal Python
  record against the original. The source and raw readback are saved in a
  fresh evidence folder chosen by the user. If the operation fails after
  upload, the variable may already exist; inspect the directory before retrying.
- **Back up all:** creates a fresh folder and downloads each listed variable
  sequentially. `manifest.json` records each result, SHA-256 for validated
  downloads, and diagnostic filenames for failures. This is a variable
  backup, not a flash/firmware backup. No automatic restore is provided.
- **Protocol console:** shows commands and transaction debug output as each
  CLI command completes. Save log writes a local text file. Logs and backups
  may contain personal variable data; review before sharing.

Existing output files are not replaced by GUI export actions. The GUI runs
one USB task at a time in a worker thread. Each CLI subprocess has a 180 s
limit; if a transfer times out, reconnect and inspect state before retrying.

## Known limitations

- Live hardware testing of this GUI is still pending. Backend v7 has been
  tested on the calculator by the project owner. The GUI was tested offline
  under a virtual X display using the supplied captures and CBOR samples.
- Device detection/refresh is manual; screenshots are on demand, not streaming.
- Only the verified 160x105 RGB565 image record layout is supported.
- Python uploads are experimental and cannot overwrite an existing variable.
  Desktop Python syntax validation does not guarantee calculator compatibility.
- Opaque suffixes outside Python records are preserved in original CBOR and
  reported. WRCORE's malformed size metadata is not automatically corrected.
  A backup with a failed variable is not a complete verified backup.
- No firmware/flash access, deletion, TI-BASIC editing, image import, or
  automatic backup restore is included. No private dumps/captures or sample
  user programs are bundled.

## Offline checks

`python3 test_evo_connect.py` runs synthetic tests; with a graphical display,
`python3 test_evo_connect.py --gui` also exercises editor and preview widgets.
The CLI can verify your existing captures independently:

```sh
python3 evo_cli_v7.py verify ~/01_connect_reload.pcapng ~/03_send_to_computer.pcapng ~/04_send_to_calc.pcapng ~/k.pcapng ~/screenshot_02.pcapng
```

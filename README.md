# GTA SA TXD Replacer

A desktop utility for **GTA San Andreas** texture workflows. The application currently includes a Persian interface and an English interface that can be selected from the language dropdown in the top-right corner.

## Features

- Batch replacement of textures in multiple TXD files using matching PNG images.
- Safe replacement workflow designed to preserve destination texture properties, including the Native header, dimensions, DXT format, and mipmap count.
- PNG to TXD conversion for a single image or batches of images.
- Automatic DXT selection: DXT1 for images without alpha and DXT5 for images with alpha.
- Optional mipmap generation and selectable maximum output resolution.
- Optional `.bak` backups during batch replacement.
- Parallel processing for independent files.
- Dark interface with a live progress bar and operation log.
- Persian and English UI language selection.

## Requirements

- Windows (the included build script targets Windows)
- Python 3.10 or newer recommended
- Dependencies listed in `requirements.txt`

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

Run from source:

```bash
python main.py
```

## Build executable

Run `build_exe.bat` on Windows. The generated executable is placed in the `dist` directory.

## Project structure

- `main.py` — Tkinter desktop interface and application workflow
- `txd_engine.py` — TXD parsing, texture replacement, and PNG-to-TXD engine
- `requirements.txt` — Python dependencies
- `build_exe.bat` — Windows executable build script
- `icon.ico` — Application icon

## License

This project is distributed under the MIT License. See `LICENSE`.

## Disclaimer

This is an independent community tool and is not affiliated with or endorsed by Rockstar Games.

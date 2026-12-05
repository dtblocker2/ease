
# Ease

Ease is a desktop PDF reader that shows the full PDF (like a browser viewer) and reads it aloud in a natural, human-sounding voice using the Kokoro TTS model. It can also search a whole folder of PDFs for a word and open the results directly in the reader. Scanned pages are OCR'd automatically a few pages ahead of the reading position.

## Planned Next:

1. Combine these both into single application to reduce storage usage.
2. Add More reading models (online) to save memory.
3. Improve UI
4. Add more feature to Pdf Searcher e.g. sorting, indexing etc.
5. Prepare an installer file.

## What's new

- **Fast startup and fast PDF opening.** The speech model is no longer loaded when the app starts or when a PDF is opened. It loads only when you click **Load Model**.
- **Lazy loading of everything heavy.** Kokoro, onnxruntime and sounddevice load on **Load Model**. The OCR engine loads the first time a scanned page needs OCR.
- **Pages are checked on demand.** Opening a PDF no longer reads the text of every page, so large PDFs open instantly. Each page is checked (text or scanned) when you scroll to it, click on it or start reading it.
- **OCR works without the model.** You can click a word on a scanned page and get OCR before loading the speech model.
- **Better OCR retry.** A page whose OCR failed is retried correctly the next time you press Play or click it.
- **Password-protected PDFs** ask for the password, and OCR uses it too.
- **Model errors are clear.** Missing model files or load failures show a message, and you can retry from the same button.
- **Command line:** open a file directly with `pdf_ocr_reader.exe file.pdf [page]`.
- **Shortcut:** Ctrl+O opens a PDF.
- **Packaging:** can be built as a folder app and wrapped in a single installer (see [Building an installer](#building-an-installer)).

## Setup

1. Download both .exe files and keep them in the same folder.
2. Make a `models` folder in the same directory as the exe file.
3. Put the Kokoro files in the `models` folder:
   - ONNX model from [huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/onnx](https://huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/onnx), saved as `kokoro-v1.0.onnx`
   - Voices from [huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/voices](https://huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/voices), as `voices-v1.0.bin`

## Features

### Reading

- Full page display of every page (text, images, scans), with scrolling, zoom and fit-to-width
- Reads aloud with Kokoro (offline, ONNX) in natural human language, and highlights the sentence being read
- Voice and speed selection
- Choose the start and end of reading by clicking words, or by page range
- The speech model loads only when you ask for it (**Load Model**)

### OCR

- Automatic OCR of image-only (scanned) pages
- OCR runs 3 to 5 pages ahead of the reader so playback is not interrupted
- OCR output uses the same word/line boxes as text pages, so highlighting and click-to-mark work on both
- The OCR engine starts only when a scanned page is first needed

### Folder search

- Search for a word across all PDFs in a folder
- Linked to the PDF reader, so you can go from a search result straight into the reader and listen to it

### Navigation

- Mouse wheel to scroll
- Ctrl+wheel or Ctrl+Plus / Ctrl+Minus to zoom
- Ctrl+0 to fit width
- Ctrl+O to open a PDF
- PageUp / PageDown, Up / Down, Home / End

## Requirements

```
pip install pymupdf numpy sounddevice kokoro-onnx rapidocr onnxruntime
```

Place the Kokoro model files in a `models` folder next to `pdf_ocr_reader.py`:

- `models/kokoro-v1.0.onnx`
- `models/voices-v1.0.bin`

The first OCR run downloads the OCR models, so it needs internet once.

## Run

```
python pdf_ocr_reader.py
python pdf_ocr_reader.py "C:\path\to\file.pdf" 12
```

The optional arguments are the PDF to open and the page to start on.

## Usage

1. Click **Open PDF** (or press Ctrl+O). The PDF opens straight away, and you can scroll and zoom without loading the model.
2. When you want it read aloud, click **Load Model**. The first load takes a few seconds. The status bar shows "Model ready" when it is done, and **Play** is then enabled.
3. Optional: set where to read.
   - Left-click a word = start reading there
   - Right-click (or Shift+click) a word = stop reading there
   - Or use the "From page / to" boxes. "Clear marks" resets the marks.
4. Choose a voice and speed, then click **Play**. **Stop** ends playback.
5. "OCR ahead" (3 to 5) sets how many pages are OCR'd before they are read.

To find a word across many PDFs, use the folder search, pick a folder, enter the word, and open a result in the reader.

## How it works

- **Startup:** only tkinter and PyMuPDF are imported at launch. Everything heavy is imported when first needed.
- **Display:** PyMuPDF renders only the visible pages to images on a Tk canvas.
- **Text:** each page is checked the first time it is needed. Pages with a text layer use PyMuPDF word boxes. Pages with fewer than `MIN_TEXT_CHARS` (20) characters are treated as scans. PyMuPDF access is guarded by a lock because the reading thread and the display share the document.
- **OCR:** a background worker, started on first use, runs RapidOCR on scanned pages and produces the same word/line boxes as the text path.
- **Playback:** a producer thread splits each page into sentences and synthesizes them with Kokoro, while a player thread plays the audio and highlights the sentence. Before each page is read, the next pages are queued for OCR.
- **Folder search:** scans the PDFs in a chosen folder for a word and hands the selected result to the reader.

## Building an installer

For the fastest launch, build a folder app and wrap it in an installer rather than using `--onefile`. A one-file exe unpacks itself to a temporary folder on every launch, which is slow.

```
pyinstaller --noconsole --onedir --name pdf_ocr_reader ^
    --collect-all rapidocr --collect-all kokoro_onnx --collect-all espeakng_loader ^
    pdf_ocr_reader.py
```

- If you use the older `rapidocr_onnxruntime` package, collect that name instead of `rapidocr`.
- Keep the `models` folder next to the exe instead of bundling it, because the model files are large.
- Wrap the output folder with a tool such as Inno Setup to produce a single `Setup.exe`. It can also add an "Open with" entry that runs `pdf_ocr_reader.exe "%1"`.
- Test the build on a computer without Python installed, since missing data files only show up there.

## Integrating into a larger project

The reusable parts are:

- `build_page(items)` turns `(text, bbox, block_id, line_id)` items into a `PageData` (text, sentence spans, word boxes)
- `PdfOcrReader.ensure_page` classifies a page as text or scanned on demand
- `PdfOcrReader.run_ocr` and `ocr_worker` form the OCR pipeline
- `PdfOcrReader.producer` and `player` form the TTS pipeline

Settings are constants at the top of the file (`OCR_ZOOM`, `MIN_TEXT_CHARS`, `PAD`, `GAP`, `LANGS`).

## Known issues

- **OCR does not work on some files.** Under investigation.

## Known limitations

- A page with a text layer plus images is treated as text, so text inside its images is not OCR'd.
- OCR starts when you press Play or click a word on a scanned page, not when the file is opened.
- The status bar no longer shows how many scanned pages a PDF has, because pages are checked on demand.
- Non-English voices (Japanese, Chinese, Hindi) may need extra dependencies in `kokoro-onnx`.
- No link clicking, text-drag selection or thumbnail sidebar.
- Project file structure is still being reorganized.

## Roadmap

- Fix OCR on the files where it fails
- Clean up the project file structure

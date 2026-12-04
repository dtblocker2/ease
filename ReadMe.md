# Ease

Ease is a desktop PDF reader that shows the full PDF (like a browser viewer) and reads it aloud in a natural, human-sounding voice using the Kokoro TTS model. It can also search a whole folder of PDFs for a word and open the results directly in the reader. Scanned pages are OCR'd automatically a few pages ahead of the reading position.


## Setup

1. Download both .exe files and keep in same folder
2. make models folder in same directory as exe file and in models folder add.
3. ONNX model from: [huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/onnx](https://huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/onnx)
4. Voices from: [huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/voices](https://huggingface.co/onnx-community/Kokoro-82M-ONNX/tree/main/voices)

## Current Features

### Reading

- Full page display of every page (text, images, scans), with scrolling, zoom and fit-to-width
- Reads aloud with Kokoro (offline, ONNX) in natural human language, and highlights the sentence being read
- Voice and speed selection
- Choose the start and end of reading by clicking words, or by page range

### OCR

- Automatic OCR of image-only (scanned) pages
- OCR runs 3 to 5 pages ahead of the reader so playback is not interrupted
- OCR output uses the same word/line boxes as text pages, so highlighting and click-to-mark work on both
- Some Issue with this

### Folder search (new)

- Search for a word across all PDFs in a folder
- Linked to the PDF reader, so you can go from a search result straight into the reader and listen to it

### Navigation

- Mouse wheel to scroll
- Ctrl+wheel or Ctrl+Plus / Ctrl+Minus to zoom
- Ctrl+0 to fit width
- PageUp / PageDown, Up / Down, Home / End

## Requirements

```
pip install pymupdf numpy sounddevice kokoro-onnx rapidocr onnxruntime
```

Download the Kokoro model files and place them next to `pdf_ocr_reader.py`:

- `kokoro-v1.0.onnx`
- `voices-v1.0.bin`

The first OCR run downloads the OCR models, so it needs internet once.

## Run

```
python pdf_ocr_reader.py
```

## Usage

1. Wait for "Ready. Open a PDF."
2. Click **Open PDF**. The status bar shows how many pages are scanned and need OCR.
3. Optional: set where to read.
   - Left-click a word = start reading there
   - Right-click (or Shift+click) a word = stop reading there
   - Or use the "From page / to" boxes. "Clear marks" resets the marks.
4. Choose a voice and speed, then click **Play**. **Stop** ends playback.
5. "OCR ahead" (3 to 5) sets how many pages are OCR'd before they are read.

To find a word across many PDFs, use the folder search, pick a folder, enter the word, and open a result in the reader.

## How it works

- **Display:** PyMuPDF renders only the visible pages to images on a Tk canvas.
- **Text:** pages with a text layer use PyMuPDF word boxes. Pages with fewer than `MIN_TEXT_CHARS` (20) characters are treated as scans.
- **OCR:** a background worker runs RapidOCR on scanned pages and produces the same word/line boxes as the text path.
- **Playback:** a producer thread splits each page into sentences and synthesizes them with Kokoro, while a player thread plays the audio and highlights the sentence. Before each page is read, the next pages are queued for OCR.
- **Folder search:** scans the PDFs in a chosen folder for a word and hands the selected result to the reader.

## Integrating into a larger project

The reusable parts are:

- `build_page(items)` turns `(text, bbox, block_id, line_id)` items into a `PageData` (text, sentence spans, word boxes)
- `PdfOcrReader.run_ocr` and `ocr_worker` form the OCR pipeline
- `PdfOcrReader.producer` and `player` form the TTS pipeline

Settings are constants at the top of the file (`OCR_ZOOM`, `MIN_TEXT_CHARS`, `PAD`, `GAP`, `LANGS`).

## Known Issues

### Slow PDF opening

Opening a PDF is currently slower than expected. The cause is that the Kokoro model is loaded at the same moment the PDF is opened, so the two tasks compete for resources and delay the first render.

**Status:** Known, fix planned for the next update.

## Known limitations

- A page with a text layer plus images is treated as text, so text inside its images is not OCR'd.
- OCR starts when you press Play or click a word on a scanned page, not when the file is opened.
- Non-English voices (Japanese, Chinese, Hindi) may need extra dependencies in `kokoro-onnx`.
- No link clicking, text-drag selection or thumbnail sidebar.
- Project file structure is still being reorganized.

## Roadmap

- Fix slow PDF opening by loading the model separately from opening the PDF (next update)
- Clean up the project file structu

# Kokoro PDF Reader (with OCR)

A desktop PDF reader that shows the full PDF (like a browser viewer) and reads it aloud with the Kokoro TTS model. Scanned pages are OCR'd automatically a few pages ahead of the reading position.

## Features

- Full page display of every page (text, images, scans), with scrolling, zoom and fit-to-width
- Reads aloud with Kokoro (offline, ONNX) and highlights the sentence being read
- OCR of image-only pages, run 3 to 5 pages ahead of the reader so playback is not interrupted
- Choose the start and end of reading by clicking words, or by page range
- Voice and speed selection

## Requirements

```
pip install pymupdf numpy sounddevice kokoro-onnx rapidocr onnxruntime
```

Download the Kokoro model files and place them next to `pdf_ocr_reader.py`:

- `kokoro-v1.0.onnx`
- `voices-v1.0.bin`

The first OCR run downloads the OCR models, so it needs internet once.

## Run

```
python pdf_ocr_reader.py
```

## Usage

1. Wait for "Ready. Open a PDF."
2. Click **Open PDF**. The status bar shows how many pages are scanned and need OCR.
3. Optional: set where to read.
   - Left-click a word = start reading there
   - Right-click (or Shift+click) a word = stop reading there
   - Or use the "From page / to" boxes. "Clear marks" resets the marks.
4. Choose a voice and speed, then click **Play**. **Stop** ends playback.
5. "OCR ahead" (3 to 5) sets how many pages are OCR'd before they are read.

Navigation: mouse wheel to scroll, Ctrl+wheel or Ctrl+Plus / Ctrl+Minus to zoom, Ctrl+0 to fit width, PageUp / PageDown, Up / Down, Home / End.

## How it works

- **Display:** PyMuPDF renders only the visible pages to images on a Tk canvas.
- **Text:** pages with a text layer use PyMuPDF word boxes. Pages with fewer than `MIN_TEXT_CHARS` (20) characters are treated as scans.
- **OCR:** a background worker runs RapidOCR on scanned pages and produces the same word/line boxes as the text path, so highlighting and click-to-mark work on both.
- **Playback:** a producer thread splits each page into sentences and synthesizes them with Kokoro, while a player thread plays the audio and highlights the sentence. Before each page is read, the next pages are queued for OCR.

## Integrating into a larger project

The code is a single file. The reusable parts are:

- `build_page(items)` turns `(text, bbox, block_id, line_id)` items into a `PageData` (text, sentence spans, word boxes)
- `PdfOcrReader.run_ocr` and `ocr_worker` form the OCR pipeline
- `PdfOcrReader.producer` and `player` form the TTS pipeline

Settings are constants at the top of the file (`OCR_ZOOM`, `MIN_TEXT_CHARS`, `PAD`, `GAP`, `LANGS`).

## Known limitations

- A page with a text layer plus images is treated as text, so text inside its images is not OCR'd.
- OCR starts when you press Play or click a word on a scanned page, not when the file is opened.
- Non-English voices (Japanese, Chinese, Hindi) may need extra dependencies in `kokoro-onnx`.
- No link clicking, text-drag selection or thumbnail sidebar.
- OCR Seem not to work on some file fix it

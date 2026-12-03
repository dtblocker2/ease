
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

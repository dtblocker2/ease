"""
Kokoro PDF Reader (with OCR)

Startup design
--------------
* Only tkinter + PyMuPDF are imported at start-up, so the window appears fast.
* Kokoro / onnxruntime / sounddevice are imported only when you click "Load Model".
* RapidOCR / numpy are imported only when a scanned page actually needs OCR.
* PDF pages are classified (text vs scanned) lazily, page by page, so opening
  even a very large PDF is instant.

Usage:  pdf_ocr_reader.exe [file_path] [page_no]

Build (folder build + Inno Setup gives the fastest launch):
  pyinstaller --noconsole --onedir --name pdf_ocr_reader ^
      --collect-all rapidocr --collect-all kokoro_onnx --collect-all espeakng_loader ^
      pdf_ocr_reader_v4.py
  Put the "models" folder (kokoro-v1.0.onnx + voices-v1.0.bin) next to the exe.
"""
import os
import re
import sys
import queue
import threading
from bisect import bisect_right
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import fitz  # PyMuPDF (fast to import)

try:  # crisper UI on Windows high-DPI screens
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

# When packaged as an exe, look for the "models" folder next to the exe itself.
# (In a --onefile build, __file__ points to a temporary folder, so it can't be used.)
if getattr(sys, "frozen", False):
    BASE = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE, "models", "kokoro-v1.0.onnx")
VOICES = os.path.join(BASE, "models", "voices-v1.0.bin")

PAD = 12             # canvas padding (px)
GAP = 14             # gap between pages (px)
OCR_ZOOM = 2.0       # render scale used for OCR (2.0 = 144 dpi)
MIN_TEXT_CHARS = 20  # pages with less text than this are treated as scanned
SENT_END = '.!?:;"\u201d'

LANGS = {
    "af": "en-us", "am": "en-us", "bf": "en-gb", "bm": "en-gb",
    "ef": "es", "em": "es", "ff": "fr-fr", "hf": "hi", "hm": "hi",
    "if": "it", "im": "it", "jf": "ja", "jm": "ja",
    "pf": "pt-br", "pm": "pt-br", "zf": "cmn", "zm": "cmn",
}


# ---------------------------------------------------------------- helpers
_rapidocr_cls = None


def get_rapidocr():
    """Import the OCR engine on first use. New package first, older one as fallback."""
    global _rapidocr_cls
    if _rapidocr_cls is None:
        try:
            from rapidocr import RapidOCR
        except ImportError:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError:
                return None
        _rapidocr_cls = RapidOCR
    return _rapidocr_cls


def split_sentences(text):
    spans, start = [], 0
    for m in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        if text[start:m.start()].strip():
            spans.append((start, m.start()))
        start = m.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


class PageData:
    """Text of one page plus the screen position of every word/line."""
    __slots__ = ("text", "units", "ends", "sentences")

    def __init__(self, text, units):
        self.text = text
        self.units = units                      # list of (start, end, bbox)
        self.ends = [u[1] for u in units]
        self.sentences = [s for s in split_sentences(text)
                          if re.search(r"\w", text[s[0]:s[1]])]


def build_page(items):
    """items: list of (text, bbox, block_id, line_id) in reading order."""
    parts, units, pos, n = [], [], 0, len(items)
    for k, (t, bbox, blk, ln) in enumerate(items):
        nxt = items[k + 1] if k + 1 < n else None
        last_line = nxt is None or (nxt[2], nxt[3]) != (blk, ln)
        last_blk = nxt is None or nxt[2] != blk
        join = " "
        if last_blk:
            join = "\n"
        elif last_line:
            if len(t) > 1 and t.endswith("-") and nxt[0][:1].islower():
                t, join = t[:-1], ""            # join hyphenated word
            elif t and t[-1] in SENT_END:
                join = "\n"
        units.append((pos, pos + len(t), bbox))
        parts.append(t)
        pos += len(t)
        parts.append(join)
        pos += len(join)
    return PageData("".join(parts), units)


def units_in(data, a, b):
    i = bisect_right(data.ends, a)
    out = []
    while i < len(data.units) and data.units[i][0] < b:
        out.append(data.units[i][2])
        i += 1
    return out


def merge_rects(rects):
    out = []
    for r in rects:
        if out:
            p = out[-1]
            if abs(r[1] - p[1]) < (p[3] - p[1]) * 0.6 and r[0] >= p[0] - 2:
                out[-1] = (p[0], min(p[1], r[1]), max(p[2], r[2]), max(p[3], r[3]))
                continue
        out.append(r)
    return out


def to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# -------------------------------------------------------------------- app
class PdfOcrReader:
    def __init__(self, root, file_name=None, page_no=1):
        self.root = root
        root.title("Kokoro PDF Reader (with OCR)")
        root.geometry("980x760")

        # speech engine (loaded on demand)
        self.kokoro = None
        self.sd = None
        self.model_state = "idle"      # idle | loading | ready
        self.flag = None               # set() = playback stopped

        # document state
        self.doc = None
        self.doc_lock = threading.RLock()   # PyMuPDF documents are not thread-safe
        self.path = None
        self.password = None
        self.gen = 0                   # bumped every time a PDF is opened
        self.n = 0
        self.page_sizes, self.offsets, self.total_h = [], [], 0
        self.zoom = 1.2
        self.imgs = {}
        self.pages = {}                # page index -> PageData (when ready)
        self.needs_ocr = {}            # page index -> True for scanned pages
        self.ocr_err = {}              # page index -> last OCR error text
        self.events = []               # page index -> Event set when text is ready
        self.start = None              # (page, unit_index)
        self.end = None
        self.render_job = None

        # OCR (worker thread starts on first use)
        self.ocr_q = queue.PriorityQueue()
        self.ocr_queued = set()
        self.ocr_lock = threading.Lock()
        self.ocr_thread = None

        self.build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Control-o>", lambda e: self.open_pdf())

        if file_name:
            # let the window appear first, then open the file
            root.after(50, lambda: self.load_path(file_name, to_int(page_no, 1)))

    def ui(self, fn):
        """Run fn on the Tk main thread (safe to call from worker threads)."""
        try:
            self.root.after(0, fn)
        except (RuntimeError, tk.TclError):
            pass

    # ------------------------------------------------------------- UI
    def build_ui(self):
        r = self.root
        bar = ttk.Frame(r, padding=(8, 8, 8, 2))
        bar.pack(fill="x")
        ttk.Button(bar, text="Open PDF", command=self.open_pdf).pack(side="left")
        self.load_btn = ttk.Button(bar, text="Load Model", command=self.start_model_load)
        self.load_btn.pack(side="left", padx=(8, 0))
        self.play_btn = ttk.Button(bar, text="Play", command=self.play, state="disabled")
        self.play_btn.pack(side="left", padx=(8, 0))
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(4, 0))

        ttk.Label(bar, text="Voice").pack(side="left", padx=(14, 4))
        self.voice_var = tk.StringVar(value="af_heart")
        self.voice_box = ttk.Combobox(bar, textvariable=self.voice_var, width=11,
                                      values=["af_heart"], state="readonly")
        self.voice_box.pack(side="left")

        ttk.Label(bar, text="Speed").pack(side="left", padx=(14, 4))
        self.speed_var = tk.DoubleVar(value=1.0)
        ttk.Scale(bar, from_=0.6, to=1.4, variable=self.speed_var, length=100,
                  command=lambda v: self.speed_lbl.config(text=f"{float(v):.2f}x")
                  ).pack(side="left")
        self.speed_lbl = ttk.Label(bar, text="1.00x", width=6)
        self.speed_lbl.pack(side="left")

        bar2 = ttk.Frame(r, padding=(8, 2, 8, 2))
        bar2.pack(fill="x")
        ttk.Label(bar2, text="From page").pack(side="left")
        self.from_var = tk.IntVar(value=1)
        self.from_spin = ttk.Spinbox(bar2, from_=1, to=1, width=5, textvariable=self.from_var,
                                     command=self.on_from_change)
        self.from_spin.pack(side="left", padx=(4, 8))
        self.from_spin.bind("<Return>", lambda e: self.on_from_change())
        ttk.Label(bar2, text="to").pack(side="left")
        self.to_var = tk.IntVar(value=1)
        self.to_spin = ttk.Spinbox(bar2, from_=1, to=1, width=5, textvariable=self.to_var,
                                   command=self.on_to_change)
        self.to_spin.pack(side="left", padx=(4, 8))
        self.to_spin.bind("<Return>", lambda e: self.on_to_change())
        self.total_lbl = ttk.Label(bar2, text="")
        self.total_lbl.pack(side="left")
        ttk.Button(bar2, text="Clear marks", command=self.clear_marks).pack(side="left", padx=(10, 0))

        ttk.Label(bar2, text="OCR ahead").pack(side="left", padx=(16, 4))
        self.ahead_var = tk.IntVar(value=4)
        ttk.Spinbox(bar2, from_=3, to=5, width=3, textvariable=self.ahead_var,
                    state="readonly").pack(side="left")
        ttk.Label(bar2, text="pages").pack(side="left", padx=(4, 0))

        ttk.Button(bar2, text="Zoom +", width=7, command=lambda: self.set_zoom(self.zoom * 1.15)
                   ).pack(side="right")
        ttk.Button(bar2, text="Zoom -", width=7, command=lambda: self.set_zoom(self.zoom / 1.15)
                   ).pack(side="right", padx=4)
        ttk.Button(bar2, text="Fit", width=5, command=self.fit_width).pack(side="right")
        self.page_lbl = ttk.Label(bar2, text="")
        self.page_lbl.pack(side="right", padx=10)

        bar3 = ttk.Frame(r, padding=(8, 0, 8, 4))
        bar3.pack(fill="x")
        ttk.Label(bar3, foreground="#666",
                  text="Left-click a word = start reading there   |   "
                       "Right-click (or Shift+click) a word = stop reading there   |   "
                       "Ctrl+wheel = zoom").pack(side="left")
        self.range_lbl = ttk.Label(bar3, text="")
        self.range_lbl.pack(side="right")

        frame = ttk.Frame(r, padding=(8, 0, 8, 0))
        frame.pack(fill="both", expand=True)
        self.vbar = ttk.Scrollbar(frame, orient="vertical")
        self.canvas = tk.Canvas(frame, bg="#6b6f76", highlightthickness=0,
                                yscrollcommand=self.on_yscroll, takefocus=True)
        self.vbar.config(command=self.canvas.yview)
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        c = self.canvas
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<Button-4>", self.on_wheel)
        c.bind("<Button-5>", self.on_wheel)
        # Ctrl + wheel = zoom (like a browser PDF viewer)
        c.bind("<Control-MouseWheel>", self.on_ctrl_wheel)
        c.bind("<Control-Button-4>", self.on_ctrl_wheel)
        c.bind("<Control-Button-5>", self.on_ctrl_wheel)
        # mouse clicks: set start / end marks
        c.bind("<Button-1>", lambda e: (c.focus_set(), self.set_mark(e, "start")))
        c.bind("<Shift-Button-1>", lambda e: self.set_mark(e, "end"))
        c.bind("<Button-2>", lambda e: self.set_mark(e, "end"))
        c.bind("<Button-3>", lambda e: self.set_mark(e, "end"))
        # keyboard navigation
        c.bind("<Enter>", lambda e: c.focus_set())
        c.bind("<Next>", lambda e: c.yview_scroll(1, "pages"))
        c.bind("<Prior>", lambda e: c.yview_scroll(-1, "pages"))
        c.bind("<Down>", lambda e: c.yview_scroll(3, "units"))
        c.bind("<Up>", lambda e: c.yview_scroll(-3, "units"))
        c.bind("<Home>", lambda e: self.go_to_page(0))
        c.bind("<End>", lambda e: self.go_to_page(self.n - 1) if self.n else None)
        c.bind("<Control-plus>", lambda e: self.set_zoom(self.zoom * 1.15))
        c.bind("<Control-equal>", lambda e: self.set_zoom(self.zoom * 1.15))
        c.bind("<Control-minus>", lambda e: self.set_zoom(self.zoom / 1.15))
        c.bind("<Control-0>", lambda e: self.fit_width())

        self.caption = tk.StringVar(value="")
        cap = ttk.Label(r, textvariable=self.caption, wraplength=940, padding=(10, 6),
                        font=("Segoe UI", 12))
        cap.pack(fill="x")
        cap.bind("<Configure>", lambda e: cap.config(wraplength=max(200, e.width - 24)))

        sb = ttk.Frame(r, padding=(8, 0, 8, 6))
        sb.pack(fill="x")
        self.status = tk.StringVar(value="Open a PDF. Click Load Model when you want it read aloud.")
        ttk.Label(sb, textvariable=self.status).pack(side="left")
        self.ocr_lbl = ttk.Label(sb, text="OCR: idle", foreground="#666")
        self.ocr_lbl.pack(side="right")
        self.update_range_label()
        self.update_buttons()

    def update_buttons(self):
        playing = self.is_playing()
        self.play_btn.config(state="normal" if self.kokoro is not None and not playing else "disabled")
        self.stop_btn.config(state="normal" if playing else "disabled")

    # ---------------------------------------------------------- model
    def start_model_load(self):
        if self.model_state != "idle":
            return
        self.model_state = "loading"
        self.load_btn.config(state="disabled", text="Loading...")
        self.status.set("Loading Kokoro model (the first load can take a few seconds)...")
        threading.Thread(target=self.load_model, daemon=True).start()

    def load_model(self):
        try:
            for f in (MODEL, VOICES):
                if not os.path.isfile(f):
                    raise FileNotFoundError(f"Missing model file: {f}")
            import sounddevice as sd
            from kokoro_onnx import Kokoro
            k = Kokoro(MODEL, VOICES)
            voices = sorted(k.get_voices())
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            self.ui(lambda: self.model_failed(msg))
            return
        self.sd, self.kokoro = sd, k
        self.ui(lambda: self.model_ready(voices))

    def model_ready(self, voices):
        self.model_state = "ready"
        self.voice_box.config(values=voices)
        if "af_heart" in voices:
            self.voice_var.set("af_heart")
        elif voices:
            self.voice_var.set(voices[0])
        self.load_btn.config(text="Model loaded", state="disabled")
        self.update_buttons()
        self.status.set("Model ready. Press Play." if self.n else "Model ready. Open a PDF, then press Play.")

    def model_failed(self, msg):
        self.model_state = "idle"
        self.load_btn.config(text="Load Model", state="normal")
        self.status.set(f"Model error: {msg}")
        messagebox.showerror("Model error", msg)

    # ------------------------------------------------------ open PDF
    def open_pdf(self):
        path = filedialog.askopenfilename(filetypes=[("PDF files", "*.pdf")])
        if path:
            self.load_path(path)

    def load_path(self, path, page_no=1):
        self.stop(quiet=True)
        password = None
        try:
            doc = fitz.open(path)
            if doc.needs_pass:
                password = simpledialog.askstring("Password", "This PDF is password protected:",
                                                  show="*", parent=self.root)
                if not password or not doc.authenticate(password):
                    doc.close()
                    messagebox.showerror("Error", "Wrong or missing password.")
                    return
            sizes = [(p.rect.width, p.rect.height) for p in doc]
            if not sizes:
                raise ValueError("The PDF has no pages.")
        except Exception as e:
            messagebox.showerror("Error", f"Could not open PDF:\n{e}")
            return

        self.gen += 1
        with self.doc_lock:
            old, self.doc = self.doc, doc
            if old is not None:
                old.close()
            self.path, self.password, self.n = path, password, len(sizes)
            self.page_sizes = sizes
            self.pages, self.needs_ocr, self.ocr_err = {}, {}, {}
            self.events = [threading.Event() for _ in range(self.n)]
        with self.ocr_lock:
            self.ocr_queued = set()

        self.start = self.end = None
        self.caption.set("")
        self.ocr_lbl.config(text="OCR: idle")
        for sp in (self.from_spin, self.to_spin):
            sp.config(to=self.n)
        page_no = max(1, min(self.n, page_no))
        self.from_var.set(page_no)
        self.to_var.set(self.n)
        self.total_lbl.config(text=f"of {self.n}")
        self.fit_width()
        self.go_to_page(page_no - 1)
        self.update_range_label()
        self.update_buttons()
        self.status.set(f"Loaded {os.path.basename(path)}: {self.n} pages. "
                        "Scanned pages are OCR'd automatically when needed.")

    def ensure_page(self, i):
        """Classify page i as text or scanned the first time it is needed (thread-safe)."""
        if i in self.pages or i in self.needs_ocr:
            return
        with self.doc_lock:
            if self.doc is None or not 0 <= i < self.n:
                return
            if i in self.pages or i in self.needs_ocr:
                return
            try:
                words = self.doc[i].get_text("words")
            except Exception:
                words = []
            items = [(w[4], (w[0], w[1], w[2], w[3]), w[5], w[6])
                     for w in words if w[4].strip()]
            if sum(len(it[0]) for it in items) >= MIN_TEXT_CHARS:
                self.pages[i] = build_page(items)
                self.events[i].set()
            else:
                self.needs_ocr[i] = True

    # --------------------------------------------------- page display
    def fit_width(self):
        if not self.n:
            return
        self.root.update_idletasks()
        cw = max(self.canvas.winfo_width(), 300)
        maxw = max(w for w, _ in self.page_sizes)
        self.set_zoom((cw - 2 * PAD - 20) / maxw, anchor_top=True)

    def set_zoom(self, z, anchor_top=False):
        if not self.n:
            return
        page, frac = 0, 0.0
        if not anchor_top and self.offsets:
            top = self.canvas.canvasy(0)
            page = max(0, bisect_right(self.offsets, top) - 1)
            frac = (top - self.offsets[page]) / max(1, self.page_sizes[page][1] * self.zoom)
        self.zoom = max(0.4, min(3.5, z))
        self.layout(page, frac)

    def layout(self, anchor_page=0, frac=0.0):
        c, z = self.canvas, self.zoom
        c.delete("all")
        self.imgs.clear()
        self.offsets, y = [], PAD
        for i, (w, h) in enumerate(self.page_sizes):
            self.offsets.append(y)
            c.create_rectangle(PAD, y, PAD + w * z, y + h * z, fill="white",
                               outline="#999999", tags=(f"ph{i}",))
            y += h * z + GAP
        self.total_h = y
        maxw = max(w for w, _ in self.page_sizes)
        c.config(scrollregion=(0, 0, maxw * z + 2 * PAD, y))
        target = self.offsets[anchor_page] + frac * self.page_sizes[anchor_page][1] * z
        c.yview_moveto(target / self.total_h)
        self.draw_marks()
        self.schedule_render()

    def on_yscroll(self, lo, hi):
        self.vbar.set(lo, hi)
        if self.n and self.offsets:
            top = self.canvas.canvasy(0) + self.canvas.winfo_height() / 3
            page = max(0, min(self.n - 1, bisect_right(self.offsets, top) - 1))
            self.page_lbl.config(text=f"Page {page + 1} / {self.n}")
        self.schedule_render()

    def on_wheel(self, e):
        if getattr(e, "num", 0) == 4:
            d = -1
        elif getattr(e, "num", 0) == 5:
            d = 1
        else:
            d = -1 if e.delta > 0 else 1
        self.canvas.yview_scroll(d * 3, "units")

    def on_ctrl_wheel(self, e):
        num = getattr(e, "num", 0)
        up = num == 4 or (num != 5 and e.delta > 0)
        self.set_zoom(self.zoom * (1.1 if up else 1 / 1.1))
        return "break"

    def schedule_render(self):
        if self.render_job is None:
            self.render_job = self.root.after(30, self.render_visible)

    def render_visible(self):
        self.render_job = None
        if self.doc is None or not self.offsets:
            return
        top = self.canvas.canvasy(0)
        bottom = top + self.canvas.winfo_height()
        first = max(0, bisect_right(self.offsets, top) - 1)
        last = first
        while last + 1 < self.n and self.offsets[last + 1] < bottom:
            last += 1
        want = set(range(max(0, first - 1), min(self.n - 1, last + 1) + 1))
        for i in sorted(want):
            if i in self.imgs:
                continue
            try:
                with self.doc_lock:
                    pix = self.doc[i].get_pixmap(matrix=fitz.Matrix(self.zoom, self.zoom), alpha=False)
                try:
                    img = tk.PhotoImage(data=pix.tobytes("ppm"))
                except tk.TclError:
                    img = tk.PhotoImage(data=pix.tobytes("png"))   # fallback format
            except Exception as ex:
                self.status.set(f"Render error on page {i + 1}: {ex}")
                continue
            item = self.canvas.create_image(PAD, self.offsets[i], anchor="nw",
                                            image=img, tags=(f"pg{i}",))
            self.canvas.tag_raise(item, f"ph{i}")
            self.imgs[i] = (img, item)
        if len(self.imgs) > 12:
            for i in list(self.imgs):
                if i not in want and abs(i - first) > 6:
                    _, item = self.imgs.pop(i)
                    self.canvas.delete(item)
        self.canvas.tag_raise("hl")
        self.canvas.tag_raise("mark")

    def go_to_page(self, i):
        if self.n and self.total_h:
            self.canvas.yview_moveto(self.offsets[i] / self.total_h)

    # ------------------------------------------ start / end selection
    def page_value(self, var, default):
        try:
            v = int(var.get())
        except (tk.TclError, ValueError):
            return default
        return max(1, min(max(self.n, 1), v))

    def on_from_change(self):
        self.start = None
        self.draw_marks()
        if self.n:
            self.go_to_page(self.page_value(self.from_var, 1) - 1)
        self.update_range_label()

    def on_to_change(self):
        self.end = None
        self.draw_marks()
        self.update_range_label()

    def clear_marks(self):
        self.start = self.end = None
        self.draw_marks()
        self.update_range_label()

    def set_mark(self, e, which):
        if not self.n:
            return
        cx, cy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        page = bisect_right(self.offsets, cy) - 1
        if page < 0 or page >= self.n:
            return
        self.ensure_page(page)
        data = self.pages.get(page)
        if data is None:
            if self.needs_ocr.get(page):
                err = self.ocr_err.get(page)
                self.request_ocr([page])
                if err:
                    self.status.set(f"OCR failed on page {page + 1} ({err}). Retrying...")
                else:
                    self.status.set(f"Running OCR on page {page + 1}... click again in a moment.")
            return
        if not data.units:
            self.status.set(f"OCR ran on page {page + 1} but recognised no text.")
            return
        px = (cx - PAD) / self.zoom
        py = (cy - self.offsets[page]) / self.zoom
        best, best_d = 0, None
        for idx, (_, _, (x0, y0, x1, y1)) in enumerate(data.units):
            dx = max(x0 - px, 0, px - x1)
            dy = max(y0 - py, 0, py - y1)
            d = dx * dx + 4 * dy * dy
            if best_d is None or d < best_d:
                best, best_d = idx, d
        if which == "start":
            self.start = (page, best)
            self.from_var.set(page + 1)
        else:
            self.end = (page, best)
            self.to_var.set(page + 1)
        self.draw_marks()
        self.update_range_label()

    def draw_marks(self):
        self.canvas.delete("mark")
        for mark, color, label in ((self.start, "#1a9e3f", "START"), (self.end, "#d6336c", "END")):
            if not mark:
                continue
            p, i = mark
            data = self.pages.get(p)
            if not data or i >= len(data.units):
                continue
            x0, y0, x1, y1 = data.units[i][2]
            z, oy = self.zoom, self.offsets[p]
            self.canvas.create_rectangle(PAD + x0 * z - 2, oy + y0 * z - 2,
                                         PAD + x1 * z + 2, oy + y1 * z + 2,
                                         outline=color, width=2, tags=("mark",))
            self.canvas.create_text(PAD + x0 * z, oy + y0 * z - 4, text=label, anchor="sw",
                                    fill=color, font=("Segoe UI", 8, "bold"), tags=("mark",))
        self.canvas.tag_raise("mark")

    def update_range_label(self):
        if not self.n:
            self.range_lbl.config(text="")
            return
        sp = f"page {self.start[0] + 1} (marked)" if self.start else f"page {self.page_value(self.from_var, 1)}"
        ep = f"page {self.end[0] + 1} (marked)" if self.end else f"page {self.page_value(self.to_var, self.n)}"
        self.range_lbl.config(text=f"Reads: {sp}  ->  {ep}")

    # ------------------------------------------------------------ OCR
    def request_ocr(self, pages):
        for p in pages:
            self.ensure_page(p)
            if p in self.pages or not self.needs_ocr.get(p):
                continue
            with self.ocr_lock:
                if p in self.ocr_queued:
                    continue
                self.ocr_queued.add(p)
                if self.ocr_thread is None:         # start the worker only when first needed
                    self.ocr_thread = threading.Thread(target=self.ocr_worker, daemon=True)
                    self.ocr_thread.start()
            if p < len(self.events):
                self.events[p].clear()              # a retry must make the reader wait again
            self.ocr_q.put((p, self.gen, self.path))

    def run_ocr(self, engine, page):
        import numpy as np
        pix = page.get_pixmap(matrix=fitz.Matrix(OCR_ZOOM, OCR_ZOOM), alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        img = np.ascontiguousarray(img[:, :, ::-1])  # RGB -> BGR
        out = engine(img)
        if isinstance(out, tuple):                    # old API: (result, timings)
            pairs = [(r[1], r[0]) for r in (out[0] or [])]
        else:                                         # new API
            boxes, txts = getattr(out, "boxes", None), getattr(out, "txts", None)
            pairs = [] if boxes is None or txts is None else list(zip(txts, boxes))
        items = []
        for idx, (txt, box) in enumerate(pairs):
            txt = str(txt).strip()
            if not txt:
                continue
            b = np.asarray(box, dtype=float)
            bbox = (b[:, 0].min() / OCR_ZOOM, b[:, 1].min() / OCR_ZOOM,
                    b[:, 0].max() / OCR_ZOOM, b[:, 1].max() / OCR_ZOOM)
            items.append((txt, bbox, 0, idx))
        return items

    def ocr_worker(self):
        engine, doc, doc_gen = None, None, None
        while True:
            page, gen, path = self.ocr_q.get()
            if gen != self.gen:
                continue
            err = data = None
            try:
                cls = get_rapidocr()
                if cls is None:
                    raise RuntimeError("OCR library missing. Run: pip install rapidocr onnxruntime")
                if doc_gen != gen:                    # the worker keeps its own PyMuPDF handle
                    if doc is not None:
                        doc.close()
                    doc = fitz.open(path)
                    if doc.needs_pass:
                        doc.authenticate(self.password or "")
                    doc_gen = gen
                if engine is None:
                    self.ui(lambda: self.ocr_lbl.config(text="OCR: loading engine..."))
                    engine = cls()
                self.ui(lambda p=page: self.ocr_lbl.config(text=f"OCR: page {p + 1}..."))
                data = build_page(self.run_ocr(engine, doc[page]))
            except Exception as e:
                import traceback
                traceback.print_exc()
                data, err = None, f"{type(e).__name__}: {e}"
            if gen != self.gen:
                continue
            if err:
                # do not cache a failed page, so a later click or Play can retry it
                self.ocr_err[page] = err
                with self.ocr_lock:
                    self.ocr_queued.discard(page)
            else:
                self.ocr_err.pop(page, None)
                self.pages[page] = data
            self.events[page].set()
            text = f"OCR error: {err}" if err else f"OCR: page {page + 1} done ({len(data.units)} lines)"
            self.ui(lambda t=text: self.ocr_lbl.config(text=t))
            if err:
                self.ui(lambda t=text, p=page: self.status.set(f"Page {p + 1} - {t}"))

    # ------------------------------------------------------- playback
    def is_playing(self):
        return self.flag is not None and not self.flag.is_set()

    def play(self):
        if self.kokoro is None:
            self.status.set("Click Load Model first.")
            return
        if self.is_playing():
            return
        if not self.n:
            self.status.set("Open a PDF first.")
            return
        s_page, s_unit = self.start if self.start else (self.page_value(self.from_var, 1) - 1, 0)
        e_page, e_unit = self.end if self.end else (self.page_value(self.to_var, self.n) - 1, None)
        if e_page < s_page or (e_page == s_page and e_unit is not None and e_unit < s_unit):
            self.status.set("The end mark is before the start mark.")
            return

        voice = self.voice_var.get()
        speed = round(float(self.speed_var.get()), 2)
        lang = LANGS.get(voice[:2], "en-us")
        try:
            ahead = max(3, min(5, int(self.ahead_var.get())))
        except (tk.TclError, ValueError):
            ahead = 4

        self.flag = flag = threading.Event()
        q = queue.Queue(maxsize=2)
        args = (self.events, s_page, s_unit, e_page, e_unit, voice, speed, lang, ahead, q, flag)
        threading.Thread(target=self.producer, args=args, daemon=True).start()
        threading.Thread(target=self.player, args=(q, flag), daemon=True).start()
        self.update_buttons()
        self.status.set("Reading...")

    def producer(self, events, s_page, s_unit, e_page, e_unit, voice, speed, lang, ahead, q, flag):
        def put(item):
            while not flag.is_set():
                try:
                    q.put(item, timeout=0.2)
                    return
                except queue.Full:
                    pass

        for p in range(s_page, e_page + 1):
            if flag.is_set():
                break
            # classify this page, and OCR it and the next few pages if they are scanned
            self.request_ocr(range(p, min(p + ahead, e_page) + 1))
            if p not in self.pages and p not in self.needs_ocr:
                continue                              # page could not be read at all
            while not flag.is_set() and not events[p].wait(0.2):
                pass
            if flag.is_set():
                break
            data = self.pages.get(p)
            if not data or not data.units:
                continue
            for a, b in data.sentences:
                if flag.is_set():
                    break
                if p == s_page:
                    so = data.units[min(s_unit, len(data.units) - 1)][0]
                    if b <= so:
                        continue
                    a = max(a, so)
                if p == e_page and e_unit is not None:
                    eo = data.units[min(e_unit, len(data.units) - 1)][1]
                    if a >= eo:
                        break
                    b = min(b, eo)
                seg = data.text[a:b].strip()
                if not re.search(r"\w", seg):
                    continue
                try:
                    samples, sr = self.kokoro.create(seg, voice=voice, speed=speed, lang=lang)
                except Exception as e:
                    put(("error", str(e)))
                    put(None)
                    return
                put(("audio", p, a, b, seg, samples, sr))
        put(None)

    def player(self, q, flag):
        error, sd = None, self.sd
        while not flag.is_set():
            try:
                item = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            if item[0] == "error":
                error = item[1]
                break
            _, p, a, b, seg, samples, sr = item
            if flag.is_set():
                break
            self.ui(lambda p=p, a=a, b=b, seg=seg: self.show_sentence(p, a, b, seg))
            sd.play(samples, sr)
            sd.wait()
        self.ui(lambda: self.finished(flag, error))

    def show_sentence(self, p, a, b, seg):
        self.canvas.delete("hl")
        data = self.pages.get(p)
        if data and p < len(self.offsets):
            z, oy = self.zoom, self.offsets[p]
            rects = merge_rects(units_in(data, a, b))
            for x0, y0, x1, y1 in rects:
                self.canvas.create_rectangle(PAD + x0 * z - 1, oy + y0 * z - 1,
                                             PAD + x1 * z + 1, oy + y1 * z + 1,
                                             fill="#ffd400", outline="#ff9f00",
                                             stipple="gray50", tags=("hl",))
            if rects:
                y_abs = oy + rects[0][1] * z
                top, h = self.canvas.canvasy(0), self.canvas.winfo_height()
                if y_abs < top + 40 or y_abs > top + h - 120:
                    self.canvas.yview_moveto(max(0, y_abs - h * 0.3) / self.total_h)
        self.canvas.tag_raise("hl")
        self.canvas.tag_raise("mark")
        self.caption.set(seg)
        self.status.set(f"Reading page {p + 1} of {self.n}")

    def finished(self, flag, error):
        if self.flag is not flag:
            return
        flag.set()
        self.canvas.delete("hl")
        self.update_buttons()
        self.status.set(f"Error: {error}" if error else "Done.")

    def stop(self, quiet=False):
        if self.flag:
            self.flag.set()
        if self.sd is not None:
            try:
                self.sd.stop()
            except Exception:
                pass
        self.canvas.delete("hl")
        self.update_buttons()
        if not quiet:
            self.status.set("Stopped.")

    def on_close(self):
        self.stop(quiet=True)
        self.root.destroy()


if __name__ == "__main__":
    file_name = sys.argv[1] if len(sys.argv) > 1 else None
    page_no = to_int(sys.argv[2], 1) if len(sys.argv) > 2 else 1

    root = tk.Tk()
    PdfOcrReader(root, file_name, page_no)
    root.mainloop()
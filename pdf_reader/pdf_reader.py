import os
import re
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import fitz  # PyMuPDF
import sounddevice as sd
from kokoro_onnx import Kokoro

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE, "kokoro-v1.0.onnx")
VOICES = os.path.join(BASE, "voices-v1.0.bin")

LANGS = {
    "af": "en-us", "am": "en-us", "bf": "en-gb", "bm": "en-gb",
    "ef": "es", "em": "es", "ff": "fr-fr", "hf": "hi", "hm": "hi",
    "if": "it", "im": "it", "jf": "ja", "jm": "ja",
    "pf": "pt-br", "pm": "pt-br", "zf": "cmn", "zm": "cmn",
}

PAGE_HEADER = re.compile(r"^\[Page \d+\]$")


def split_sentences(text):
    """Return (start, end) character spans, one per sentence/line."""
    spans, start = [], 0
    for m in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        if text[start:m.start()].strip():
            spans.append((start, m.start()))
        start = m.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def clean_page_text(t):
    t = re.sub(r"-\n(?=[a-z])", "", t)             # join hyphenated words
    t = re.sub(r"(?<![.!?:])\n(?!\n)", " ", t)    # join wrapped lines
    t = re.sub(r"[ \t]+", " ", t)
    return t.strip()


class PdfReaderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Kokoro PDF Reader")
        self.root.geometry("820x620")
        self.kokoro = None
        self.flag = None
        self.page_offsets = []   # character offset where each page starts
        self.num_pages = 0

        # ---- row 1: file + playback ----
        bar = ttk.Frame(root, padding=(8, 8, 8, 2))
        bar.pack(fill="x")
        ttk.Button(bar, text="Open PDF", command=self.open_pdf).pack(side="left")
        self.play_btn = ttk.Button(bar, text="Play", command=self.play, state="disabled")
        self.play_btn.pack(side="left", padx=(8, 0))
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(4, 0))

        ttk.Label(bar, text="Voice").pack(side="left", padx=(16, 4))
        self.voice_var = tk.StringVar(value="af_heart")
        self.voice_box = ttk.Combobox(bar, textvariable=self.voice_var, width=12,
                                      values=["af_heart"], state="readonly")
        self.voice_box.pack(side="left")

        ttk.Label(bar, text="Speed").pack(side="left", padx=(16, 4))
        self.speed_var = tk.DoubleVar(value=1.0)
        ttk.Scale(bar, from_=0.6, to=1.4, variable=self.speed_var, length=110,
                  command=lambda v: self.speed_lbl.config(text=f"{float(v):.2f}x")
                  ).pack(side="left")
        self.speed_lbl = ttk.Label(bar, text="1.00x", width=6)
        self.speed_lbl.pack(side="left")

        # ---- row 2: page range ----
        bar2 = ttk.Frame(root, padding=(8, 2, 8, 6))
        bar2.pack(fill="x")
        ttk.Label(bar2, text="Read from page").pack(side="left")
        self.from_var = tk.IntVar(value=1)
        self.from_spin = ttk.Spinbox(bar2, from_=1, to=1, width=5, textvariable=self.from_var,
                                     command=self.goto_from_page)
        self.from_spin.pack(side="left", padx=(4, 10))
        self.from_spin.bind("<Return>", lambda e: self.goto_from_page())
        ttk.Label(bar2, text="to page").pack(side="left")
        self.to_var = tk.IntVar(value=1)
        self.to_spin = ttk.Spinbox(bar2, from_=1, to=1, width=5, textvariable=self.to_var)
        self.to_spin.pack(side="left", padx=(4, 10))
        self.total_lbl = ttk.Label(bar2, text="(no PDF loaded)")
        self.total_lbl.pack(side="left")
        ttk.Label(bar2, text="Tip: select text to read only that part, "
                             "or click to start from that spot.",
                  foreground="#666").pack(side="right")

        # ---- text area ----
        frame = ttk.Frame(root, padding=(8, 0, 8, 0))
        frame.pack(fill="both", expand=True)
        self.text = tk.Text(frame, wrap="word", font=("Segoe UI", 13), padx=10, pady=10,
                            inactiveselectbackground="#b3d4ff")
        scroll = ttk.Scrollbar(frame, command=self.text.yview)
        self.text.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_config("current", background="#ffe066", foreground="#000000")
        self.text.tag_config("pagehdr", foreground="#888888", font=("Segoe UI", 10, "bold"))

        self.status = tk.StringVar(value="Loading Kokoro model...")
        ttk.Label(root, textvariable=self.status, padding=8).pack(fill="x")

        threading.Thread(target=self.load_model, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- model ----------
    def load_model(self):
        try:
            k = Kokoro(MODEL, VOICES)
            voices = sorted(k.get_voices())
        except Exception as e:
            self.root.after(0, lambda: self.status.set(f"Model error: {e}"))
            return
        self.kokoro = k

        def ready():
            self.voice_box.config(values=voices)
            if "af_heart" in voices:
                self.voice_var.set("af_heart")
            elif voices:
                self.voice_var.set(voices[0])
            self.play_btn.config(state="normal")
            self.status.set("Ready. Open a PDF.")
        self.root.after(0, ready)

    # ---------- pdf ----------
    def open_pdf(self):
        path = filedialog.askopenfilename(filetypes=[("PDF files", "*.pdf")])
        if not path:
            return
        self.stop()
        try:
            doc = fitz.open(path)
        except Exception as e:
            messagebox.showerror("Error", f"Could not open PDF:\n{e}")
            return

        self.status.set("Extracting text...")
        self.root.update_idletasks()

        self.text.delete("1.0", "end")
        self.page_offsets = []
        chars = 0
        any_text = False
        for i, page in enumerate(doc, start=1):
            body = clean_page_text(page.get_text("text"))
            if body:
                any_text = True
            header = f"[Page {i}]\n"
            self.page_offsets.append(chars)
            self.text.insert("end", header, "pagehdr")
            self.text.insert("end", body + "\n\n")
            chars += len(header) + len(body) + 2
        self.num_pages = len(doc)
        doc.close()

        self.from_spin.config(to=self.num_pages)
        self.to_spin.config(to=self.num_pages)
        self.from_var.set(1)
        self.to_var.set(self.num_pages)
        self.total_lbl.config(text=f"of {self.num_pages}")
        self.text.mark_set("insert", "1.0")
        self.text.see("1.0")

        if any_text:
            self.status.set(f"Loaded {os.path.basename(path)} ({self.num_pages} pages).")
        else:
            self.status.set("No text found. This looks like a scanned PDF (images only), "
                            "which needs OCR.")

    def page_value(self, var, default):
        try:
            v = int(var.get())
        except (tk.TclError, ValueError):
            return default
        return max(1, min(self.num_pages, v))

    def goto_from_page(self):
        if not self.num_pages:
            return
        p = self.page_value(self.from_var, 1)
        self.text.see(f"1.0+{self.page_offsets[p - 1]}c")
        self.text.yview(f"1.0+{self.page_offsets[p - 1]}c")

    # ---------- playback ----------
    def reading_range(self, text):
        """Work out (start, end) character offsets to read."""
        # 1) a text selection wins
        try:
            s = len(self.text.get("1.0", "sel.first"))
            e = len(self.text.get("1.0", "sel.last"))
            if e > s:
                return s, e, "selection"
        except tk.TclError:
            pass

        # 2) page range, optionally starting from the click position
        p1 = self.page_value(self.from_var, 1)
        p2 = self.page_value(self.to_var, self.num_pages)
        if p2 < p1:
            p1, p2 = p2, p1
        start = self.page_offsets[p1 - 1]
        end = self.page_offsets[p2] if p2 < self.num_pages else len(text)
        cursor = len(self.text.get("1.0", "insert"))
        if start <= cursor < end:
            start = cursor
        return start, end, f"pages {p1}-{p2}"

    def play(self):
        if self.kokoro is None or (self.flag and not self.flag.is_set()):
            return
        if not self.num_pages:
            self.status.set("Open a PDF first.")
            return

        text = self.text.get("1.0", "end-1c")
        start, end, label = self.reading_range(text)
        sub = text[start:end]
        spans = [(a + start, b + start) for a, b in split_sentences(sub)
                 if not PAGE_HEADER.match(sub[a:b].strip())]
        if not spans:
            self.status.set("No readable text in that range.")
            return

        voice = self.voice_var.get()
        speed = round(float(self.speed_var.get()), 2)
        lang = LANGS.get(voice[:2], "en-us")

        self.flag = flag = threading.Event()
        q = queue.Queue(maxsize=2)
        threading.Thread(target=self.producer, args=(text, spans, voice, speed, lang, q, flag),
                         daemon=True).start()
        threading.Thread(target=self.player, args=(q, flag), daemon=True).start()
        self.play_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.set(f"Reading {label}...")

    def producer(self, text, spans, voice, speed, lang, q, flag):
        def put(item):
            while not flag.is_set():
                try:
                    q.put(item, timeout=0.2)
                    return
                except queue.Full:
                    pass

        for a, b in spans:
            if flag.is_set():
                break
            try:
                samples, sr = self.kokoro.create(text[a:b].strip(), voice=voice,
                                                 speed=speed, lang=lang)
            except Exception as e:
                put(("error", str(e)))
                break
            put(("audio", (a, b), samples, sr))
        put(None)

    def player(self, q, flag):
        error = None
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
            _, (a, b), samples, sr = item
            self.root.after(0, self.highlight, a, b)
            sd.play(samples, sr)
            sd.wait()
        self.root.after(0, self.finished, flag, error)

    def highlight(self, a, b):
        self.text.tag_remove("current", "1.0", "end")
        self.text.tag_add("current", f"1.0+{a}c", f"1.0+{b}c")
        self.text.see(f"1.0+{a}c")

    def finished(self, flag, error):
        if self.flag is not flag:
            return
        flag.set()
        self.text.tag_remove("current", "1.0", "end")
        self.play_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.set(f"Error: {error}" if error else "Done.")

    def stop(self):
        if self.flag:
            self.flag.set()
        sd.stop()
        self.text.tag_remove("current", "1.0", "end")
        if self.kokoro is not None:
            self.play_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.set("Stopped.")

    def on_close(self):
        self.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    PdfReaderApp(root)
    root.mainloop()
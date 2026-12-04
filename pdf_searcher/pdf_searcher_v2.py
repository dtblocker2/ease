"""
PDF Folder Search
-----------------
Search for a word/phrase across every PDF in a folder.

Scheduling (round-robin, parallel):
    file A pages 1-8  -> file B pages 1-8  -> file C pages 1-8 -> ...
    file A pages 9-16 -> file B pages 9-16 -> file C pages 9-16 -> ...
    ... until every page of every file has been scanned.
Chunks are handed to a pool of worker processes, so several chunks
(from different files) are searched at the same time.

Install:
    pip install pymupdf
    pip install rapidocr-onnxruntime     (optional, only for scanned/image pages)

Run:
    python pdf_folder_search.py
"""

import csv
import multiprocessing as mp
import os
import queue
import re
import subprocess
import sys
import threading
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import fitz  # PyMuPDF

# ======================================================================
#  >>>  SET YOUR pdf_reader.exe LOCATION HERE  <<<
#  Use a raw string (r"...") so the backslashes work on Windows.
#  Example: r"C:\Tools\PDFReader\pdf_reader.exe"
# ======================================================================
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)    # main folder, where the built exe sits
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # parent of pdf_searcher

PDF_READER_EXE = os.path.join(APP_DIR, "pdf_ocr_reader.exe")

# ---------------------------------------------------------------- worker side

_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


def _page_text(page, use_ocr):
    text = page.get_text("text") or ""
    if text.strip() or not use_ocr:
        return text
    # No text layer -> scanned page, try OCR
    try:
        import numpy as np
        pix = page.get_pixmap(dpi=200)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:
            img = img[:, :, :3]
        result, _ = _get_ocr()(img)
        if result:
            return "\n".join(r[1] for r in result)
    except Exception:
        pass
    return ""


def search_chunk(path, start, end, pattern, flags, use_ocr, max_hits_per_page=20):
    """Search pages [start, end) of one PDF. Runs inside a worker process."""
    hits = []
    try:
        rx = re.compile(pattern, flags)
        with fitz.open(path) as doc:
            for pno in range(start, end):
                text = _page_text(doc[pno], use_ocr)
                if not text:
                    continue
                flat = " ".join(text.split())
                count = 0
                for m in rx.finditer(flat):
                    a = max(0, m.start() - 50)
                    b = min(len(flat), m.end() + 50)
                    snippet = ("…" if a > 0 else "") + flat[a:b] + ("…" if b < len(flat) else "")
                    hits.append((pno + 1, snippet))
                    count += 1
                    if count >= max_hits_per_page:
                        break
        return path, start, end, hits, None
    except Exception as e:  # corrupt page / file etc.
        return path, start, end, hits, str(e)


# ------------------------------------------------------------ coordinator side

def collect_pdfs(folder, recursive):
    out = []
    if recursive:
        for root, _, names in os.walk(folder):
            for n in names:
                if n.lower().endswith(".pdf"):
                    out.append(os.path.join(root, n))
    else:
        for n in os.listdir(folder):
            p = os.path.join(folder, n)
            if os.path.isfile(p) and n.lower().endswith(".pdf"):
                out.append(p)
    return sorted(out, key=str.lower)


def round_robin_chunks(page_counts, chunk):
    """Yield (path, start, end): `chunk` pages of file 1, then file 2, ... repeat."""
    cursor = {p: 0 for p in page_counts}
    active = [p for p, n in page_counts.items() if n > 0]
    while active:
        still = []
        for p in active:
            s = cursor[p]
            e = min(s + chunk, page_counts[p])
            cursor[p] = e
            yield p, s, e
            if e < page_counts[p]:
                still.append(p)
        active = still


def coordinator(folder, word, case, whole, regex, recursive, chunk, workers, use_ocr, q, stop_evt):
    try:
        files = collect_pdfs(folder, recursive)
        if not files:
            q.put(("done", "No PDF files found in that folder."))
            return

        page_counts = {}
        for p in files:
            if stop_evt.is_set():
                q.put(("done", "Stopped."))
                return
            try:
                with fitz.open(p) as d:
                    if d.needs_pass:
                        q.put(("skip", p, "password protected"))
                        continue
                    page_counts[p] = d.page_count
            except Exception as e:
                q.put(("skip", p, str(e)))
        q.put(("files", page_counts))

        pattern = word if regex else re.escape(word)
        if whole:
            pattern = r"\b(?:" + pattern + r")\b"
        flags = 0 if case else re.IGNORECASE
        re.compile(pattern, flags)  # validate early

        tasks = round_robin_chunks(page_counts, chunk)
        in_flight = set()
        max_in_flight = workers * 2

        with ProcessPoolExecutor(max_workers=workers) as pool:
            exhausted = False
            while True:
                while not exhausted and not stop_evt.is_set() and len(in_flight) < max_in_flight:
                    try:
                        path, s, e = next(tasks)
                    except StopIteration:
                        exhausted = True
                        break
                    in_flight.add(pool.submit(search_chunk, path, s, e, pattern, flags, use_ocr))

                if not in_flight:
                    break

                done, in_flight = wait(in_flight, timeout=0.2, return_when=FIRST_COMPLETED)
                for fut in done:
                    path, s, e, hits, err = fut.result()
                    q.put(("chunk", path, s, e, hits, err))

                if stop_evt.is_set():
                    for f in in_flight:
                        f.cancel()
                    exhausted = True

        q.put(("done", "Stopped." if stop_evt.is_set() else "Finished."))
    except re.error as e:
        q.put(("done", f"Invalid pattern: {e}"))
    except Exception as e:
        q.put(("done", f"Error: {e}"))


# ----------------------------------------------------------------------- GUI

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PDF Folder Search")
        self.geometry("1100x700")

        self.q = queue.Queue()
        self.stop_evt = threading.Event()
        self.thread = None
        self.page_counts = {}
        self.pages_done = {}
        self.match_counts = {}
        self.total_pages = 0
        self.done_pages = 0
        self.total_hits = 0

        self._build()
        self.after(100, self._poll)

    def _build(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")

        ttk.Label(top, text="Folder:").grid(row=0, column=0, sticky="w")
        self.folder_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.folder_var).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(top, text="Browse…", command=self._browse).grid(row=0, column=2)

        ttk.Label(top, text="Search for:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.word_var = tk.StringVar()
        e = ttk.Entry(top, textvariable=self.word_var)
        e.grid(row=1, column=1, sticky="ew", padx=4, pady=(6, 0))
        e.bind("<Return>", lambda _e: self.start())
        self.start_btn = ttk.Button(top, text="Search", command=self.start)
        self.start_btn.grid(row=1, column=2, pady=(6, 0))
        self.stop_btn = ttk.Button(top, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.grid(row=1, column=3, padx=(4, 0), pady=(6, 0))
        top.columnconfigure(1, weight=1)

        opts = ttk.Frame(self, padding=(8, 0))
        opts.pack(fill="x")
        self.case_var = tk.BooleanVar(value=False)
        self.whole_var = tk.BooleanVar(value=False)
        self.regex_var = tk.BooleanVar(value=False)
        self.sub_var = tk.BooleanVar(value=True)
        self.ocr_var = tk.BooleanVar(value=False)
        for text, var in [("Match case", self.case_var), ("Whole word", self.whole_var),
                          ("Regex", self.regex_var), ("Include subfolders", self.sub_var),
                          ("OCR scanned pages (slower)", self.ocr_var)]:
            ttk.Checkbutton(opts, text=text, variable=var).pack(side="left", padx=(0, 10))

        opts2 = ttk.Frame(self, padding=(8, 4))
        opts2.pack(fill="x")
        ttk.Label(opts2, text="Pages per file per turn:").pack(side="left")
        self.chunk_var = tk.IntVar(value=8)
        ttk.Spinbox(opts2, from_=5, to=10, width=4, textvariable=self.chunk_var).pack(side="left", padx=(4, 16))
        ttk.Label(opts2, text="Parallel workers:").pack(side="left")
        self.workers_var = tk.IntVar(value=max(2, min(8, (os.cpu_count() or 4))))
        ttk.Spinbox(opts2, from_=1, to=32, width=4, textvariable=self.workers_var).pack(side="left", padx=4)
        ttk.Button(opts2, text="Export CSV…", command=self.export_csv).pack(side="right")

        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.pack(fill="x", padx=8, pady=(4, 0))
        self.status_var = tk.StringVar(value="Pick a folder and a word, then press Search.")
        ttk.Label(self, textvariable=self.status_var).pack(fill="x", padx=8, pady=2)

        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, padx=8, pady=6)

        # files overview
        ff = ttk.Frame(paned)
        self.files_tree = ttk.Treeview(ff, columns=("progress", "matches"), height=6)
        self.files_tree.heading("#0", text="File")
        self.files_tree.heading("progress", text="Pages scanned")
        self.files_tree.heading("matches", text="Matches")
        self.files_tree.column("#0", width=600)
        self.files_tree.column("progress", width=120, anchor="center")
        self.files_tree.column("matches", width=80, anchor="center")
        sb = ttk.Scrollbar(ff, orient="vertical", command=self.files_tree.yview)
        self.files_tree.configure(yscrollcommand=sb.set)
        self.files_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        paned.add(ff, weight=1)

        # results
        rf = ttk.Frame(paned)
        self.res_tree = ttk.Treeview(rf, columns=("file", "page", "snippet"), show="headings")
        self.res_tree.heading("file", text="File")
        self.res_tree.heading("page", text="Page")
        self.res_tree.heading("snippet", text="Context")
        self.res_tree.column("file", width=260)
        self.res_tree.column("page", width=60, anchor="center")
        self.res_tree.column("snippet", width=700)
        sb2 = ttk.Scrollbar(rf, orient="vertical", command=self.res_tree.yview)
        self.res_tree.configure(yscrollcommand=sb2.set)
        self.res_tree.pack(side="left", fill="both", expand=True)
        sb2.pack(side="right", fill="y")
        self.res_tree.bind("<Double-1>", self._open_selected)
        paned.add(rf, weight=3)

        ttk.Label(self, text="Double-click a result to open the PDF.").pack(anchor="w", padx=8, pady=(0, 6))

    # ------------------------------------------------------------- actions
    def _browse(self):
        d = filedialog.askdirectory()
        if d:
            self.folder_var.set(d)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        folder = self.folder_var.get().strip()
        word = self.word_var.get()
        if not os.path.isdir(folder):
            messagebox.showwarning("Folder", "Please choose a valid folder.")
            return
        if not word.strip():
            messagebox.showwarning("Search", "Please enter a word or phrase.")
            return

        self.files_tree.delete(*self.files_tree.get_children())
        self.res_tree.delete(*self.res_tree.get_children())
        self.page_counts, self.pages_done, self.match_counts = {}, {}, {}
        self.total_pages = self.done_pages = self.total_hits = 0
        self.progress.configure(value=0, maximum=1)
        self.status_var.set("Scanning folder…")
        self.stop_evt.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

        chunk = max(5, min(10, self.chunk_var.get()))
        workers = max(1, self.workers_var.get())
        self.thread = threading.Thread(
            target=coordinator,
            args=(folder, word, self.case_var.get(), self.whole_var.get(), self.regex_var.get(),
                  self.sub_var.get(), chunk, workers, self.ocr_var.get(), self.q, self.stop_evt),
            daemon=True,
        )
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        self.status_var.set("Stopping…")

    def _poll(self):
        try:
            for _ in range(200):
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _handle(self, msg):
        kind = msg[0]
        folder = self.folder_var.get().strip()
        if kind == "files":
            self.page_counts = msg[1]
            self.total_pages = sum(self.page_counts.values())
            self.progress.configure(maximum=max(1, self.total_pages))
            for p, n in self.page_counts.items():
                self.pages_done[p] = 0
                self.match_counts[p] = 0
                self.files_tree.insert("", "end", iid=p, text=os.path.relpath(p, folder),
                                       values=(f"0 / {n}", 0))
            self.status_var.set(f"Searching {len(self.page_counts)} files, {self.total_pages} pages…")
        elif kind == "skip":
            self.files_tree.insert("", "end", text=os.path.relpath(msg[1], folder),
                                   values=("skipped", msg[2]))
        elif kind == "chunk":
            _, path, s, e, hits, err = msg
            self.pages_done[path] += e - s
            self.done_pages += e - s
            self.match_counts[path] += len(hits)
            self.total_hits += len(hits)
            rel = os.path.relpath(path, folder)
            for page, snippet in hits:
                self.res_tree.insert("", "end", values=(rel, page, snippet), tags=(path,))
            vals = (f"{self.pages_done[path]} / {self.page_counts[path]}"
                    + ("  (errors)" if err else ""), self.match_counts[path])
            self.files_tree.item(path, values=vals)
            self.progress.configure(value=self.done_pages)
            self.status_var.set(
                f"Scanned {self.done_pages}/{self.total_pages} pages — {self.total_hits} matches")
        elif kind == "done":
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.status_var.set(f"{msg[1]}  Scanned {self.done_pages}/{self.total_pages} pages — "
                                f"{self.total_hits} matches")

    def _open_selected(self, _event):
        sel = self.res_tree.selection()
        if not sel:
            return
        path = self.res_tree.item(sel[0], "tags")[0]
        # Row values are (relative file name, page number, snippet)
        page = self.res_tree.item(sel[0], "values")[1]

        try:
            if not os.path.isfile(PDF_READER_EXE):
                messagebox.showerror(
                    "Open",
                    f"pdf_reader.exe not found at:\n{PDF_READER_EXE}\n\n"
                    "Set PDF_READER_EXE at the top of the script.")
                return

            # Command line sent to the exe:  pdf_reader.exe "<file path>" <page number>
            # Change the order or add flags here if your reader expects something
            # different, e.g. [PDF_READER_EXE, "--page", str(page), path]
            cmd = [PDF_READER_EXE, path, str(page)]

            subprocess.Popen(cmd)  # non-blocking: the search window stays usable
        except Exception as e:
            messagebox.showerror("Open", str(e))

    def export_csv(self):
        rows = [self.res_tree.item(i, "values") for i in self.res_tree.get_children()]
        if not rows:
            messagebox.showinfo("Export", "No results to export.")
            return
        f = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if f:
            with open(f, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["File", "Page", "Context"])
                w.writerows(rows)


if __name__ == "__main__":
    mp.freeze_support()  # needed on Windows / when packaged with PyInstaller
    App().mainloop()
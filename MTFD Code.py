#!/usr/bin/env python3
"""
Multithreaded file downloader with a simple GUI.

Uses only the Python standard library (tkinter comes with Python).
Run:  python downloader_gui.py
"""

import os
import threading
import time
import tkinter as tk
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import unquote, urlparse

CHUNK_SIZE = 64 * 1024
USER_AGENT = "Mozilla/5.0 (multithread-downloader)"


# --------------------------------------------------------------------------
# Download engine
# --------------------------------------------------------------------------

class Cancelled(Exception):
    pass


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def make_request(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    return req


def filename_from_url(url):
    name = os.path.basename(unquote(urlparse(url).path))
    return name or "download.bin"


class DownloadJob:
    """Runs one download in background threads; the GUI just reads its state."""

    def __init__(self, url, output, threads, retries=3):
        self.url = url
        self.output = output
        self.threads = max(1, threads)
        self.retries = retries

        self.total = None
        self.done = 0
        self.status = "Starting..."
        self.error = None
        self.finished = False
        self.cancelled = False
        self.start_time = time.time()

        self._lock = threading.Lock()
        self._cancel = threading.Event()

    # -- control ----------------------------------------------------------
    def cancel(self):
        self._cancel.set()

    def _add(self, n):
        with self._lock:
            self.done += n

    def _check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    # -- network ----------------------------------------------------------
    def _probe(self):
        """Return (size, supports_ranges, final_url)."""
        req = make_request(self.url, {"Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            final_url = resp.geturl()
            if resp.status == 206:
                content_range = resp.headers.get("Content-Range", "")
                total = content_range.split("/")[-1] if "/" in content_range else ""
                if total.isdigit():
                    return int(total), True, final_url
            length = resp.headers.get("Content-Length")
            size = int(length) if length and length.isdigit() else None
            return size, False, final_url

    def _download_range(self, url, start, end):
        pos = start
        attempt = 0
        while pos <= end:
            self._check_cancel()
            try:
                req = make_request(url, {"Range": f"bytes={pos}-{end}"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    if resp.status != 206:
                        raise IOError(f"Server ignored range request (HTTP {resp.status})")
                    with open(self.output, "r+b") as f:
                        f.seek(pos)
                        while pos <= end:
                            self._check_cancel()
                            data = resp.read(min(CHUNK_SIZE, end - pos + 1))
                            if not data:
                                raise IOError("Connection closed early")
                            f.write(data)
                            pos += len(data)
                            self._add(len(data))
            except Cancelled:
                raise
            except Exception as exc:
                attempt += 1
                if attempt > self.retries:
                    raise RuntimeError(f"Segment {start}-{end} failed: {exc}")
                time.sleep(min(2 ** attempt, 10))

    def _download_single(self, url):
        req = make_request(url)
        with urllib.request.urlopen(req, timeout=30) as resp:
            with open(self.output, "wb") as f:
                while True:
                    self._check_cancel()
                    data = resp.read(CHUNK_SIZE)
                    if not data:
                        break
                    f.write(data)
                    self._add(len(data))

    # -- main -------------------------------------------------------------
    def run(self):
        try:
            self.status = "Connecting..."
            size, ranged, final_url = self._probe()
            self.total = size
            self._check_cancel()

            if not ranged or not size or self.threads <= 1:
                note = "" if ranged else " (server doesn't support parallel download)"
                self.status = "Downloading with 1 thread" + note
                self.start_time = time.time()
                self._download_single(final_url)
            else:
                n = min(self.threads, size)
                self.status = f"Downloading with {n} threads"
                with open(self.output, "wb") as f:
                    f.truncate(size)
                part = size // n
                ranges = []
                for i in range(n):
                    s = i * part
                    e = size - 1 if i == n - 1 else s + part - 1
                    ranges.append((s, e))
                self.start_time = time.time()
                with ThreadPoolExecutor(max_workers=n) as pool:
                    futures = [pool.submit(self._download_range, final_url, s, e)
                               for s, e in ranges]
                    try:
                        for fut in as_completed(futures):
                            fut.result()
                    except BaseException:
                        self._cancel.set()  # stop the other workers
                        raise
            self.status = "Done"
        except Cancelled:
            self.cancelled = True
            self.status = "Cancelled"
            self._remove_partial()
        except Exception as exc:
            self.error = str(exc)
            self.status = "Failed"
            self._remove_partial()
        finally:
            self.finished = True

    def _remove_partial(self):
        try:
            if os.path.exists(self.output):
                os.remove(self.output)
        except OSError:
            pass


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self._apply_dark_theme()
        self.title("Multithread Downloader")
        self.minsize(520, 260)
        self.job = None

        self.url_var = tk.StringVar()
        self.path_var = tk.StringVar()
        self.threads_var = tk.IntVar(value=8)
        self.status_var = tk.StringVar(value="Paste a direct download link to begin.")
        self.detail_var = tk.StringVar(value="")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
    
    def _apply_dark_theme(self):
        style = ttk.Style(self)

        # Use a theme that allows customization
        style.theme_use("clam")

        bg = "#1e1e1e"
        fg = "#ffffff"
        entry_bg = "#2d2d2d"
        accent = "#909090"

        self.configure(bg=bg)

        style.configure(
            ".",
            background=bg,
            foreground=fg,
            fieldbackground=entry_bg
        )

        style.configure(
            "TFrame",
            background=bg
        )

        style.configure(
            "TLabel",
            background=bg,
            foreground=fg
        )

        style.configure(
            "TButton",
           background="#333333",
           foreground="white",
           borderwidth=1,
           bordercolor="#555555",
           lightcolor="#555555",
           darkcolor="#555555"
        )

        style.map(
            "TButton",
            background=[
                ("active", "#444444"),
                ("pressed", "#555555")
            ]
        )

        style.configure(
            "TEntry",
            fieldbackground="#2d2d2d",
            foreground="white",
            bordercolor="#555555",
            lightcolor="#555555",
            darkcolor="#555555"
        )

        style.configure(
            "TSpinbox",
           fieldbackground="#2d2d2d",
           foreground="white",
           background="#2d2d2d",
           bordercolor="#555555",
           lightcolor="#555555",
           darkcolor="#555555",
           arrowcolor="white",
           arrowsize=15
        )

        style.configure(
            "Horizontal.TProgressbar",
            troughcolor="#2d2d2d",
            background=accent,
            bordercolor="#2d2d2d",
            lightcolor=accent,
            darkcolor=accent
        )
    def _build(self):
        pad = {"padx": 12, "pady": 6}
        frm = ttk.Frame(self, padding=12)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Link").grid(row=0, column=0, sticky="w", **pad)
        self.url_entry = tk.Entry(
            frm,
            textvariable=self.url_var,
            bg="#2d2d2d",
            fg="white",
            insertbackground="white"
        )
        self.url_entry.grid(row=0, column=1, columnspan=2, sticky="ew", **pad)
        self.url_entry.focus()

        ttk.Label(frm, text="Save as").grid(row=1, column=0, sticky="w", **pad)
        self.path_entry = tk.Entry(
            frm,
            textvariable=self.path_var,
            bg="#2d2d2d",
            fg="white",
            insertbackground="white"
        )

        self.path_entry.grid(
            row=1, column=1, sticky="ew", **pad
        )
        self.browse_btn = ttk.Button(frm, text="Browse...", command=self._browse)
        self.browse_btn.grid(row=1, column=2, **pad)

        ttk.Label(frm, text="Threads").grid(row=2, column=0, sticky="w", **pad)
        self.threads_spin = tk.Spinbox(
            frm,
            from_=1,
            to=32,
            width=5,
            textvariable=self.threads_var,
            bg="#2d2d2d",
            fg="white",
            insertbackground="white",   
            buttonbackground="#444444"
        )
        self.threads_spin.grid(row=2, column=1, sticky="w", **pad)

        self.progress = ttk.Progressbar(frm, mode="determinate", maximum=100)
        self.progress.grid(row=3, column=0, columnspan=3, sticky="ew", **pad)

        ttk.Label(frm, textvariable=self.status_var).grid(
            row=4, column=0, columnspan=3, sticky="w", padx=12)
        ttk.Label(frm, textvariable=self.detail_var).grid(
            row=5, column=0, columnspan=3, sticky="w", padx=12)

        btns = ttk.Frame(frm)
        btns.grid(row=6, column=0, columnspan=3, sticky="e", **pad)
        self.cancel_btn = ttk.Button(btns, text="Cancel", command=self._cancel,
                                     state="disabled")
        self.cancel_btn.pack(side="right", padx=(6, 0))
        self.start_btn = ttk.Button(btns, text="Download", command=self._start)
        self.start_btn.pack(side="right")

        self.bind("<Return>", lambda e: self._start())

    # -- actions ----------------------------------------------------------
    def _browse(self):
        initial = filename_from_url(self.url_var.get().strip()) if self.url_var.get().strip() else ""
        path = filedialog.asksaveasfilename(initialfile=initial, title="Save file as")
        if path:
            self.path_var.set(path)

    def _start(self):
        if self.job and not self.job.finished:
            return
        url = self.url_var.get().strip()
        if not url.lower().startswith(("http://", "https://")):
            messagebox.showwarning("Link needed",
                                   "Enter a link starting with http:// or https://")
            return

        output = self.path_var.get().strip()
        if not output:
            downloads = Path.home() / "Downloads"
            folder = downloads if downloads.is_dir() else Path.cwd()
            output = str(folder / filename_from_url(url))
            self.path_var.set(output)

        if os.path.exists(output) and not messagebox.askyesno(
                "Replace file?", f"{os.path.basename(output)} already exists. Replace it?"):
            return

        try:
            threads = int(self.threads_var.get())
        except (tk.TclError, ValueError):
            threads = 8
        threads = max(1, min(threads, 32))

        self.job = DownloadJob(url, output, threads)
        threading.Thread(target=self.job.run, daemon=True).start()

        self._set_running(True)
        self.progress.configure(mode="indeterminate", value=0)
        self.progress.start(12)
        self._poll()

    def _cancel(self):
        if self.job:
            self.job.cancel()
            self.status_var.set("Cancelling...")

    def _set_running(self, running):
        state = "disabled" if running else "normal"
        self.start_btn.configure(state=state)
        self.browse_btn.configure(state=state)
        self.threads_spin.configure(state=state)
        self.url_entry.configure(state=state)
        self.cancel_btn.configure(state="normal" if running else "disabled")

    def _poll(self):
        job = self.job
        done, total = job.done, job.total

        if total:
            if str(self.progress.cget("mode")) != "determinate":
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=100)
            self.progress["value"] = done / total * 100

        elapsed = max(time.time() - job.start_time, 1e-6)
        speed = done / elapsed
        if total:
            self.detail_var.set(f"{fmt_size(done)} of {fmt_size(total)}  -  {fmt_size(speed)}/s")
        elif done:
            self.detail_var.set(f"{fmt_size(done)}  -  {fmt_size(speed)}/s")

        if not job.cancelled:
            self.status_var.set(job.status)

        if job.finished:
            self._finish(job)
        else:
            self.after(100, self._poll)

    def _finish(self, job):
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self._set_running(False)

        if job.error:
            self.progress["value"] = 0
            self.status_var.set("Failed")
            messagebox.showerror("Download failed", job.error)
        elif job.cancelled:
            self.progress["value"] = 0
            self.detail_var.set("")
            self.status_var.set("Cancelled")
        else:
            self.progress["value"] = 100
            self.status_var.set("Done")
            self.detail_var.set(f"Saved to {job.output}")
            messagebox.showinfo("Download complete", f"Saved to:\n{job.output}")

    def _on_close(self):
        if self.job and not self.job.finished:
            if not messagebox.askyesno("Quit", "A download is running. Cancel it and quit?"):
                return
            self.job.cancel()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()


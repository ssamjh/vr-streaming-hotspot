"""Basic window: band/name/password, Start/Stop, Tune/Restore, live status and a log of what the CLI would print."""

import asyncio
import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

import vr_hotspot as hs


class LogWriter:  # stands in for stdout/stderr so every print() from the CLI code lands in the log box
    def __init__(self, q):
        self.q = q

    def write(self, s):
        self.q.put(s)

    def flush(self):
        pass


def summary():
    try:
        profile, mgr = hs.manager()
    except SystemExit as e:
        return str(e.code)
    state = hs.TetheringOperationalState(mgr.tethering_operational_state).name.title()
    backup = hs.backup_info()
    return (f"Hotspot: {state}    Devices: {mgr.client_count}    Sharing: {profile.profile_name}\n"
            f"Driver backup: {f'saved {backup}' if backup else 'none'}")


class App:
    def __init__(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on scaled displays
        except OSError:
            pass
        self.log_q = queue.Queue()
        sys.stdout = sys.stderr = LogWriter(self.log_q)
        self.loop = asyncio.new_event_loop()  # hotspot code is async; it runs here, off the UI thread
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.job = None  # Future of the running hotspot session
        self.done = threading.Event()  # set once that session has fully cleaned up
        self.done.set()
        self.busy = False  # tune/restore in progress

        self.root = root = tk.Tk()
        root.title("VR Streaming Hotspot")
        root.protocol("WM_DELETE_WINDOW", self.close)
        f = ttk.Frame(root, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        self.band, self.ssid, self.password = tk.StringVar(), tk.StringVar(), tk.StringVar()
        bands = self.load_config()
        ttk.Label(f, text="Band").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Combobox(f, textvariable=self.band, values=bands, state="readonly", width=10).grid(row=0, column=1, sticky="w", pady=2)
        ttk.Label(f, text="Name").grid(row=1, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(f, textvariable=self.ssid).grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Label(f, text="Password").grid(row=2, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(f, textvariable=self.password).grid(row=2, column=1, sticky="ew", pady=2)

        b = ttk.Frame(f)
        b.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 4))
        self.start_btn = ttk.Button(b, text="Start", command=self.start, state="normal" if bands else "disabled")
        self.stop_btn = ttk.Button(b, text="Stop", command=self.stop)
        self.tune_btn = ttk.Button(b, text="Tune Wi-Fi driver…", command=lambda: self.tune("tune"))
        self.restore_btn = ttk.Button(b, text="Restore original settings…", command=lambda: self.tune("restore"))
        for w in (self.start_btn, self.stop_btn, self.tune_btn, self.restore_btn):
            w.pack(side="left", padx=(0, 6))

        self.status = tk.StringVar(value=summary())
        ttk.Label(f, textvariable=self.status, justify="left").grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        self.log = tk.Text(f, height=14, width=90, state="disabled", wrap="word")
        self.log.grid(row=5, column=0, columnspan=2, sticky="nsew")
        f.rowconfigure(5, weight=1)
        if not bands:
            print("This Wi-Fi card can't host a 5 or 6 GHz hotspot (or there's no connection to share).")
        self.tick()

    def is_admin(self, why):
        """True if already admin. Otherwise offer to reopen this window as admin; the exe never asks at launch."""
        if ctypes.windll.shell32.IsUserAnAdmin():
            return True
        if messagebox.askyesno("Admin needed", f"{why} needs admin rights. Reopen as admin?"):
            # Nuitka build: sys.executable is a stand-in python.exe, argv[0] is our real exe. From source: reopen the module.
            exe, args = (os.path.abspath(sys.argv[0]), "") if "__compiled__" in globals() else (sys.executable, "-m vr_hotspot")
            if ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, None, 1) > 32:
                self.root.destroy()
        return False

    def load_config(self):
        try:
            _, mgr = hs.manager()
        except SystemExit as e:
            print(e.code)
            return []
        cfg = mgr.get_current_access_point_configuration()
        self.ssid.set(cfg.ssid)
        self.password.set(cfg.passphrase)
        bands = [f"{k} GHz" for k, b in hs.BANDS.items() if cfg.is_band_supported(b)]
        self.band.set(bands[0] if bands else "")
        return bands

    async def guarded(self, coro):  # SystemExit from the CLI code must not take down the event loop
        try:
            await coro
        except SystemExit as e:
            if e.code not in (None, 0):
                print(e.code)
        except asyncio.CancelledError:
            pass
        except Exception:
            traceback.print_exc()
        finally:
            self.done.set()

    def start(self):
        if len(self.password.get()) < 8:
            return messagebox.showerror("Password", "The password needs at least 8 characters.")
        if not self.is_admin("Quieting Wi-Fi scanning while streaming"):
            return
        self.done.clear()
        coro = hs.start(self.band.get().split()[0], self.ssid.get().strip() or None, self.password.get())
        self.job = asyncio.run_coroutine_threadsafe(self.guarded(coro), self.loop)

    def stop(self):
        if not self.done.is_set():
            self.job.cancel()  # start()'s finally restores auto-config and stops the hotspot
        else:
            self.done.clear()
            asyncio.run_coroutine_threadsafe(self.guarded(hs.stop()), self.loop)

    def tune(self, mode):
        text = ("Apply the streaming driver/power settings? Your current settings are backed up first. "
                "The Wi-Fi adapter restarts briefly; reboot afterwards." if mode == "tune" else
                "Put back the settings saved before Tune? The Wi-Fi adapter restarts briefly; reboot afterwards.")
        if not self.is_admin("Changing Wi-Fi driver settings") or not messagebox.askyesno(mode.title(), text):
            return
        self.busy = True

        def work():
            try:
                hs.tune(mode, False)
            except SystemExit as e:
                print(e.code)
            finally:
                self.busy = False

        threading.Thread(target=work, daemon=True).start()

    def tick(self, n=0):
        while not self.log_q.empty():
            self.log.configure(state="normal")
            self.log.insert("end", self.log_q.get())
            self.log.see("end")
            self.log.configure(state="disabled")
        idle = self.done.is_set() and not self.busy
        self.start_btn.configure(state="normal" if idle and self.band.get() else "disabled")
        for w in (self.tune_btn, self.restore_btn):  # driver changes restart the adapter: not while streaming
            w.configure(state="normal" if idle else "disabled")
        if n % 30 == 0:
            self.status.set(summary())
        self.root.after(100, self.tick, n + 1)

    def close(self):  # wait for cleanup so Wi-Fi auto-config is never left switched off
        if self.done.is_set():
            return self.root.destroy()
        self.job.cancel()
        self.root.title("VR Streaming Hotspot (stopping…)")
        self.root.after(200, self.close)

import ast
import ctypes
import os
import subprocess
import sys
import threading
import time
from tkinter import Canvas, Menu as TkMenu, messagebox

import customtkinter as ctk
import psutil
from PIL import Image, ImageDraw, ImageFilter, ImageTk
from pystray import Icon, Menu, MenuItem
from winotify import Notification, audio

import DataStoring as DS
import details
import startup


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """Relaunch the current executable or script with UAC elevation."""
    exe = os.path.abspath(sys.executable)
    exe_name = os.path.basename(exe).lower()
    if exe_name in ("python.exe", "pythonw.exe"):
        script = os.path.abspath(os.path.join(os.path.dirname(__file__), "main.py"))
        params = subprocess.list2cmdline([script, *sys.argv[1:]])
    else:
        params = subprocess.list2cmdline(sys.argv[1:])

    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, os.getcwd(), 1)
    return rc > 32


class MemX:
    def __init__(self, start_minimized=False):
        self.memory_percent = None
        self.clean_lock = threading.Lock()
        self.last_auto_clean = 0.0
        self.gui = Gui(
            on_clean_now=self.clean_now_async,
            on_elevate=self.request_elevation,
            start_minimized=start_minimized,
        )

        threading.Thread(target=self.percent_cleanup, daemon=True).start()
        threading.Thread(target=self.timing_cleanup, daemon=True).start()

    def request_elevation(self):
        if is_admin():
            return
        if relaunch_as_admin():
            self.gui.quit_app()

    def run_cleaner(self):
        if not is_admin():
            return False, None, "Administrator privileges required!"

        with self.clean_lock:
            before_used = psutil.virtual_memory().used
            try:
                subprocess.run(
                    [details.CleanerFileName, details.CleanupKeyword],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except Exception as exc:
                return False, None, str(exc)

            time.sleep(0.2)
            after_used = psutil.virtual_memory().used
            freed_mb = max(0, int((before_used - after_used) / (1024 * 1024)))
            self.last_auto_clean = time.monotonic()
            return True, freed_mb, ""

    def clean_now_async(self, notify_on_no_admin=True):
        if not is_admin():
            if notify_on_no_admin and messagebox.askyesno(
                "Administrator Required",
                "Cleaning standby memory requires Administrator privileges.\n\n"
                "Restart MemX as Administrator now?",
            ):
                self.request_elevation()
            return

        self.gui.set_cleaning_state(True)

        def worker():
            ok, freed_mb, err = self.run_cleaner()
            self.gui.after(0, lambda: self.gui.on_clean_finished(ok, freed_mb, err))

        threading.Thread(target=worker, daemon=True).start()

    def monitor_system(self):
        self._schedule_monitor_tick()
        self.gui.mainloop()

    def _schedule_monitor_tick(self):
        if not self.gui.winfo_exists():
            return
        try:
            memory = psutil.virtual_memory()
            self.memory_percent = memory.percent
            total_gb = memory.total / (1024 ** 3)
            used_gb = memory.used / (1024 ** 3)
            avail_gb = memory.available / (1024 ** 3)
            self.gui.update_memory_stats(used_gb, total_gb, avail_gb, memory.percent)
        except Exception:
            pass
        self.gui.after(1000, self._schedule_monitor_tick)

    def percent_cleanup(self):
        while True:
            time.sleep(1.0)
            try:
                if not self.gui.percent_enabled or self.memory_percent is None:
                    continue
                if time.monotonic() - self.last_auto_clean < 5.0:
                    continue
                threshold = int(self.gui.percent_value.replace("%", "").strip())
                if self.memory_percent >= threshold:
                    if self.gui.notify_enabled:
                        self.gui.notification(
                            details.applicationName,
                            f"RAM reached {int(self.memory_percent)}% — cleaning memory.",
                            "OK",
                        )
                    self.run_cleaner()
            except Exception:
                pass

    def timing_cleanup(self):
        elapsed = 0.0
        last_interval = None
        while True:
            time.sleep(1.0)
            try:
                if not self.gui.period_enabled:
                    elapsed = 0.0
                    last_interval = None
                    continue

                minutes = float(self.gui.period_value.split()[0])
                interval_sec = max(60.0, minutes * 60.0)
                if last_interval != interval_sec:
                    elapsed = 0.0
                    last_interval = interval_sec

                elapsed += 1.0
                if elapsed >= interval_sec:
                    elapsed = 0.0
                    if self.gui.notify_enabled:
                        self.gui.notification(
                            details.applicationName,
                            f"Scheduled cleanup ({int(minutes)} min) — cleaning memory.",
                            "OK",
                        )
                    self.run_cleaner()
            except Exception:
                elapsed = 0.0


class Gui(ctk.CTk):
    FONT_FAMILY = "Segoe UI"
    WIN_W = 256
    WIN_H = 192

    PERIOD_OPTIONS = ["5 m", "10 m", "15 m", "20 m", "30 m", "40 m", "45 m", "60 m"]
    PERCENT_OPTIONS = ["10 %", "20 %", "30 %", "40 %", "50 %", "60 %", "70 %", "80 %", "90 %", "100 %"]

    def __init__(self, on_clean_now, on_elevate, start_minimized=False, **kwargs):
        super().__init__(**kwargs)
        self.on_clean_now = on_clean_now
        self.on_elevate = on_elevate
        self._closing = False
        self._photos = {}  # Retain PhotoImage references so Tk never GCs them

        # State
        self.period_enabled = False
        self.percent_enabled = False
        self.notify_enabled = True
        self.startup_enabled = False
        self.period_value = "10 m"
        self.percent_value = "80 %"
        self._cleaning = False
        self._clean_btn_hovered = False
        self._clean_btn_text = "⚡ Clean Now"

        ctk.set_appearance_mode("dark")
        self.bg_dark = "#050c18"
        self.accent_primary = "#00d9e8"
        self.accent_light = "#42efff"
        self.text_primary = "#f2f8ff"
        self.text_secondary = "#95b2cf"
        self.text_muted = "#6381a1"

        self.title(details.applicationName)
        self.configure(fg_color=self.bg_dark)
        self.resizable(False, False)
        self.iconbitmap(os.path.join(details.imgsPath, "memx.ico"))
        self.attributes("-alpha", 0.93)
        self._apply_window_glass_style()

        # System tray icon
        with Image.open(os.path.join(details.imgsPath, "memx.png")) as img:
            img.load()
            tray_image = img.copy()

        self.SystemTray = Icon(
            details.applicationName,
            tray_image,
            details.applicationName,
            menu=Menu(
                MenuItem(f"Show {details.applicationName}", self._tray_show, default=True),
                MenuItem("Clean Now", self._tray_clean),
                Menu.SEPARATOR,
                MenuItem(f"Exit {details.applicationName}", self._tray_exit),
            ),
        )
        threading.Thread(target=self.SystemTray.run, daemon=True).start()

        # DPI scale
        self.scale = float(self._get_window_scaling())
        self._s = lambda v: round(v * self.scale)
        px_w, px_h = self._s(self.WIN_W), self._s(self.WIN_H)

        backdrop_pil = self._build_glass_backdrop(self.WIN_W, self.WIN_H, self.scale)
        self._photos["backdrop"] = ImageTk.PhotoImage(backdrop_pil)

        self.canvas = Canvas(
            self,
            width=px_w,
            height=px_h,
            highlightthickness=0,
            bd=0,
            bg=self.bg_dark,
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, image=self._photos["backdrop"], anchor="nw")

        # ── RAM Glass Card (x: 8..248, y: 8..70) ────────────────────
        self.txt_used = self.canvas.create_text(
            self._s(18),
            self._s(33),
            text="0.00 GB",
            fill=self.text_primary,
            font=(self.FONT_FAMILY, 15, "bold"),
            anchor="sw",
        )
        self.txt_total = self.canvas.create_text(
            self._s(96),
            self._s(31),
            text="/ 0.00 GB",
            fill=self.text_secondary,
            font=(self.FONT_FAMILY, 8),
            anchor="sw",
        )

        self.pct_pill_id = self._draw_rounded_pill(
            "pct_pill", 206, 15, 238, 33, 6, (11, 49, 64, 210), (38, 130, 160, 190)
        )
        self.txt_percent = self.canvas.create_text(
            self._s(222),
            self._s(24),
            text="0%",
            fill=self.accent_primary,
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="center",
        )

        # Progress bar track & dynamic fill
        self.bar_x1, self.bar_y1, self.bar_x2, self.bar_y2 = 18, 40, 238, 45
        self._draw_rounded_pill(
            "bar_track", self.bar_x1, self.bar_y1, self.bar_x2, self.bar_y2, 2.5, (6, 18, 32, 220)
        )
        self.bar_fill_item = None

        self.txt_free = self.canvas.create_text(
            self._s(18),
            self._s(58),
            text="Free: 0.00 GB",
            fill=self.text_secondary,
            font=(self.FONT_FAMILY, 8),
            anchor="w",
        )
        self.txt_auto = self.canvas.create_text(
            self._s(238),
            self._s(58),
            text="Auto: Off",
            fill=self.text_muted,
            font=(self.FONT_FAMILY, 8),
            anchor="e",
        )

        # ── Side-by-Side Glass Control Tiles (y: 75..124) ───────────
        # Left tile: Interval (x: 8..125)
        self.canvas.create_text(
            self._s(17),
            self._s(88),
            text="Interval",
            fill=self.text_primary,
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self.period_switch_item = self._create_glass_switch(
            key="period_sw",
            x=116,
            y=88,
            on_toggle=self._toggle_period,
        )
        self.period_drop_item, self.period_drop_txt = self._create_glass_dropdown(
            key="period_dd",
            x1=17,
            y1=99,
            x2=116,
            y2=118,
            initial=self.period_value,
            options=self.PERIOD_OPTIONS,
            on_select=self._select_period,
        )

        # Right tile: Threshold (x: 131..248)
        self.canvas.create_text(
            self._s(140),
            self._s(88),
            text="Threshold",
            fill=self.text_primary,
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self.percent_switch_item = self._create_glass_switch(
            key="percent_sw",
            x=239,
            y=88,
            on_toggle=self._toggle_percent,
        )
        self.percent_drop_item, self.percent_drop_txt = self._create_glass_dropdown(
            key="percent_dd",
            x1=140,
            y1=99,
            x2=239,
            y2=118,
            initial=self.percent_value,
            options=self.PERCENT_OPTIONS,
            on_select=self._select_percent,
        )

        # ── Glass Action Button (x: 8..248, y: 129..158) ────────────
        self.clean_btn_item, self.clean_btn_txt_item = self._create_clean_button(
            x1=8, y1=129, x2=248, y2=158
        )

        # ── Footer Glass Bar (x: 8..248, y: 163..186) ───────────────
        self.startup_cb_item = self._create_glass_checkbox(
            key="startup_cb",
            cx=21,
            cy=174,
            label="Startup",
            label_x=33,
            on_toggle=self._toggle_startup,
        )

        admin = is_admin()
        badge_fill = (10, 48, 62, 215) if admin else (46, 36, 16, 215)
        badge_border = (32, 128, 154, 190) if admin else (112, 88, 36, 190)
        badge_fg = self.accent_primary if admin else "#f5b942"
        badge_text = "● ADMIN" if admin else "● Elevate"
        self.admin_badge_item = self._draw_rounded_pill(
            "admin_badge", 99, 166, 159, 183, 8, badge_fill, badge_border
        )
        self.admin_badge_txt = self.canvas.create_text(
            self._s(129),
            self._s(174),
            text=badge_text,
            fill=badge_fg,
            font=(self.FONT_FAMILY, 8, "bold"),
            anchor="center",
        )
        if not admin:
            for item in (self.admin_badge_item, self.admin_badge_txt):
                self.canvas.tag_bind(item, "<Button-1>", lambda _e: self.on_elevate())
                self.canvas.tag_bind(item, "<Enter>", lambda _e: self.canvas.config(cursor="hand2"))
                self.canvas.tag_bind(item, "<Leave>", lambda _e: self.canvas.config(cursor=""))

        self.notify_cb_item = self._create_glass_checkbox(
            key="notify_cb",
            cx=193,
            cy=174,
            label="Notify",
            label_x=205,
            on_toggle=self._toggle_notify,
        )

        # Load persisted config & startup task state
        self._load_config()
        if startup.check_startup_exists():
            self.startup_enabled = True
            self._refresh_checkbox("startup_cb", self.startup_cb_item, True)
            if admin:
                startup.sync_startup_path()

        self.protocol("WM_DELETE_WINDOW", self.withdraw)

        # Exact compact window sizing & center positioning
        self.update_idletasks()
        self.minsize(self.WIN_W, self.WIN_H)
        self.maxsize(self.WIN_W, self.WIN_H)
        x_pos = int((self.winfo_screenwidth() - self.WIN_W) / 2)
        y_pos = int((self.winfo_screenheight() - self.WIN_H) / 2) - 40
        self.geometry(f"{self.WIN_W}x{self.WIN_H}+{x_pos}+{y_pos}")

        if start_minimized:
            self.withdraw()

    # ── 2x Supersampled PIL Glass Rendering Helpers ─────────────────
    def _build_glass_backdrop(self, w, h, scale):
        aa = 2
        cw, ch = round(w * scale * aa), round(h * scale * aa)
        k = scale * aa

        base = Image.new("RGBA", (cw, ch), (5, 12, 24, 255))
        grad = ImageDraw.Draw(base)
        for y in range(ch):
            t = y / max(1, ch - 1)
            r = int(4 + 5 * (1 - abs(t - 0.45) * 1.8))
            g = int(11 + 14 * (1 - abs(t - 0.45) * 1.6))
            b = int(23 + 22 * (1 - abs(t - 0.45) * 1.5))
            grad.line([(0, y), (cw, y)], fill=(max(3, r), max(8, g), max(18, b), 255))

        orbs = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        od = ImageDraw.Draw(orbs)
        od.ellipse(
            [round(-28 * k), round(-24 * k), round(128 * k), round(114 * k)],
            fill=(0, 212, 232, 135),
        )
        od.ellipse(
            [round(135 * k), round(18 * k), round(292 * k), round(165 * k)],
            fill=(0, 155, 225, 145),
        )
        od.ellipse(
            [round(65 * k), round(85 * k), round(195 * k), round(200 * k)],
            fill=(0, 217, 232, 95),
        )
        od.ellipse(
            [round(-25 * k), round(118 * k), round(115 * k), round(218 * k)],
            fill=(18, 95, 185, 120),
        )
        orbs = orbs.filter(ImageFilter.GaussianBlur(radius=round(25 * k)))
        scene = Image.alpha_composite(base, orbs)
        frosted_src = scene.filter(ImageFilter.GaussianBlur(radius=round(14 * k)))

        def add_glass_panel(x1, y1, x2, y2, radius=11, fill_rgba=(11, 27, 46, 168)):
            nonlocal scene
            px1, py1, px2, py2 = round(x1 * k), round(y1 * k), round(x2 * k), round(y2 * k)
            rad = round(radius * k)

            shadow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            sd = ImageDraw.Draw(shadow)
            sd.rounded_rectangle(
                [px1, py1 + round(2 * k), px2, py2 + round(3 * k)],
                radius=rad,
                fill=(0, 3, 10, 115),
            )
            shadow = shadow.filter(ImageFilter.GaussianBlur(radius=round(4 * k)))
            scene = Image.alpha_composite(scene, shadow)

            mask = Image.new("L", (cw, ch), 0)
            ImageDraw.Draw(mask).rounded_rectangle([px1, py1, px2, py2], radius=rad, fill=255)

            tint = Image.new("RGBA", (cw, ch), fill_rgba)
            glass_layer = Image.alpha_composite(frosted_src, tint)

            sheen = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            shd = ImageDraw.Draw(sheen)
            sheen_h = max(1, round((py2 - py1) * 0.42))
            for sy in range(sheen_h):
                alpha = int(18 * (1 - sy / sheen_h))
                shd.line([(px1, py1 + sy), (px2, py1 + sy)], fill=(185, 235, 255, alpha))
            glass_layer = Image.alpha_composite(glass_layer, sheen)

            scene = Image.composite(glass_layer, scene, mask)

            rim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            rd = ImageDraw.Draw(rim)
            rd.rounded_rectangle(
                [px1, py1, px2, py2],
                radius=rad,
                outline=(110, 210, 245, 78),
                width=max(1, round(1 * k)),
            )
            rd.line(
                [(px1 + rad, py1 + round(1 * k)), (px2 - rad, py1 + round(1 * k))],
                fill=(185, 245, 255, 95),
                width=max(1, round(1 * k)),
            )
            scene = Image.alpha_composite(scene, rim)

        add_glass_panel(8, 8, 248, 70, radius=11, fill_rgba=(11, 27, 46, 166))
        add_glass_panel(8, 75, 125, 124, radius=10, fill_rgba=(11, 27, 46, 166))
        add_glass_panel(131, 75, 248, 124, radius=10, fill_rgba=(11, 27, 46, 166))
        add_glass_panel(8, 163, 248, 186, radius=8, fill_rgba=(10, 24, 42, 175))

        return scene.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS).convert("RGB")

    def _draw_rounded_pill(self, key, x1, y1, x2, y2, radius, fill_rgba, outline_rgba=None):
        w, h = max(1, self._s(x2 - x1)), max(1, self._s(y2 - y1))
        aa = 2
        img = Image.new("RGBA", (w * aa, h * aa), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [0, 0, w * aa - 1, h * aa - 1],
            radius=max(1, round(radius * self.scale * aa)),
            fill=fill_rgba,
            outline=outline_rgba,
            width=max(1, round(self.scale * aa)) if outline_rgba else 0,
        )
        self._photos[key] = ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.LANCZOS))
        return self.canvas.create_image(self._s(x1), self._s(y1), image=self._photos[key], anchor="nw")

    # ── Custom Glass Switch ─────────────────────────────────────────
    def _render_switch_photo(self, enabled):
        w, h = self._s(30), self._s(16)
        aa = 2
        sw, sh = w * aa, h * aa
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        track_fill = (0, 217, 232, 235) if enabled else (18, 42, 68, 220)
        track_outline = (115, 244, 255, 190) if enabled else (58, 102, 142, 170)
        d.rounded_rectangle(
            [0, 0, sw - 1, sh - 1],
            radius=sh // 2,
            fill=track_fill,
            outline=track_outline,
            width=max(1, round(self.scale * aa)),
        )

        pad = round(2.2 * self.scale * aa)
        thumb_d = sh - pad * 2
        tx = (sw - pad - thumb_d) if enabled else pad
        d.ellipse([tx, pad, tx + thumb_d, pad + thumb_d], fill=(244, 250, 255, 255))
        return ImageTk.PhotoImage(img.resize((w, h), Image.Resampling.LANCZOS))

    def _create_glass_switch(self, key, x, y, on_toggle):
        self._photos[key] = self._render_switch_photo(False)
        item = self.canvas.create_image(
            self._s(x), self._s(y), image=self._photos[key], anchor="e"
        )
        self.canvas.tag_bind(item, "<Button-1>", lambda _e: on_toggle())
        self.canvas.tag_bind(item, "<Enter>", lambda _e: self.canvas.config(cursor="hand2"))
        self.canvas.tag_bind(item, "<Leave>", lambda _e: self.canvas.config(cursor=""))
        return item

    def _refresh_switch(self, key, item, enabled):
        self._photos[key] = self._render_switch_photo(enabled)
        self.canvas.itemconfigure(item, image=self._photos[key])

    # ── Custom Glass Dropdown Pill ──────────────────────────────────
    def _render_dropdown_photo(self, w, h, hovered=False):
        pw, ph = self._s(w), self._s(h)
        aa = 2
        sw, sh = pw * aa, ph * aa
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        fill = (24, 52, 82, 220) if hovered else (16, 38, 62, 205)
        outline = (86, 178, 224, 165) if hovered else (56, 108, 152, 130)
        d.rounded_rectangle(
            [0, 0, sw - 1, sh - 1],
            radius=round(6 * self.scale * aa),
            fill=fill,
            outline=outline,
            width=max(1, round(self.scale * aa)),
        )

        # Clean vector chevron on right side
        cx = sw - round(11 * self.scale * aa)
        cy = sh // 2 - round(1 * self.scale * aa)
        arm = round(3.2 * self.scale * aa)
        d.line(
            [(cx - arm, cy), (cx, cy + arm), (cx + arm, cy)],
            fill=(155, 205, 238, 235),
            width=max(2, round(1.5 * self.scale * aa)),
            joint="curve",
        )
        return ImageTk.PhotoImage(img.resize((pw, ph), Image.Resampling.LANCZOS))

    def _create_glass_dropdown(self, key, x1, y1, x2, y2, initial, options, on_select):
        w, h = x2 - x1, y2 - y1
        self._photos[key] = self._render_dropdown_photo(w, h, hovered=False)
        bg_item = self.canvas.create_image(
            self._s(x1), self._s(y1), image=self._photos[key], anchor="nw"
        )
        txt_item = self.canvas.create_text(
            self._s(x1 + 10),
            self._s((y1 + y2) / 2),
            text=initial,
            fill=self.text_primary,
            font=(self.FONT_FAMILY, 9, "bold"),
            anchor="w",
        )

        menu = TkMenu(
            self,
            tearoff=0,
            bg="#0e2238",
            fg=self.text_primary,
            activebackground="#00b8c9",
            activeforeground="#04161f",
            bd=1,
            relief="solid",
            font=(self.FONT_FAMILY, 9),
        )
        for val in options:
            menu.add_command(label=f"  {val}  ", command=lambda v=val: on_select(v))

        def open_menu(_e):
            rx = self.winfo_rootx() + self._s(x1)
            ry = self.winfo_rooty() + self._s(y2 + 2)
            try:
                menu.tk_popup(rx, ry)
            finally:
                menu.grab_release()

        def set_hover(state):
            self._photos[key] = self._render_dropdown_photo(w, h, hovered=state)
            self.canvas.itemconfigure(bg_item, image=self._photos[key])
            self.canvas.config(cursor="hand2" if state else "")

        for item in (bg_item, txt_item):
            self.canvas.tag_bind(item, "<Button-1>", open_menu)
            self.canvas.tag_bind(item, "<Enter>", lambda _e: set_hover(True))
            self.canvas.tag_bind(item, "<Leave>", lambda _e: set_hover(False))

        return bg_item, txt_item

    # ── Custom Glass Primary Action Button ──────────────────────────
    def _render_clean_button_photo(self, w, h, hovered=False, disabled=False):
        pw, ph = self._s(w), self._s(h)
        aa = 2
        sw, sh = pw * aa, ph * aa
        rad = round(8 * self.scale * aa)

        btn = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(btn)
        for y in range(sh):
            t = y / max(1, sh - 1)
            if disabled:
                c = (18, 90, 105, 220)
            elif hovered:
                c = (int(40 - 30 * t), int(238 - 30 * t), int(252 - 22 * t), 245)
            else:
                c = (int(12 - 12 * t), int(226 - 36 * t), int(242 - 30 * t), 240)
            d.line([(0, y), (sw, y)], fill=c)

        mask = Image.new("L", (sw, sh), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, sw - 1, sh - 1], radius=rad, fill=255)
        out = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        out.paste(btn, (0, 0), mask)

        od = ImageDraw.Draw(out)
        od.rounded_rectangle(
            [0, 0, sw - 1, sh - 1],
            radius=rad,
            outline=(140, 248, 255, 195 if not disabled else 90),
            width=max(1, round(self.scale * aa)),
        )
        return ImageTk.PhotoImage(out.resize((pw, ph), Image.Resampling.LANCZOS))

    def _create_clean_button(self, x1, y1, x2, y2):
        w, h = x2 - x1, y2 - y1
        self._clean_btn_dims = (w, h)
        self._photos["clean_btn"] = self._render_clean_button_photo(w, h)
        bg_item = self.canvas.create_image(
            self._s(x1), self._s(y1), image=self._photos["clean_btn"], anchor="nw"
        )
        txt_item = self.canvas.create_text(
            self._s((x1 + x2) / 2),
            self._s((y1 + y2) / 2),
            text=self._clean_btn_text,
            fill="#04161f",
            font=(self.FONT_FAMILY, 10, "bold"),
            anchor="center",
        )

        def on_click(_e):
            if not self._cleaning:
                self.on_clean_now()

        def set_hover(state):
            self._clean_btn_hovered = state
            if not self._cleaning:
                self._photos["clean_btn"] = self._render_clean_button_photo(w, h, hovered=state)
                self.canvas.itemconfigure(bg_item, image=self._photos["clean_btn"])
            self.canvas.config(cursor="hand2" if (state and not self._cleaning) else "")

        for item in (bg_item, txt_item):
            self.canvas.tag_bind(item, "<Button-1>", on_click)
            self.canvas.tag_bind(item, "<Enter>", lambda _e: set_hover(True))
            self.canvas.tag_bind(item, "<Leave>", lambda _e: set_hover(False))

        return bg_item, txt_item

    # ── Custom Glass Checkbox ───────────────────────────────────────
    def _render_checkbox_photo(self, checked):
        size = self._s(14)
        aa = 2
        s = size * aa
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        fill = (0, 217, 232, 240) if checked else (14, 34, 56, 210)
        outline = (120, 244, 255, 200) if checked else (68, 118, 162, 180)
        d.rounded_rectangle(
            [0, 0, s - 1, s - 1],
            radius=round(4 * self.scale * aa),
            fill=fill,
            outline=outline,
            width=max(1, round(self.scale * aa)),
        )
        if checked:
            pts = [
                (round(s * 0.24), round(s * 0.52)),
                (round(s * 0.43), round(s * 0.72)),
                (round(s * 0.76), round(s * 0.30)),
            ]
            d.line(pts, fill=(4, 22, 31, 255), width=max(2, round(1.8 * self.scale * aa)), joint="curve")
        return ImageTk.PhotoImage(img.resize((size, size), Image.Resampling.LANCZOS))

    def _create_glass_checkbox(self, key, cx, cy, label, label_x, on_toggle):
        self._photos[key] = self._render_checkbox_photo(False)
        cb_item = self.canvas.create_image(
            self._s(cx), self._s(cy), image=self._photos[key], anchor="center"
        )
        lbl_item = self.canvas.create_text(
            self._s(label_x),
            self._s(cy),
            text=label,
            fill=self.text_secondary,
            font=(self.FONT_FAMILY, 9),
            anchor="w",
        )
        for item in (cb_item, lbl_item):
            self.canvas.tag_bind(item, "<Button-1>", lambda _e: on_toggle())
            self.canvas.tag_bind(item, "<Enter>", lambda _e: self.canvas.config(cursor="hand2"))
            self.canvas.tag_bind(item, "<Leave>", lambda _e: self.canvas.config(cursor=""))
        return cb_item

    def _refresh_checkbox(self, key, item, checked):
        self._photos[key] = self._render_checkbox_photo(checked)
        self.canvas.itemconfigure(item, image=self._photos[key])

    # ── Control Handlers & Config Persistence ───────────────────────
    def _toggle_period(self):
        self.period_enabled = not self.period_enabled
        self._refresh_switch("period_sw", self.period_switch_item, self.period_enabled)
        self._sync_cached_state()
        self.save_config()

    def _toggle_percent(self):
        self.percent_enabled = not self.percent_enabled
        self._refresh_switch("percent_sw", self.percent_switch_item, self.percent_enabled)
        self._sync_cached_state()
        self.save_config()

    def _select_period(self, value):
        self.period_value = value
        self.canvas.itemconfigure(self.period_drop_txt, text=value)
        self._sync_cached_state()
        self.save_config()

    def _select_percent(self, value):
        self.percent_value = value
        self.canvas.itemconfigure(self.percent_drop_txt, text=value)
        self._sync_cached_state()
        self.save_config()

    def _toggle_notify(self):
        self.notify_enabled = not self.notify_enabled
        self._refresh_checkbox("notify_cb", self.notify_cb_item, self.notify_enabled)
        self.save_config()

    def _toggle_startup(self):
        if not is_admin():
            actual = startup.check_startup_exists()
            self.startup_enabled = actual
            self._refresh_checkbox("startup_cb", self.startup_cb_item, actual)
            if messagebox.askyesno(
                "Administrator Required",
                "Configuring Windows Startup with Admin privileges requires running MemX as Administrator.\n\n"
                "Restart MemX as Administrator now?",
            ):
                self.on_elevate()
            return

        want_startup = not self.startup_enabled
        if want_startup:
            ok, err = startup.add_to_startup()
            if ok:
                self.startup_enabled = True
            else:
                messagebox.showerror("Startup Error", f"Could not enable Windows startup:\n{err}")
        else:
            ok, err = startup.remove_startup()
            if ok:
                self.startup_enabled = False
            else:
                messagebox.showerror("Startup Error", f"Could not disable Windows startup:\n{err}")

        self._refresh_checkbox("startup_cb", self.startup_cb_item, self.startup_enabled)

    def _load_config(self):
        loaded = False
        if DS.check_registry_value(DS.key_name):
            raw = DS.read_from_registry(DS.key_name)
            try:
                data = ast.literal_eval(raw)
                if isinstance(data, dict):
                    if data.get("percent"):
                        self.percent_value = data["percent"]
                    self.percent_enabled = bool(data.get("enable_percent"))
                    if data.get("period"):
                        self.period_value = data["period"]
                    self.period_enabled = bool(data.get("enable_period"))
                    self.notify_enabled = bool(data.get("notifications", True))
                    loaded = True
            except Exception:
                pass

        self.canvas.itemconfigure(self.period_drop_txt, text=self.period_value)
        self.canvas.itemconfigure(self.percent_drop_txt, text=self.percent_value)
        self._refresh_switch("period_sw", self.period_switch_item, self.period_enabled)
        self._refresh_switch("percent_sw", self.percent_switch_item, self.percent_enabled)
        self._refresh_checkbox("notify_cb", self.notify_cb_item, self.notify_enabled)
        self._sync_cached_state()
        if not loaded:
            self.save_config()

    def _sync_cached_state(self):
        active = []
        if self.period_enabled:
            active.append(self.period_value)
        if self.percent_enabled:
            active.append(f"≥{self.percent_value}")
        if active:
            self.canvas.itemconfigure(
                self.txt_auto,
                text="Auto: " + " · ".join(active),
                fill=self.accent_primary,
            )
        else:
            self.canvas.itemconfigure(self.txt_auto, text="Auto: Off", fill=self.text_muted)

    def save_config(self):
        save_data = {
            "period": self.period_value,
            "enable_period": int(self.period_enabled),
            "percent": self.percent_value,
            "enable_percent": int(self.percent_enabled),
            "notifications": self.notify_enabled,
        }
        DS.write_to_registry(DS.key_name, str(save_data))

    def update_memory_stats(self, used_gb, total_gb, avail_gb, percent):
        self.canvas.itemconfigure(self.txt_used, text=f"{used_gb:.2f} GB")
        bbox = self.canvas.bbox(self.txt_used)
        if bbox:
            self.canvas.coords(self.txt_total, bbox[2] + self._s(5), self._s(31))
        self.canvas.itemconfigure(self.txt_total, text=f"/ {total_gb:.2f} GB")
        self.canvas.itemconfigure(self.txt_free, text=f"Free: {avail_gb:.2f} GB")
        self.canvas.itemconfigure(self.txt_percent, text=f"{int(percent)}%")

        if percent < 60:
            fg, pill_rgba, pill_outline, bar_rgba = (
                self.accent_primary,
                (11, 49, 64, 210),
                (38, 130, 160, 190),
                (0, 217, 232, 245),
            )
        elif percent < 80:
            fg, pill_rgba, pill_outline, bar_rgba = (
                "#f5b942",
                (41, 34, 18, 210),
                (112, 88, 36, 190),
                (245, 185, 66, 245),
            )
        else:
            fg, pill_rgba, pill_outline, bar_rgba = (
                "#ff5268",
                (46, 18, 27, 210),
                (128, 42, 66, 190),
                (255, 82, 104, 245),
            )

        self.canvas.itemconfigure(self.txt_percent, fill=fg)
        new_pill = self._draw_rounded_pill("pct_pill", 206, 15, 238, 33, 6, pill_rgba, pill_outline)
        self.canvas.delete(self.pct_pill_id)
        self.pct_pill_id = new_pill
        self.canvas.tag_raise(self.txt_percent)

        total_w = self.bar_x2 - self.bar_x1
        fill_w = max(6, round(total_w * (max(0.0, min(100.0, percent)) / 100.0)))
        new_bar = self._draw_rounded_pill(
            "bar_fill", self.bar_x1, self.bar_y1, self.bar_x1 + fill_w, self.bar_y2, 2.5, bar_rgba
        )
        if self.bar_fill_item is not None:
            self.canvas.delete(self.bar_fill_item)
        self.bar_fill_item = new_bar

    def _apply_window_glass_style(self):
        """Apply Windows 10/11 dark caption & glass frame styling via DWM."""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            dwmapi = ctypes.windll.dwmapi
            dark = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            caption_color = ctypes.c_int(0x00180C05)
            dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color))
            border_color = ctypes.c_int(0x007D5726)
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color))
        except Exception:
            pass

    def set_cleaning_state(self, cleaning):
        self._cleaning = cleaning
        w, h = self._clean_btn_dims
        self._photos["clean_btn"] = self._render_clean_button_photo(
            w, h, hovered=self._clean_btn_hovered and not cleaning, disabled=cleaning
        )
        self.canvas.itemconfigure(self.clean_btn_item, image=self._photos["clean_btn"])
        self.canvas.itemconfigure(
            self.clean_btn_txt_item,
            text="Cleaning..." if cleaning else "⚡ Clean Now",
            fill="#9ad9e2" if cleaning else "#04161f",
        )

    def on_clean_finished(self, ok, freed_mb, err):
        if ok:
            self._cleaning = False
            w, h = self._clean_btn_dims
            self._photos["clean_btn"] = self._render_clean_button_photo(w, h, hovered=self._clean_btn_hovered)
            self.canvas.itemconfigure(self.clean_btn_item, image=self._photos["clean_btn"])
            label = f"✓ Freed {freed_mb} MB" if freed_mb > 0 else "✓ Memory Cleaned"
            self.canvas.itemconfigure(self.clean_btn_txt_item, text=label, fill="#04161f")
            self.after(2000, lambda: self.set_cleaning_state(False))
        else:
            self.set_cleaning_state(False)
            if err:
                messagebox.showerror("Cleanup Error", err)

    def _tray_show(self, icon=None, item=None):
        self.after(0, self.show_window)

    def _tray_clean(self, icon=None, item=None):
        self.after(0, lambda: self.on_clean_now(notify_on_no_admin=False))

    def _tray_exit(self, icon=None, item=None):
        self.after(0, self.quit_app)

    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def quit_app(self):
        if self._closing:
            return
        self._closing = True
        try:
            self.SystemTray.stop()
        except Exception:
            pass
        self.destroy()

    def notification(self, title, msg, button_label):
        try:
            toaster = Notification(
                icon=os.path.join(details.imgsPath, "memx.png"),
                app_id=details.applicationName,
                title=title,
                msg=msg,
                duration="short",
            )
            toaster.set_audio(audio.Default, loop=False)
            toaster.add_actions(label=button_label)
            toaster.show()
        except Exception:
            pass


if __name__ == "__main__":
    minimized = "--minimized" in sys.argv[1:]
    MemX(start_minimized=minimized).monitor_system()

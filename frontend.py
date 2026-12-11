"""Desktop interface for AttendancePro v3.0 (RBAC, Embedded Camera, Liveness & Campus Guard)."""

import csv
import ctypes
import datetime
import gc
import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import numpy as np
from PIL import Image, ImageTk
from scipy.interpolate import make_interp_spline

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

C = {
    "sidebar": "#050505",
    "main": "#0A0A0B",
    "card": "#111113",
    "purple": "#8B5CF6",
    "purple2": "#7C3AED",
    "white": "#F8FAFC",
    "muted": "#94A3B8",
    "border": "#27272A",
    "border2": "#3F3F46",
    "gold": "#FBBF24",
    "red": "#EF4444",
    "green": "#10B981",
    "blue": "#3B82F6",
}

APP = "AttendancePro"
VER = "3.0"

BIG = ("Segoe UI", 26, "bold")
HEAD = ("Segoe UI", 16, "bold")
BODY = ("Segoe UI", 13)
BOLD = ("Segoe UI", 12, "bold")
SMALL = ("Segoe UI", 11)
TINY = ("Segoe UI", 10)

ROLE_LABELS = {
    "super_admin": "Principal (Super Admin)",
    "admin": "Teacher (Admin)",
    "user": "Student (Read-Only)",
}


def _tint(hex_color, alpha=0.15, bg="#111113"):
    r1, g1, b1 = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    r2, g2, b2 = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
    return "#{:02x}{:02x}{:02x}".format(
        int(r1 * alpha + r2 * (1 - alpha)),
        int(g1 * alpha + g2 * (1 - alpha)),
        int(b1 * alpha + b2 * (1 - alpha)),
    )


class Btn(ctk.CTkButton):
    def __init__(self, parent, **kw):
        kw.setdefault("height", 38)
        kw.setdefault("fg_color", C["purple"])
        kw.setdefault("hover_color", C["purple2"])
        kw.setdefault("text_color", "#FFFFFF")
        kw.setdefault("text_color_disabled", "#CBD5E1")
        kw.setdefault("font", ("Segoe UI", 13, "bold"))
        super().__init__(parent, corner_radius=8, **kw)


class GhostBtn(ctk.CTkButton):
    def __init__(self, parent, **kw):
        kw.setdefault("height", 38)
        kw.setdefault("border_color", C["border2"])
        kw.setdefault("text_color", C["white"])
        kw.setdefault("text_color_disabled", C["muted"])
        kw.setdefault("font", ("Segoe UI", 13, "bold"))
        super().__init__(
            parent,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            hover_color=C["border"],
            **kw,
        )


class Field(ctk.CTkEntry):
    def __init__(self, parent, **kw):
        kw.setdefault("height", 36)
        kw.setdefault("font", BODY)
        super().__init__(
            parent,
            corner_radius=6,
            fg_color=C["card"],
            border_width=1,
            border_color=C["border"],
            text_color=C["white"],
            **kw,
        )


class Card(ctk.CTkFrame):
    def __init__(self, parent, **kw):
        super().__init__(
            parent,
            corner_radius=12,
            fg_color=C["card"],
            border_width=1,
            border_color=C["border"],
            **kw,
        )


class Toast:
    COLORS = {"success": "#10B981", "error": "#EF4444", "warning": "#FBBF24", "info": "#8B5CF6"}
    _current = None
    _after_id = None

    def __init__(self, root, msg, kind="info", ms=3200):
        Toast.dismiss_current(root)

        bg = self.COLORS.get(kind, C["purple"])
        txt_col = "#111113" if kind == "warning" else "#fff"
        frame = ctk.CTkFrame(root, fg_color=bg, corner_radius=8)
        ctk.CTkLabel(frame, text=msg, font=("Segoe UI", 13, "bold"), text_color=txt_col).pack(padx=24, pady=12)
        frame.place(relx=0.5, rely=0.04, anchor="n")
        Toast._current = frame
        Toast._after_id = root.after(ms, lambda: self._dismiss(frame))

    @classmethod
    def dismiss_current(cls, root=None):
        if cls._after_id is not None and root is not None:
            try:
                root.after_cancel(cls._after_id)
            except Exception:
                pass
            cls._after_id = None
        if cls._current is not None:
            try:
                cls._current.destroy()
            except Exception:
                pass
            cls._current = None

    @staticmethod
    def _dismiss(frame):
        try:
            frame.destroy()
            if Toast._current is frame:
                Toast._current = None
                Toast._after_id = None
        except Exception:
            pass


def _parse_class_name(name):
    nums = re.findall(r"\d+", name)
    std = int(nums[0]) if nums else 10
    section_match = re.search(r"\d+\s*-\s*(.+)$", name)
    if not section_match:
        section_match = re.search(r"\d+\s+([^\d]+)$", name)
    sec = section_match.group(1).strip() if section_match else "A"
    return std, sec


class AttendanceProApp(ctk.CTk):
    def __init__(self, db, backend, config):
        super().__init__()
        self.db = db
        self.bk = backend
        self.cfg = config
        self.current_user: dict | None = None
        self.campus_status: dict = {}
        self.active_camera = None
        self._cam_after_id = None
        self._cam_ctk_img = None

        self.title(f"{APP} v{VER}")
        self.geometry("1280x820")
        self.minsize(1024, 680)
        self.configure(fg_color=C["sidebar"])
        self._icon_path = self._find_icon_path()
        self._icon_photo = None
        self._style_window(self)
        self.protocol("WM_DELETE_WINDOW", self._quit)

        self.root_wrap = ctk.CTkFrame(self, fg_color="transparent")
        self.root_wrap.pack(fill="both", expand=True)

        self._refresh_campus_status()
        if not self.db.has_super_admin():
            self.show_first_run_setup()
        else:
            self.show_login()

    def _find_icon_path(self) -> str | None:
        if os.name == "nt":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "abhishekwadhwani.attendancepro.3_0"
                )
            except Exception:
                pass
        for base in (
            getattr(self.bk, "BUNDLE_DIR", ""),
            getattr(self.bk, "BASE_DIR", ""),
            os.path.dirname(os.path.abspath(__file__)),
        ):
            if base:
                candidate = os.path.join(base, "Logo.ico")
                if os.path.exists(candidate):
                    return candidate
        return None

    def _apply_dark_titlebar_and_icon(self, win) -> None:
        try:
            if not win.winfo_exists():
                return
            if self._icon_path:
                try:
                    win.iconbitmap(self._icon_path)
                except Exception:
                    pass
                try:
                    if self._icon_photo is None:
                        with Image.open(self._icon_path) as ico_img:
                            self._icon_photo = ImageTk.PhotoImage(ico_img.copy())
                    win.iconphoto(True, self._icon_photo)
                except Exception:
                    pass
            if os.name == "nt":
                win.update_idletasks()
                hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
                for attr, val in ((20, 1), (19, 1), (35, 0x000B0A0A), (34, 0x002A2727)):
                    try:
                        ctypes.windll.dwmapi.DwmSetWindowAttribute(
                            hwnd, attr, ctypes.byref(ctypes.c_int(val)), ctypes.sizeof(ctypes.c_int)
                        )
                    except Exception:
                        pass
        except Exception:
            pass

    def _style_window(self, win, width: int | None = None, height: int | None = None) -> None:
        if width and height:
            try:
                self.update_idletasks()
                px = self.winfo_rootx()
                py = self.winfo_rooty()
                pw = self.winfo_width() or 1280
                ph = self.winfo_height() or 820
                x = max(20, px + (pw - width) // 2)
                y = max(20, py + (ph - height) // 2)
                win.geometry(f"{width}x{height}+{x}+{y}")
            except Exception:
                win.geometry(f"{width}x{height}")
        self._apply_dark_titlebar_and_icon(win)
        # CustomTkinter schedules its own icon reset ~200ms after init; re-apply after it.
        win.after(60, lambda: self._apply_dark_titlebar_and_icon(win))
        win.after(260, lambda: self._apply_dark_titlebar_and_icon(win))

    def _refresh_campus_status(self):
        try:
            self.campus_status = self.bk.verify_campus_status(self.db)
        except Exception as ex:
            self.campus_status = {
                "terminal_id": "TERM-UNKNOWN",
                "terminal_authorized": False,
                "network_verified": False,
                "campus_verified": False,
                "enforcement": "warn",
                "can_mark": True,
                "reason": str(ex),
                "connection_type": "unknown",
                "bssid": "",
                "local_ip": "",
                "gateway_mac": "",
            }
        self._update_sidebar_campus_badge()

    def _update_sidebar_campus_badge(self):
        lbl = getattr(self, "_sb_campus_lbl", None)
        if lbl is None:
            return
        try:
            if not lbl.winfo_exists():
                return
            cv = self.campus_status.get("campus_verified", False)
            c_col = C["green"] if cv else (C["red"] if self.campus_status.get("enforcement") == "strict" else C["gold"])
            c_txt = "● On Campus" if cv else "● Campus Unverified"
            lbl.configure(text=c_txt, text_color=c_col)
        except Exception:
            pass

    @staticmethod
    def _fit_cam_size(img: Image.Image, max_w: int = 640, max_h: int = 480) -> tuple[int, int]:
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return max_w, max_h
        scale = min(max_w / iw, max_h / ih)
        return max(1, int(iw * scale)), max(1, int(ih * scale))

    def _stop_camera(self):
        if self._cam_after_id is not None:
            try:
                self.after_cancel(self._cam_after_id)
            except Exception:
                pass
            self._cam_after_id = None
        if self.active_camera is not None:
            try:
                self.active_camera.stop()
            except Exception:
                pass
            self.active_camera = None
        self._cam_ctk_img = None

    def _quit(self):
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        self._stop_camera()
        try:
            Toast.dismiss_current(self)
        except Exception:
            pass
        try:
            self.bk.shutdown_tts()
        except Exception:
            pass
        try:
            for aid in self.tk.splitlist(self.tk.call("after", "info")):
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            for w in list(self.root_wrap.winfo_children()):
                w.destroy()
        except Exception:
            pass
        self._cam_ctk_img = None
        self._icon_photo = None
        plt.close("all")
        gc.collect()
        try:
            self.quit()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    def _clear_root(self):
        self._stop_camera()
        for w in self.root_wrap.winfo_children():
            w.destroy()

    # ── First-Run Principal Setup & Login Gate ────────────────────────────────

    def show_first_run_setup(self):
        self._clear_root()
        self._refresh_campus_status()
        bg = ctk.CTkFrame(self.root_wrap, fg_color=C["main"], corner_radius=0)
        bg.pack(fill="both", expand=True)

        scroll = ctk.CTkScrollableFrame(bg, fg_color="transparent")
        scroll.pack(fill="both", expand=True)

        card = Card(scroll, width=520)
        card.pack(pady=45, padx=20)
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(padx=38, pady=32)

        ctk.CTkLabel(inner, text=f"{APP} v{VER}", font=BIG, text_color=C["white"]).pack()
        ctk.CTkLabel(
            inner,
            text="First-Run Principal Setup (Super Admin)",
            font=HEAD,
            text_color=C["purple"],
        ).pack(pady=(4, 18))

        ctk.CTkLabel(inner, text="Principal Full Name", font=BOLD, text_color=C["white"]).pack(anchor="w")
        full_name = Field(inner, placeholder_text="e.g. Dr. Rajesh Sharma", width=420)
        full_name.pack(pady=(4, 12))

        ctk.CTkLabel(inner, text="Username", font=BOLD, text_color=C["white"]).pack(anchor="w")
        username = Field(inner, placeholder_text="e.g. principal", width=420)
        username.pack(pady=(4, 12))

        ctk.CTkLabel(inner, text="Password (min 6 chars)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        pw1 = Field(inner, show="*", placeholder_text="Create a strong password", width=420)
        pw1.pack(pady=(4, 12))

        ctk.CTkLabel(inner, text="Confirm Password", font=BOLD, text_color=C["white"]).pack(anchor="w")
        pw2 = Field(inner, show="*", placeholder_text="Re-enter password", width=420)
        pw2.pack(pady=(4, 14))

        net_box = Card(inner)
        net_box.pack(fill="x", pady=(4, 14))
        ni = ctk.CTkFrame(net_box, fg_color="transparent")
        ni.pack(fill="x", padx=14, pady=10)
        tid = self.campus_status.get("terminal_id", "")
        bssid = self.campus_status.get("bssid") or "N/A"
        ip = self.campus_status.get("local_ip") or "N/A"
        ctk.CTkLabel(ni, text=f"Detected Terminal: {tid}", font=SMALL, text_color=C["white"]).pack(anchor="w")
        ctk.CTkLabel(ni, text=f"Wi-Fi BSSID: {bssid}  |  Local IP: {ip}", font=TINY, text_color=C["muted"]).pack(anchor="w")

        reg_campus_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            inner,
            text="Authorize this PC & current Wi-Fi/LAN as Campus",
            variable=reg_campus_var,
            font=SMALL,
            fg_color=C["purple"],
        ).pack(anchor="w", pady=(0, 18))

        def create_principal():
            fn = full_name.get().strip()
            un = username.get().strip()
            p1 = pw1.get()
            p2 = pw2.get()
            if not fn or not un:
                return Toast(self, "Full name and username are required", "error")
            if len(p1) < 6:
                return Toast(self, "Password must be at least 6 characters", "error")
            if p1 != p2:
                return Toast(self, "Passwords do not match", "error")
            try:
                self.db.create_user(un, p1, "super_admin", fn)
                session = self.db.authenticate_user(un, p1, terminal_id=tid, campus_verified=False)
                if reg_campus_var.get():
                    self.db.register_terminal(tid, "Principal Main Terminal", True, actor=session)
                    updates = {}
                    if self.campus_status.get("bssid"):
                        updates["campus_bssids"] = self.campus_status["bssid"]
                    subnet = self.bk.current_network_subnet_cidr(self.campus_status.get("local_ip", ""))
                    if subnet:
                        updates["campus_subnets"] = subnet
                    if self.campus_status.get("gateway_mac"):
                        updates["campus_gateway_macs"] = self.campus_status["gateway_mac"]
                    if updates:
                        self.db.set_settings_bulk(updates, actor=session)
                self._enter_session(session)
            except Exception as ex:
                Toast(self, str(ex), "error")

        Btn(inner, text="Create Principal & Launch", width=420, command=create_principal).pack()

    def show_login(self):
        self._clear_root()
        self._refresh_campus_status()
        bg = ctk.CTkFrame(self.root_wrap, fg_color=C["main"], corner_radius=0)
        bg.pack(fill="both", expand=True)

        card = Card(bg, width=440)
        card.place(relx=0.5, rely=0.5, anchor="center")
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(padx=38, pady=34)

        ctk.CTkLabel(inner, text=f"{APP} v{VER}", font=BIG, text_color=C["white"]).pack()
        ctk.CTkLabel(inner, text="Sign in with Principal, Teacher, or Student ID", font=SMALL, text_color=C["muted"]).pack(
            pady=(4, 18)
        )

        # Campus Pill
        cv = self.campus_status.get("campus_verified", False)
        pill_col = C["green"] if cv else C["gold"]
        pill_txt = (
            f"● On Campus ({self.campus_status.get('terminal_id')})"
            if cv
            else f"● {self.campus_status.get('reason', 'Campus Unverified')}"
        )
        pill = ctk.CTkFrame(inner, fg_color=_tint(pill_col, 0.16), corner_radius=8)
        pill.pack(fill="x", pady=(0, 18))
        ctk.CTkLabel(pill, text=pill_txt, font=TINY, text_color=pill_col).pack(padx=12, pady=7)

        ctk.CTkLabel(inner, text="Username or Student GR No", font=BOLD, text_color=C["white"]).pack(anchor="w")
        user_entry = Field(inner, placeholder_text="Enter username or GR number", width=360)
        user_entry.pack(pady=(4, 14))

        ctk.CTkLabel(inner, text="Password", font=BOLD, text_color=C["white"]).pack(anchor="w")
        pw_entry = Field(inner, show="*", placeholder_text="Enter password", width=360)
        pw_entry.pack(pady=(4, 22))

        def do_login(_event=None):
            un = user_entry.get().strip()
            pw = pw_entry.get()
            if not un or not pw:
                return Toast(self, "Enter username and password", "error")
            session = self.db.authenticate_user(
                un,
                pw,
                terminal_id=self.campus_status.get("terminal_id"),
                campus_verified=bool(self.campus_status.get("campus_verified")),
            )
            if not session:
                return Toast(self, "Invalid username or password", "error")
            self._enter_session(session)

        user_entry.bind("<Return>", lambda e: pw_entry.focus_set())
        pw_entry.bind("<Return>", do_login)
        Btn(inner, text="Sign In", width=360, command=do_login).pack()

    def _enter_session(self, session: dict):
        self.current_user = session
        self._refresh_campus_status()
        self._build_shell()
        if session.get("must_change_password"):
            self.show_change_password(forced=True)
        elif session["role"] == "user":
            self.show_student_portal()
        else:
            self.show_dashboard()

    def _logout(self):
        self._stop_camera()
        self.current_user = None
        self.show_login()

    # ── Authenticated App Shell ───────────────────────────────────────────────

    def _build_shell(self):
        self._clear_root()
        self.sb = tk.Canvas(self.root_wrap, width=250, highlightthickness=0, bg=C["sidebar"])
        self.sb.pack(side="left", fill="y")
        self._build_sidebar()

        self.area = ctk.CTkFrame(self.root_wrap, fg_color=C["main"], corner_radius=0)
        self.area.pack(side="right", fill="both", expand=True)

    def _build_sidebar(self):
        sb_frame = ctk.CTkFrame(self.sb, fg_color=C["sidebar"], width=250)
        sb_frame.pack(fill="both", expand=True)
        sb_frame.pack_propagate(False)

        logo = ctk.CTkFrame(sb_frame, fg_color="transparent")
        logo.pack(fill="x", padx=20, pady=(26, 22))
        ctk.CTkLabel(logo, text=APP, font=("Segoe UI", 19, "bold"), text_color=C["white"]).pack(anchor="w")
        ctk.CTkLabel(logo, text=f"v{VER}  •  AI & Campus Guard", font=TINY, text_color=C["purple"]).pack(anchor="w")

        role = self.current_user["role"]
        if role == "super_admin":
            nav_items = [
                ("⊞  Dashboard", self.show_dashboard, "Dashboard"),
                ("👥  Students", self.show_students, "Students"),
                ("☑  Attendance", self.show_attendance, "Attendance"),
                ("📄  Reports", self.show_reports, "Reports"),
                ("🏫  Classes", self.show_classes, "Classes"),
                ("🔐  Users & Roles", self.show_users, "Users"),
                ("📜  Audit Logs", self.show_audit_logs, "Audit"),
                ("⚙  Settings", self.show_settings, "Settings"),
            ]
        elif role == "admin":
            nav_items = [
                ("⊞  Dashboard", self.show_dashboard, "Dashboard"),
                ("👥  Students", self.show_students, "Students"),
                ("☑  Attendance", self.show_attendance, "Attendance"),
                ("📄  Reports", self.show_reports, "Reports"),
                ("🏫  Classes", self.show_classes, "Classes"),
            ]
        else:
            nav_items = [
                ("🎓  My Attendance", self.show_student_portal, "MyAttendance"),
            ]

        self.nav_btns = {}
        for label, cmd, key in nav_items:
            btn = ctk.CTkButton(
                sb_frame,
                text=label,
                font=("Segoe UI", 13, "bold"),
                fg_color="transparent",
                hover_color=C["card"],
                text_color=C["white"],
                anchor="w",
                height=40,
                corner_radius=8,
                command=cmd,
            )
            btn.pack(fill="x", padx=18, pady=3)
            self.nav_btns[key] = btn

        # Bottom session card
        footer = Card(sb_frame)
        footer.pack(side="bottom", fill="x", padx=16, pady=16)
        fi = ctk.CTkFrame(footer, fg_color="transparent")
        fi.pack(fill="x", padx=12, pady=12)

        ctk.CTkLabel(fi, text=self.current_user["full_name"], font=BOLD, text_color=C["white"], anchor="w").pack(
            fill="x"
        )
        ctk.CTkLabel(
            fi,
            text=ROLE_LABELS.get(role, role),
            font=TINY,
            text_color=C["purple"],
            anchor="w",
        ).pack(fill="x", pady=(1, 6))

        cv = self.campus_status.get("campus_verified", False)
        c_col = C["green"] if cv else (C["red"] if self.campus_status.get("enforcement") == "strict" else C["gold"])
        c_txt = "● On Campus" if cv else "● Campus Unverified"
        self._sb_campus_lbl = ctk.CTkLabel(fi, text=c_txt, font=TINY, text_color=c_col, anchor="w")
        self._sb_campus_lbl.pack(fill="x", pady=(0, 8))

        btn_row = ctk.CTkFrame(fi, fg_color="transparent")
        btn_row.pack(fill="x")
        GhostBtn(
            btn_row,
            text="Password",
            height=30,
            width=92,
            font=TINY,
            command=lambda: self.show_change_password(forced=False),
        ).pack(side="left")
        GhostBtn(
            btn_row,
            text="Logout",
            height=30,
            width=80,
            font=TINY,
            text_color=C["red"],
            border_color=C["red"],
            command=self._logout,
        ).pack(side="right")

    def _clear(self):
        self._stop_camera()
        for w in self.area.winfo_children():
            w.destroy()

    def _nav(self, active_key):
        for key, btn in self.nav_btns.items():
            if key == active_key:
                btn.configure(fg_color=C["purple"], text_color="#fff", hover_color=C["purple2"])
            else:
                btn.configure(fg_color="transparent", text_color=C["white"], hover_color=C["card"])

    def _page(self, scrollable: bool = False):
        if scrollable:
            p = ctk.CTkScrollableFrame(self.area, fg_color="transparent", corner_radius=0)
        else:
            p = ctk.CTkFrame(self.area, fg_color="transparent", corner_radius=0)
        p.pack(fill="both", expand=True)
        return p

    def _header(self, page, title, subtitle=""):
        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.pack(fill="x", padx=36, pady=(26, 18))
        ctk.CTkLabel(hdr, text=title, font=BIG, text_color=C["white"]).pack(side="left")
        if subtitle:
            ctk.CTkLabel(hdr, text=subtitle, font=BODY, text_color=C["muted"]).pack(side="left", padx=14, pady=(6, 0))
        return hdr

    def _form(self, page, title):
        self._header(page, title)
        card = Card(page)
        card.pack(padx=80, pady=(0, 32), fill="x")
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(padx=36, pady=28)
        return inner

    def show_change_password(self, forced: bool = False):
        self._clear()
        for btn in self.nav_btns.values():
            btn.configure(state="disabled" if forced else "normal")
        page = self._page(scrollable=True)
        title = "Change Temporary Password" if forced else "Change Password"
        form = self._form(page, title)

        if forced:
            ctk.CTkLabel(
                form,
                text="You must update your temporary password before continuing.",
                font=SMALL,
                text_color=C["gold"],
            ).pack(anchor="w", pady=(0, 14))

        ctk.CTkLabel(form, text="Current Password", font=BOLD, text_color=C["white"]).pack(anchor="w")
        old_e = Field(form, show="*", placeholder_text="Enter current password", width=360)
        old_e.pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(form, text="New Password (min 6 chars)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        new_e = Field(form, show="*", placeholder_text="Enter new password", width=360)
        new_e.pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(form, text="Confirm New Password", font=BOLD, text_color=C["white"]).pack(anchor="w")
        cfm_e = Field(form, show="*", placeholder_text="Re-enter new password", width=360)
        cfm_e.pack(anchor="w", pady=(4, 20))

        def submit():
            if len(new_e.get()) < 6:
                return Toast(self, "New password must be at least 6 characters", "error")
            if new_e.get() != cfm_e.get():
                return Toast(self, "Passwords do not match", "error")
            if not self.db.change_password(self.current_user["id"], old_e.get(), new_e.get()):
                return Toast(self, "Current password is incorrect", "error")
            self.current_user["must_change_password"] = False
            for btn in self.nav_btns.values():
                btn.configure(state="normal")
            Toast(self, "Password updated!", "success")
            if self.current_user["role"] == "user":
                self.show_student_portal()
            else:
                self.show_dashboard()

        btns = ctk.CTkFrame(form, fg_color="transparent")
        btns.pack(anchor="w")
        Btn(btns, text="Update Password", width=200, command=submit).pack(side="left", padx=(0, 10))
        if not forced:
            GhostBtn(
                btns,
                text="Cancel",
                width=120,
                command=self.show_student_portal if self.current_user["role"] == "user" else self.show_dashboard,
            ).pack(side="left")

    # ── Dashboard (Principal & Teacher) ───────────────────────────────────────

    def show_dashboard(self):
        self._clear()
        self._nav("Dashboard")
        page = self._page(scrollable=True)

        scope_desc = (
            "Institution-wide metrics"
            if self.current_user["role"] == "super_admin"
            else "Your assigned classes overview"
        )
        self._header(page, "Dashboard", scope_desc)

        actor = self.current_user
        total_students = self.db.get_student_count(actor=actor)
        present_today = self.db.get_attendance_count_today(actor=actor)
        total_classes = len(self.db.get_all_classes(actor=actor))
        records_today = self.db.get_total_attendance_today(actor=actor)
        pct = f"{int(present_today / total_students * 100)}% of total" if total_students else "0% of total"

        kpi_row = ctk.CTkFrame(page, fg_color="transparent")
        kpi_row.pack(fill="x", padx=36, pady=(0, 20))
        kpis = [
            ("👥", C["purple"], str(total_students), "Total Students", "In scope"),
            ("✅", C["green"], str(present_today), "Present Today", pct),
            ("🏫", C["blue"], str(total_classes), "Classes", "Accessible"),
            ("📄", C["gold"], str(records_today), "Records Today", "Logged"),
        ]
        for i, (icon, color, value, title, sub) in enumerate(kpis):
            card = self._kpi_card(kpi_row, icon, color, value, title, sub)
            card.grid(row=0, column=i, padx=(0, 14) if i < 3 else 0, sticky="ew")
            kpi_row.grid_columnconfigure(i, weight=1)

        chart_card = Card(page)
        chart_card.pack(fill="x", padx=36, pady=(0, 20))
        self._draw_chart(chart_card)

        # Recent attendance strip
        recent_card = Card(page)
        recent_card.pack(fill="x", padx=36, pady=(0, 32))
        ctk.CTkLabel(recent_card, text="Recent Verified Check-ins", font=HEAD, text_color=C["white"]).pack(
            anchor="w", padx=24, pady=(18, 10)
        )
        recent = self.db.get_recent_attendance(limit=6, actor=actor)
        if not recent:
            ctk.CTkLabel(recent_card, text="No attendance records yet.", font=SMALL, text_color=C["muted"]).pack(
                anchor="w", padx=24, pady=(0, 18)
            )
        else:
            for r in recent:
                row = ctk.CTkFrame(recent_card, fg_color="transparent")
                row.pack(fill="x", padx=24, pady=4)
                ctk.CTkLabel(row, text=r["name"], font=BOLD, text_color=C["white"], width=200, anchor="w").pack(
                    side="left"
                )
                ctk.CTkLabel(row, text=f"{r['date']}  {r['time']}", font=SMALL, text_color=C["muted"]).pack(side="left")
                col = C["green"] if r["status"] == "P" else C["red"]
                ctk.CTkLabel(row, text="Present" if r["status"] == "P" else "Absent", font=BOLD, text_color=col).pack(
                    side="right"
                )
            ctk.CTkFrame(recent_card, fg_color="transparent", height=12).pack()

    def _kpi_card(self, parent, icon, icon_color, value, title, sub):
        card = Card(parent, height=92)
        card.pack_propagate(False)
        icon_box = ctk.CTkFrame(card, width=44, height=44, corner_radius=10, fg_color=_tint(icon_color))
        icon_box.pack(side="left", padx=14)
        icon_box.pack_propagate(False)
        ctk.CTkLabel(icon_box, text=icon, font=("Segoe UI", 19), text_color=icon_color).place(
            relx=0.5, rely=0.5, anchor="center"
        )
        text_col = ctk.CTkFrame(card, fg_color="transparent")
        text_col.pack(side="left", fill="both", expand=True, pady=14)
        ctk.CTkLabel(text_col, text=value, font=("Segoe UI", 22, "bold"), text_color=C["white"]).pack(anchor="w")
        ctk.CTkLabel(text_col, text=title, font=SMALL, text_color=C["muted"]).pack(anchor="w")
        return card

    def _draw_chart(self, parent):
        iso_dates, dates, counts = self.db.get_attendance_trend_detailed(7, actor=self.current_user)
        total_students = self.db.get_student_count(actor=self.current_user)
        x = np.arange(len(dates))
        y = np.array([float(v) for v in counts])

        school_days = [v for v in y if v > 0]
        if school_days and total_students:
            avg_pct = (sum(school_days) / (len(school_days) * total_students)) * 100
            avg_str = f"{avg_pct:.1f}%"
        else:
            avg_str = "0%"

        ch = ctk.CTkFrame(parent, fg_color="transparent")
        ch.pack(fill="x", padx=28, pady=(18, 4))
        left = ctk.CTkFrame(ch, fg_color="transparent")
        left.pack(side="left")
        ctk.CTkLabel(left, text="Attendance Overview", font=HEAD, text_color=C["white"]).pack(anchor="w")
        avg_row = ctk.CTkFrame(left, fg_color="transparent")
        avg_row.pack(anchor="w", pady=(6, 0))
        ctk.CTkLabel(avg_row, text=avg_str, font=("Segoe UI", 26, "bold"), text_color=C["purple"]).pack(side="left")
        ctk.CTkLabel(avg_row, text="  last 7 days avg", font=TINY, text_color=C["muted"]).pack(side="left", pady=(6, 0))

        min_pct = self.db.get_setting("min_attendance_pct", "75")
        goal_card = Card(ch)
        goal_card.pack(side="right")
        gi = ctk.CTkFrame(goal_card, fg_color="transparent")
        gi.pack(padx=16, pady=10)
        ctk.CTkLabel(gi, text=f"{min_pct}%", font=("Segoe UI", 17, "bold"), text_color=C["purple"]).pack()
        ctk.CTkLabel(gi, text="Min Target", font=TINY, text_color=C["muted"]).pack()

        bg = C["card"]
        fig, ax = plt.subplots(figsize=(9.5, 2.7), facecolor=bg)
        ax.set_facecolor(bg)

        if len(x) >= 3:
            xn = np.linspace(x.min(), x.max(), 240)
            spl = make_interp_spline(x, y, k=min(2, len(x) - 1))
            yn = np.clip(spl(xn), 0, None)
            ax.fill_between(xn, yn, alpha=0.15, color=C["purple"])
            ax.plot(xn, yn, color=C["purple"], linewidth=2.4)
        elif len(x) > 0:
            ax.plot(x, y, color=C["purple"], linewidth=2.4)

        if len(x) > 0:
            ax.scatter(x, y, s=50, color=C["card"], edgecolors=C["purple"], linewidths=2.0, zorder=4)
            for xi, yi in zip(x, y):
                ax.annotate(
                    str(int(yi)),
                    (xi, yi),
                    textcoords="offset points",
                    xytext=(0, 10),
                    ha="center",
                    fontsize=9,
                    color=C["white"],
                    fontweight="bold",
                )

        x_labels = []
        for iso, md in zip(iso_dates, dates):
            try:
                dt = datetime.date.fromisoformat(iso)
                x_labels.append(f"{dt.strftime('%a')}\n{md}")
            except Exception:
                x_labels.append(md)

        max_y = max(10, int(y.max() * 1.25)) if len(y) else 10
        step = max(1, (max_y + 3) // 4)
        ticks = [i * step for i in range(5)]

        ax.set_xticks(x)
        ax.set_xticklabels(x_labels, color=C["muted"], fontsize=9)
        ax.tick_params(colors=C["muted"], length=0)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.yaxis.grid(True, alpha=0.12, color=C["muted"], linestyle="--")
        ax.set_yticks(ticks)
        ax.set_yticklabels([str(t) for t in ticks], color=C["muted"])
        ax.set_ylim(-max(1, step * 0.25), ticks[-1] + step * 0.4)
        fig.tight_layout(pad=1.0)

        cv = FigureCanvasTkAgg(fig, parent)
        cv.draw()
        cv.get_tk_widget().pack(fill="x", padx=18, pady=(4, 16))
        plt.close(fig)

    # ── Students & Pre-Enroll Roster (Option 2) ───────────────────────────────

    def show_students(self):
        self._clear()
        self._nav("Students")
        page = self._page()

        hdr = self._header(page, "Students", "Manage roster, logins & face enrollment")
        GhostBtn(hdr, text="Pre-Enroll CSV", width=135, command=self._import_data).pack(side="right")
        Btn(hdr, text="+ Add Student", width=140, command=self.show_add_student).pack(side="right", padx=(0, 10))

        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.pack(fill="x", padx=36, pady=(0, 14))
        self.st_query = Field(bar, placeholder_text="🔍  Search by name, roll, or GR number")
        self.st_query.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.st_query.bind("<KeyRelease>", lambda e: self._render_students())

        classes = self.db.get_all_classes(actor=self.current_user)
        self._st_class_map = {"All Classes": None}
        for cid, cname in classes:
            self._st_class_map[cname] = cid
        self.st_cls_var = ctk.StringVar(value="All Classes")
        ctk.CTkComboBox(
            bar,
            values=list(self._st_class_map.keys()),
            variable=self.st_cls_var,
            width=210,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
            command=lambda _: self._render_students(),
        ).pack(side="right")

        self.st_card = Card(page)
        self.st_card.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        self.st_scroll = ctk.CTkScrollableFrame(self.st_card, fg_color="transparent")
        self.st_scroll.pack(fill="both", expand=True, padx=10, pady=10)
        self._render_students()

    def _render_students(self):
        for w in self.st_scroll.winfo_children():
            w.destroy()
        q = self.st_query.get().strip() if hasattr(self, "st_query") else ""
        cls_id = self._st_class_map.get(self.st_cls_var.get()) if hasattr(self, "st_cls_var") else None
        students = self.db.get_students_detailed(q or None, class_id=cls_id, actor=self.current_user)
        if not students:
            ctk.CTkLabel(
                self.st_scroll,
                text="No students found in your scope. Click '+ Add Student' or 'Pre-Enroll CSV'.",
                text_color=C["muted"],
            ).pack(pady=40)
            return
        for row in students:
            self._student_row(row)

    def _student_row(self, s):
        sid = s["id"]
        name = s["name"]
        has_face = bool(s["has_face"])
        login_un = s["login_username"]

        row = Card(self.st_scroll, height=70)
        row.pack(fill="x", pady=4, padx=4)

        left = ctk.CTkFrame(row, fg_color="transparent")
        left.pack(side="left", fill="both", expand=True, padx=14, pady=10)
        top = ctk.CTkFrame(left, fg_color="transparent")
        top.pack(anchor="w")
        ctk.CTkLabel(top, text=name, font=BOLD, text_color=C["white"]).pack(side="left")

        face_col = C["green"] if has_face else C["gold"]
        face_txt = "  •  Face Ready" if has_face else "  •  Face Pending"
        ctk.CTkLabel(top, text=face_txt, font=TINY, text_color=face_col).pack(side="left")

        login_txt = f"  •  Login: {login_un}" if login_un else "  •  No Login"
        ctk.CTkLabel(top, text=login_txt, font=TINY, text_color=C["muted"]).pack(side="left")

        sub = f"{s['class_name']}   •   GR: {s['grno']}   •   Roll: {s['rollno']}"
        ctk.CTkLabel(left, text=sub, font=SMALL, text_color=C["muted"]).pack(anchor="w")

        GhostBtn(
            row,
            text="Delete",
            width=66,
            height=30,
            font=SMALL,
            text_color=C["red"],
            border_color=C["red"],
            command=lambda: self._del_student(sid, name),
        ).pack(side="right", padx=(4, 12))
        GhostBtn(
            row,
            text="Edit",
            width=56,
            height=30,
            font=SMALL,
            command=lambda: self.show_edit_student(sid),
        ).pack(side="right", padx=4)
        GhostBtn(
            row,
            text="🔑 Login",
            width=74,
            height=30,
            font=SMALL,
            command=lambda: self._reset_student_login(sid, name),
        ).pack(side="right", padx=4)
        Btn(
            row,
            text="📷 Re-Capture" if has_face else "📷 Capture Face",
            width=125,
            height=30,
            font=SMALL,
            fg_color=C["border2"] if has_face else C["purple"],
            command=lambda: self.show_enroll_face(sid, name),
        ).pack(side="right", padx=4)

    def _reset_student_login(self, sid: int, name: str):
        try:
            creds = self.db.provision_student_login(sid, actor=self.current_user)
            messagebox.showinfo(
                "Student Credentials",
                f"Student: {name}\nUsername (GR No): {creds['username']}\nTemporary Password: {creds['temp_password']}\n\n"
                "Share this once with the student — they will be prompted to change it on first login.",
            )
            self._render_students()
        except Exception as ex:
            Toast(self, str(ex), "error")

    def show_add_student(self):
        self._clear()
        self._nav("Students")
        page = self._page(scrollable=True)
        form = self._form(page, "Add New Student")

        classes = self.db.get_all_classes(actor=self.current_user)
        if not classes:
            ctk.CTkLabel(
                form,
                text="No classes assigned or available. Ask Principal to create/assign a class first.",
                font=BODY,
                text_color=C["gold"],
            ).pack(pady=20)
            GhostBtn(form, text="Back", width=120, command=self.show_students).pack()
            return

        fields = {}
        labels = [
            ("GR Number", "grno", 0),
            ("Roll Number", "rollno", 1),
            ("Full Name", "name", 2),
            ("Gender (M/F)", "gender", 3),
            ("Phone Number", "phoneno", 4),
        ]
        for label, key, row_idx in labels:
            ctk.CTkLabel(form, text=label, font=BOLD, text_color=C["white"]).grid(
                row=row_idx, column=0, padx=10, pady=10, sticky="w"
            )
            e = Field(form, width=320)
            e.grid(row=row_idx, column=1, padx=10, pady=10)
            fields[key] = e

        ctk.CTkLabel(form, text="Class", font=BOLD, text_color=C["white"]).grid(
            row=5, column=0, padx=10, pady=10, sticky="w"
        )
        cnames = [cl[1] for cl in classes]
        cls_var = ctk.StringVar(value=cnames[0])
        ctk.CTkComboBox(
            form,
            values=cnames,
            variable=cls_var,
            width=320,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
        ).grid(row=5, column=1, padx=10, pady=10)

        def save():
            try:
                g = fields["grno"].get().strip()
                ro = fields["rollno"].get().strip()
                n = fields["name"].get().strip()
                ge = fields["gender"].get().strip().upper()
                ph = fields["phoneno"].get().strip()
                for v, lbl in [(g, "GR"), (ro, "Roll"), (n, "Name"), (ge, "Gender"), (ph, "Phone")]:
                    if not v:
                        return Toast(self, f"{lbl} is required", "error")
                if ge not in ("M", "F", "O"):
                    return Toast(self, "Gender must be M, F, or O", "error")
                std, sec = _parse_class_name(cls_var.get())
                cid = self.db.get_class_id_by_name(cls_var.get())
                sid, creds = self.db.add_student_with_login(
                    int(g),
                    int(ro),
                    n,
                    std,
                    sec,
                    ge,
                    ph,
                    cid,
                    actor=self.current_user,
                    auto_create_login=True,
                )
                self.show_enroll_face(sid, n, creds=creds)
            except Exception as ex:
                Toast(self, str(ex), "error")

        btns = ctk.CTkFrame(form, fg_color="transparent")
        btns.grid(row=6, column=0, columnspan=2, pady=24)
        Btn(btns, text="💾 Save & Capture Face", width=220, command=save).pack(side="left", padx=8)
        GhostBtn(btns, text="Cancel", width=110, command=self.show_students).pack(side="left", padx=8)

    def show_edit_student(self, sid):
        student = self.db.get_student_by_id(sid)
        if not student:
            return Toast(self, "Student not found", "error")

        self._clear()
        self._nav("Students")
        page = self._page(scrollable=True)
        form = self._form(page, f"Edit — {student['name']}")

        fields = {}
        for i, (label, key) in enumerate(
            [
                ("GR Number", "grno"),
                ("Roll Number", "rollno"),
                ("Full Name", "name"),
                ("Gender (M/F)", "gender"),
                ("Phone Number", "phoneno"),
            ]
        ):
            ctk.CTkLabel(form, text=label, font=BOLD, text_color=C["white"]).grid(
                row=i, column=0, padx=10, pady=10, sticky="w"
            )
            e = Field(form, width=320)
            e.insert(0, str(student[key]))
            e.grid(row=i, column=1, padx=10, pady=10)
            fields[key] = e

        ctk.CTkLabel(form, text="Class", font=BOLD, text_color=C["white"]).grid(
            row=5, column=0, padx=10, pady=10, sticky="w"
        )
        classes = self.db.get_all_classes(actor=self.current_user)
        cnames = [cl[1] for cl in classes] or ["Default Class"]
        current_cname = next((cname for cid, cname in classes if cid == student["class_id"]), cnames[0])
        cls_var = ctk.StringVar(value=current_cname)
        ctk.CTkComboBox(
            form,
            values=cnames,
            variable=cls_var,
            width=320,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
        ).grid(row=5, column=1, padx=10, pady=10)

        def update():
            try:
                std, sec = _parse_class_name(cls_var.get())
                cid = self.db.get_class_id_by_name(cls_var.get()) or student["class_id"]
                self.db.update_student(
                    sid,
                    int(fields["grno"].get()),
                    int(fields["rollno"].get()),
                    fields["name"].get().strip(),
                    std,
                    sec,
                    fields["gender"].get().upper().strip(),
                    fields["phoneno"].get().strip(),
                    cid,
                    actor=self.current_user,
                )
                Toast(self, "Student updated!", "success")
                self.show_students()
            except Exception as ex:
                Toast(self, str(ex), "error")

        btns = ctk.CTkFrame(form, fg_color="transparent")
        btns.grid(row=6, column=0, columnspan=2, pady=24)
        Btn(btns, text="💾 Update Student", width=200, command=update).pack(side="left", padx=8)
        GhostBtn(btns, text="Cancel", width=110, command=self.show_students).pack(side="left", padx=8)

    def _del_student(self, sid, name):
        if messagebox.askyesno("Delete Student", f"Delete {name}?\nThis removes their face data and login."):
            try:
                self.db.delete_student(sid, actor=self.current_user)
                self.bk.delete_face_data(sid)
                Toast(self, f"{name} deleted", "success")
                self._render_students()
            except Exception as ex:
                Toast(self, str(ex), "error")

    def _import_data(self):
        fp = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not fp:
            return
        try:
            with open(fp, newline="", encoding="utf-8-sig") as f:
                data = list(csv.DictReader(f))
            classes = self.db.get_all_classes(actor=self.current_user)
            default_cid = classes[0][0] if classes else None
            res = self.db.bulk_import_students(
                data, default_class_id=default_cid, auto_create_login=True, actor=self.current_user
            )
            Toast(
                self,
                f"Pre-enrolled {res['imported']} students ({res['skipped']} skipped). Capture faces from list.",
                "success" if res["imported"] else "warning",
            )
            if res["credentials"]:
                if messagebox.askyesno(
                    "Export Student Logins",
                    f"Created {len(res['credentials'])} Student logins.\nExport initial credentials CSV now?",
                ):
                    out = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
                    if out:
                        rows = [
                            [c["grno"], c["name"], c["username"], c["temp_password"]]
                            for c in res["credentials"]
                        ]
                        self.bk.export_to_csv(rows, ["GRNo", "Name", "Username", "TempPassword"], out)
            self._render_students()
        except Exception as ex:
            Toast(self, str(ex), "error")

    # ── Embedded Face Enrollment View ─────────────────────────────────────────

    def show_enroll_face(self, student_id: int, student_name: str, creds: dict | None = None):
        self._clear()
        self._nav("Students")
        page = self._page()

        hdr = self._header(page, f"Enroll Face — {student_name}", "Real live face required (anti-spoof active)")
        GhostBtn(hdr, text="Back to Students", width=150, command=self.show_students).pack(side="right")

        body = ctk.CTkFrame(page, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=36, pady=(0, 30))

        cam_card = Card(body)
        cam_card.pack(side="left", fill="both", expand=True, padx=(0, 16))
        cam_label = ctk.CTkLabel(cam_card, text="Starting webcam & ONNX models...", text_color=C["muted"])
        cam_label.pack(fill="both", expand=True, padx=14, pady=14)

        side = Card(body, width=320)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)
        si = ctk.CTkFrame(side, fg_color="transparent")
        si.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(si, text="Enrollment Status", font=HEAD, text_color=C["white"]).pack(anchor="w")
        status_lbl = ctk.CTkLabel(si, text="Initializing...", font=BODY, text_color=C["purple"], wraplength=270, justify="left")
        status_lbl.pack(anchor="w", pady=(8, 12))

        live_lbl = ctk.CTkLabel(si, text="Liveness Score: --", font=SMALL, text_color=C["muted"])
        live_lbl.pack(anchor="w", pady=(0, 8))

        prog = ctk.CTkProgressBar(si, width=270, progress_color=C["purple"])
        prog.set(0)
        prog.pack(pady=(6, 6))
        prog_lbl = ctk.CTkLabel(si, text="0 / 8 samples", font=SMALL, text_color=C["muted"])
        prog_lbl.pack(anchor="w", pady=(0, 18))

        if creds:
            cred_card = Card(si)
            cred_card.pack(fill="x", pady=(6, 16))
            ci = ctk.CTkFrame(cred_card, fg_color="transparent")
            ci.pack(fill="x", padx=12, pady=12)
            ctk.CTkLabel(ci, text="Auto-Created Student Login", font=BOLD, text_color=C["green"]).pack(anchor="w")
            ctk.CTkLabel(ci, text=f"Username: {creds['username']}", font=SMALL, text_color=C["white"]).pack(anchor="w", pady=(4, 0))
            ctk.CTkLabel(ci, text=f"Temp Password: {creds['temp_password']}", font=BOLD, text_color=C["gold"]).pack(anchor="w")
            ctk.CTkLabel(ci, text="Share once with student.", font=TINY, text_color=C["muted"]).pack(anchor="w", pady=(4, 0))

        done_btn = GhostBtn(si, text="Cancel & Back", width=270, command=self.show_students)
        done_btn.pack(side="bottom")

        samples_target = int(self.cfg.get("samples_per_student", 8))
        session = self.bk.CameraSession(
            mode="enroll",
            db_module=self.db,
            actor=self.current_user,
            student_id=student_id,
            student_name=student_name,
            samples_target=samples_target,
            campus_status=self.campus_status,
        )
        self.active_camera = session
        session.start()

        last_seq = -1

        def poll():
            nonlocal last_seq
            if self.active_camera is not session:
                return
            img, st = session.get_latest()
            seq = st.get("frame_seq", 0)
            if img is not None and seq != last_seq:
                last_seq = seq
                lw = cam_label.winfo_width()
                lh = cam_label.winfo_height()
                max_w = max(320, min(640, lw - 16)) if lw > 60 else 580
                max_h = max(240, min(480, lh - 16)) if lh > 60 else 420
                cw, ch = self._fit_cam_size(img, max_w, max_h)
                self._cam_ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(cw, ch))
                cam_label.configure(image=self._cam_ctk_img, text="")
            if st.get("error"):
                status_lbl.configure(text=st["error"], text_color=C["red"])
            else:
                col_map = {"success": C["green"], "error": C["red"], "warning": C["gold"], "info": C["purple"]}
                status_lbl.configure(text=st.get("status_text", ""), text_color=col_map.get(st.get("status_kind"), C["white"]))
                live_lbl.configure(
                    text=f"Liveness Score: {st.get('liveness_score', 0.0):.2f} ({'REAL' if st.get('liveness_ok') else 'CHECKING'})",
                    text_color=C["green"] if st.get("liveness_ok") else C["gold"],
                )
                cnt = st.get("samples_captured", 0)
                tgt = max(1, st.get("samples_target", samples_target))
                prog.set(cnt / tgt)
                prog_lbl.configure(text=f"{cnt} / {tgt} samples")
                if st.get("enroll_saved"):
                    done_btn.configure(
                        text="✓ Done — Back to Students",
                        fg_color="#059669",
                        border_color="#059669",
                        text_color="#FFFFFF",
                    )
                    Toast(self, f"{student_name} face enrolled!", "success")
                    if not creds:
                        self.after(1400, self.show_students)
                    return
            self._cam_after_id = self.after(33, poll)

        self._cam_after_id = self.after(50, poll)

    # ── Embedded Attendance Camera UI ─────────────────────────────────────────

    def show_attendance(self):
        self._clear()
        self._nav("Attendance")
        self._refresh_campus_status()
        page = self._page()

        hdr = self._header(page, "Take Attendance", "Embedded AI recognition, liveness & campus verification")
        GhostBtn(
            hdr,
            text="↻ Refresh Campus",
            width=145,
            command=self.show_attendance,
        ).pack(side="right")

        # Campus & stats strip
        ts = self.db.get_student_count(actor=self.current_user)
        tp = self.db.get_attendance_count_today(actor=self.current_user)
        self._att_total_students = ts
        cv = self.campus_status.get("campus_verified", False)
        can_mark = self.campus_status.get("can_mark", True)
        c_col = C["green"] if cv else (C["red"] if not can_mark else C["gold"])

        kpi_row = ctk.CTkFrame(page, fg_color="transparent")
        kpi_row.pack(fill="x", padx=36, pady=(0, 14))
        kpi_val_labels = []
        kpi_sub_labels = []
        for i, (val, label, col) in enumerate(
            [
                (str(ts), "Total Students", C["purple"]),
                (str(tp), "Present Today", C["green"]),
                (str(max(0, ts - tp)), "Yet to Mark", C["gold"]),
                ("Verified" if cv else ("Blocked" if not can_mark else "Warning"), self.campus_status.get("reason", ""), c_col),
            ]
        ):
            card = Card(kpi_row, height=72)
            card.grid(row=0, column=i, padx=(0, 12) if i < 3 else 0, sticky="ew")
            card.pack_propagate(False)
            kpi_row.grid_columnconfigure(i, weight=1)
            vl = ctk.CTkLabel(card, text=val, font=("Segoe UI", 18, "bold"), text_color=col)
            vl.pack(pady=(12, 1))
            sl = ctk.CTkLabel(card, text=label[:38], font=TINY, text_color=C["muted"])
            sl.pack()
            kpi_val_labels.append(vl)
            kpi_sub_labels.append(sl)
        self._att_present_lbl = kpi_val_labels[1]
        self._att_yet_lbl = kpi_val_labels[2]
        self._att_campus_val_lbl = kpi_val_labels[3]
        self._att_campus_sub_lbl = kpi_sub_labels[3]

        main_row = ctk.CTkFrame(page, fg_color="transparent")
        main_row.pack(fill="both", expand=True, padx=36, pady=(0, 28))

        # Left: Embedded Camera + Controls (pack bottom controls FIRST so video never pushes buttons off-screen)
        left_card = Card(main_row)
        left_card.pack(side="left", fill="both", expand=True, padx=(0, 14))

        ctrl = ctk.CTkFrame(left_card, fg_color="transparent")
        ctrl.pack(side="bottom", fill="x", padx=18, pady=(0, 14))
        self.att_start_btn = Btn(ctrl, text="▶ Start Camera", width=165, command=self._start_attendance_cam)
        self.att_start_btn.pack(side="left", padx=(0, 8))
        self.att_stop_btn = Btn(
            ctrl,
            text="⏹ Stop Camera",
            width=155,
            fg_color="#DC2626",
            hover_color="#B91C1C",
            text_color="#FFFFFF",
            command=self._stop_attendance_cam,
        )
        self.att_mark_btn = Btn(
            ctrl,
            text="✓ Mark Present",
            width=155,
            fg_color="#059669",
            hover_color="#047857",
            text_color="#FFFFFF",
            command=self._manual_mark_click,
        )
        self.att_resume_btn = GhostBtn(
            ctrl,
            text="↻ Resume Idle",
            width=125,
            command=self._resume_attendance_cam,
        )

        self.att_dwell_bar = ctk.CTkProgressBar(left_card, progress_color=C["purple"])
        self.att_dwell_bar.set(0)
        self.att_dwell_bar.pack(side="bottom", fill="x", padx=18, pady=(0, 10))

        dwell_row = ctk.CTkFrame(left_card, fg_color="transparent")
        dwell_row.pack(side="bottom", fill="x", padx=18, pady=(0, 8))
        self.att_status_lbl = ctk.CTkLabel(dwell_row, text="Idle", font=BOLD, text_color=C["muted"])
        self.att_status_lbl.pack(side="left")
        self.att_live_lbl = ctk.CTkLabel(dwell_row, text="Liveness: --", font=SMALL, text_color=C["muted"])
        self.att_live_lbl.pack(side="right")

        self.att_cam_label = ctk.CTkLabel(
            left_card,
            text="Click 'Start Camera' to launch embedded AI attendance",
            font=BODY,
            text_color=C["muted"],
        )
        self.att_cam_label.pack(fill="both", expand=True, padx=14, pady=(14, 6))

        # Right: Session feed
        right_card = Card(main_row, width=300)
        right_card.pack(side="right", fill="y")
        right_card.pack_propagate(False)
        ctk.CTkLabel(right_card, text="Marked This Session", font=HEAD, text_color=C["white"]).pack(
            anchor="w", padx=18, pady=(16, 4)
        )
        dwell_s = self.db.get_setting("verification_dwell_sec", "1.5")
        idle_s = self.db.get_setting("camera_idle_timeout_sec", "120")
        ctk.CTkLabel(
            right_card,
            text=f"Dwell: {dwell_s}s  |  Idle pause: {idle_s}s",
            font=TINY,
            text_color=C["muted"],
        ).pack(anchor="w", padx=18, pady=(0, 10))

        self.att_feed_scroll = ctk.CTkScrollableFrame(right_card, fg_color="transparent")
        self.att_feed_scroll.pack(fill="both", expand=True, padx=10, pady=(0, 12))
        self._rendered_session_count = 0

    def _start_attendance_cam(self):
        self._refresh_campus_status()
        cv = self.campus_status.get("campus_verified", False)
        can_mark = self.campus_status.get("can_mark", True)
        c_col = C["green"] if cv else (C["red"] if not can_mark else C["gold"])
        if hasattr(self, "_att_campus_val_lbl"):
            self._att_campus_val_lbl.configure(
                text="Verified" if cv else ("Blocked" if not can_mark else "Warning"),
                text_color=c_col,
            )
            self._att_campus_sub_lbl.configure(text=self.campus_status.get("reason", "")[:38])
        if not can_mark:
            return Toast(self, f"Blocked: {self.campus_status.get('reason')}", "error")
        gallery = self.db.load_all_face_embeddings(actor=self.current_user)
        if not gallery:
            return Toast(self, "No enrolled face embeddings found in your scope. Capture student faces first.", "warning")

        self._stop_camera()
        session = self.bk.CameraSession(
            mode="attendance",
            db_module=self.db,
            actor=self.current_user,
            campus_status=self.campus_status,
        )
        self.active_camera = session
        session.start()
        self.att_start_btn.pack_forget()
        self.att_stop_btn.pack(side="left", padx=(0, 8))
        self.att_mark_btn.pack(side="left", padx=(0, 8))
        self.att_resume_btn.pack_forget()

        last_seq = -1

        def poll():
            nonlocal last_seq
            if self.active_camera is not session:
                return
            img, st = session.get_latest()
            seq = st.get("frame_seq", 0)
            if img is not None and seq != last_seq:
                last_seq = seq
                lw = self.att_cam_label.winfo_width()
                lh = self.att_cam_label.winfo_height()
                max_w = max(320, min(640, lw - 16)) if lw > 60 else 580
                max_h = max(240, min(480, lh - 16)) if lh > 60 else 400
                cw, ch = self._fit_cam_size(img, max_w, max_h)
                self._cam_ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(cw, ch))
                self.att_cam_label.configure(image=self._cam_ctk_img, text="")
            if st.get("error"):
                self.att_status_lbl.configure(text=st["error"], text_color=C["red"])
            else:
                col_map = {"success": C["green"], "error": C["red"], "warning": C["gold"], "info": C["purple"]}
                self.att_status_lbl.configure(
                    text=st.get("status_text", ""),
                    text_color=col_map.get(st.get("status_kind"), C["white"]),
                )
                blink_tag = " • Blink OK" if st.get("blink_detected") else ""
                self.att_live_lbl.configure(
                    text=f"Live: {st.get('liveness_score', 0.0):.2f}{blink_tag}",
                    text_color=C["green"] if st.get("liveness_ok") else C["gold"],
                )
                self.att_dwell_bar.set(st.get("dwell_progress", 0.0))
                if st.get("paused_idle"):
                    if not self.att_resume_btn.winfo_manager():
                        self.att_resume_btn.pack(side="right")
                else:
                    if self.att_resume_btn.winfo_manager():
                        self.att_resume_btn.pack_forget()

                marked_list = st.get("marked_today_list", [])
                if len(marked_list) != self._rendered_session_count:
                    self._rendered_session_count = len(marked_list)
                    tp_now = self.db.get_attendance_count_today(actor=self.current_user)
                    self._att_present_lbl.configure(text=str(tp_now))
                    self._att_yet_lbl.configure(text=str(max(0, self._att_total_students - tp_now)))
                    for w in self.att_feed_scroll.winfo_children():
                        w.destroy()
                    for item in marked_list:
                        r = Card(self.att_feed_scroll, height=54)
                        r.pack(fill="x", pady=3, padx=2)
                        ctk.CTkLabel(r, text=item["name"], font=BOLD, text_color=C["white"]).pack(
                            anchor="w", padx=10, pady=(6, 0)
                        )
                        ctk.CTkLabel(
                            r,
                            text=f"GR {item['grno']}  •  {item['time']}",
                            font=TINY,
                            text_color=C["green"],
                        ).pack(anchor="w", padx=10, pady=(0, 6))
            self._cam_after_id = self.after(33, poll)

        self._cam_after_id = self.after(50, poll)

    def _stop_attendance_cam(self):
        self._stop_camera()
        self.att_cam_label.configure(image="", text="Camera stopped. Click 'Start Camera' to resume.")
        self.att_status_lbl.configure(text="Stopped", text_color=C["muted"])
        self.att_dwell_bar.set(0)
        self.att_stop_btn.pack_forget()
        self.att_mark_btn.pack_forget()
        self.att_resume_btn.pack_forget()
        self.att_start_btn.pack(side="left", padx=(0, 8))

    def _resume_attendance_cam(self):
        if self.active_camera is not None:
            self.active_camera.resume_from_idle()
            self.att_resume_btn.pack_forget()

    def _manual_mark_click(self):
        if self.active_camera is None:
            return
        ok, msg = self.active_camera.manual_mark_current()
        Toast(self, msg, "success" if ok else "warning")

    # ── Reports ───────────────────────────────────────────────────────────────

    def show_reports(self):
        self._clear()
        self._nav("Reports")
        page = self._page()

        self._header(page, "Reports", "Attendance data and CSV exports")
        filter_card = Card(page)
        filter_card.pack(fill="x", padx=36, pady=(0, 16))
        fr = ctk.CTkFrame(filter_card, fg_color="transparent")
        fr.pack(fill="x", padx=18, pady=16)

        col1 = ctk.CTkFrame(fr, fg_color="transparent")
        col1.pack(side="left", fill="x", expand=True, padx=(0, 10))
        ctk.CTkLabel(col1, text="Student Name", font=SMALL, text_color=C["white"]).pack(anchor="w", pady=(0, 4))
        self.rep_name = Field(col1, placeholder_text="Search by name")
        self.rep_name.pack(fill="x")

        col_cls = ctk.CTkFrame(fr, fg_color="transparent")
        col_cls.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(col_cls, text="Class", font=SMALL, text_color=C["white"]).pack(anchor="w", pady=(0, 4))
        self._rep_cls_map = {"All Classes": None}
        for cid, cname in self.db.get_all_classes(actor=self.current_user):
            self._rep_cls_map[cname] = cid
        self.rep_cls_var = ctk.StringVar(value="All Classes")
        ctk.CTkComboBox(
            col_cls,
            values=list(self._rep_cls_map.keys()),
            variable=self.rep_cls_var,
            width=170,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
        ).pack()

        col2 = ctk.CTkFrame(fr, fg_color="transparent")
        col2.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(col2, text="From (YYYY-MM-DD)", font=SMALL, text_color=C["white"]).pack(anchor="w", pady=(0, 4))
        self.rep_from = Field(col2, width=130)
        self.rep_from.insert(0, str(datetime.date.today() - datetime.timedelta(days=30)))
        self.rep_from.pack()

        col3 = ctk.CTkFrame(fr, fg_color="transparent")
        col3.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(col3, text="To (YYYY-MM-DD)", font=SMALL, text_color=C["white"]).pack(anchor="w", pady=(0, 4))
        self.rep_to = Field(col3, width=130)
        self.rep_to.insert(0, str(datetime.date.today()))
        self.rep_to.pack()

        btn_col = ctk.CTkFrame(fr, fg_color="transparent")
        btn_col.pack(side="left", pady=(18, 0))
        Btn(btn_col, text="Generate", width=110, command=self._gen_report).pack(pady=(0, 6))
        GhostBtn(btn_col, text="⬇ CSV", width=110, command=self._dl_report).pack()

        self.rep_panel = Card(page)
        self.rep_panel.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        self._gen_report()

    def _validated_report_dates(self):
        d1 = self.rep_from.get().strip()
        d2 = self.rep_to.get().strip()
        datetime.date.fromisoformat(d1)
        datetime.date.fromisoformat(d2)
        return d1, d2

    def _gen_report(self):
        try:
            d1, d2 = self._validated_report_dates()
        except ValueError:
            return Toast(self, "Use YYYY-MM-DD format for From and To dates", "error")

        nm = self.rep_name.get().strip()
        cid = self._rep_cls_map.get(self.rep_cls_var.get())
        recs = self.db.get_attendance_reports(d1, d2, nm or None, class_id=cid, actor=self.current_user)
        for w in self.rep_panel.winfo_children():
            w.destroy()

        top = ctk.CTkFrame(self.rep_panel, fg_color="transparent")
        top.pack(fill="x", padx=20, pady=12)
        ctk.CTkLabel(top, text=f"{len(recs)} record(s) found", font=HEAD, text_color=C["white"]).pack(side="left")

        scroll = ctk.CTkScrollableFrame(self.rep_panel, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        if not recs:
            ctk.CTkLabel(scroll, text="No records match your filters.", text_color=C["muted"]).pack(pady=40)
            return
        for r in recs:
            row = Card(scroll, height=58)
            row.pack(fill="x", pady=4, padx=4)
            col = C["green"] if r[6] == "P" else C["red"]
            ctk.CTkFrame(row, fg_color=col, width=4, corner_radius=4).pack(side="left", fill="y")
            ctk.CTkLabel(row, text=r[0], font=BOLD, text_color=C["white"], width=180, anchor="w").pack(side="left", padx=12)
            ctk.CTkLabel(row, text=f"GR {r[1]} • Class {r[3]}", font=SMALL, text_color=C["muted"], width=170, anchor="w").pack(side="left")
            ctk.CTkLabel(row, text=f"{r[4]}  {r[5]}", font=SMALL, text_color=C["muted"], width=160, anchor="w").pack(side="left")
            ctk.CTkLabel(row, text="Present" if r[6] == "P" else "Absent", font=BOLD, text_color=col).pack(
                side="right", padx=18
            )

    def _dl_report(self):
        try:
            d1, d2 = self._validated_report_dates()
        except ValueError:
            return Toast(self, "Use YYYY-MM-DD format for From and To dates", "error")
        nm = self.rep_name.get().strip()
        cid = self._rep_cls_map.get(self.rep_cls_var.get())
        recs = self.db.get_attendance_reports(d1, d2, nm or None, class_id=cid, actor=self.current_user)
        if not recs:
            return Toast(self, "Nothing to download", "warning")
        fn = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if fn:
            rows = [tuple(r) for r in recs]
            ok = self.bk.export_to_csv(rows, ["Name", "GR", "Roll", "Class", "Date", "Time", "Status"], fn)
            Toast(self, "Downloaded!" if ok else "Export failed", "success" if ok else "error")

    # ── Classes ───────────────────────────────────────────────────────────────

    def show_classes(self):
        self._clear()
        self._nav("Classes")
        page = self._page()

        is_super = self.current_user["role"] == "super_admin"
        hdr = self._header(page, "Classes", "Manage class batches" if is_super else "Your assigned classes")
        if is_super:
            Btn(hdr, text="+ Add Class", width=130, command=self._add_class_form).pack(side="right")

        self.cls_wrap = Card(page)
        self.cls_wrap.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        self.cls_scroll = ctk.CTkScrollableFrame(self.cls_wrap, fg_color="transparent")
        self.cls_scroll.pack(fill="both", expand=True, padx=10, pady=10)
        self._render_classes()

    def _render_classes(self):
        for w in self.cls_scroll.winfo_children():
            w.destroy()
        classes = self.db.get_classes_detailed(actor=self.current_user)
        if not classes:
            ctk.CTkLabel(self.cls_scroll, text="No classes found in your scope.", text_color=C["muted"]).pack(pady=40)
            return
        is_super = self.current_user["role"] == "super_admin"
        for c in classes:
            row = Card(self.cls_scroll, height=72)
            row.pack(fill="x", pady=5, padx=4)
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="both", expand=True, padx=16, pady=12)
            ctk.CTkLabel(info, text=c["name"], font=BOLD, text_color=C["white"], anchor="w").pack(anchor="w")
            ctk.CTkLabel(info, text=c["description"] or "No description", font=SMALL, text_color=C["muted"], anchor="w").pack(anchor="w")
            ctk.CTkLabel(row, text=f"👥 {c['student_count']}", font=SMALL, text_color=C["muted"]).pack(side="left", padx=15)
            if is_super:
                GhostBtn(
                    row,
                    text="Delete",
                    width=75,
                    height=30,
                    font=SMALL,
                    text_color=C["red"],
                    border_color=C["red"],
                    command=lambda cid=c["id"], nm=c["name"]: self._del_class(cid, nm),
                ).pack(side="right", padx=14)

    def _add_class_form(self):
        for w in self.cls_wrap.winfo_children():
            w.destroy()
        c = ctk.CTkFrame(self.cls_wrap, fg_color="transparent")
        c.place(relx=0.5, rely=0.5, anchor="center")
        ctk.CTkLabel(c, text="Add New Class", font=HEAD, text_color=C["white"]).pack(pady=(0, 18))

        row1 = ctk.CTkFrame(c, fg_color="transparent")
        row1.pack(pady=(0, 12))
        ctk.CTkLabel(row1, text="Class ", font=BOLD, text_color=C["muted"]).pack(side="left")
        self.cls_num_entry = Field(row1, placeholder_text="e.g. 10", width=130)
        self.cls_num_entry.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(row1, text="Section ", font=BOLD, text_color=C["muted"]).pack(side="left")
        self.cls_sec_entry = Field(row1, placeholder_text="e.g. A", width=90)
        self.cls_sec_entry.pack(side="left")

        self.cls_desc_entry = Field(c, placeholder_text="Description (optional)", width=300)
        self.cls_desc_entry.pack(pady=(0, 18))

        btns = ctk.CTkFrame(c, fg_color="transparent")
        btns.pack()
        Btn(btns, text="Save", width=120, command=self._save_class).pack(side="left", padx=5)
        GhostBtn(btns, text="Cancel", width=100, command=self.show_classes).pack(side="left", padx=5)

    def _save_class(self):
        num = self.cls_num_entry.get().strip()
        sec_raw = self.cls_sec_entry.get().strip()
        sec = sec_raw.upper() if len(sec_raw) == 1 else sec_raw.capitalize()
        if not num:
            return Toast(self, "Class number is required", "error")
        name = f"Class {num}" + (f" - {sec}" if sec else "")
        try:
            self.db.add_class(name, self.cls_desc_entry.get().strip(), actor=self.current_user)
            Toast(self, f"'{name}' created", "success")
            self.show_classes()
        except Exception as ex:
            Toast(self, str(ex), "error")

    def _del_class(self, cid, name):
        if messagebox.askyesno("Delete Class", f"Delete '{name}'?"):
            try:
                self.db.delete_class(cid, actor=self.current_user)
                Toast(self, f"'{name}' deleted", "success")
                self._render_classes()
            except Exception as ex:
                Toast(self, str(ex), "error")

    # ── Users & Roles (Super Admin) ───────────────────────────────────────────

    def show_users(self):
        if self.current_user["role"] != "super_admin":
            return Toast(self, "Access denied", "error")
        self._clear()
        self._nav("Users")
        page = self._page()

        hdr = self._header(page, "Users & Roles", "Provision Teachers, Principals & class assignments")
        Btn(hdr, text="+ Add Staff Account", width=170, command=self.show_create_user).pack(side="right")

        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.pack(fill="x", padx=36, pady=(0, 14))
        self._usr_query = Field(bar, placeholder_text="🔍  Search by full name or username")
        self._usr_query.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self._usr_query.bind("<KeyRelease>", lambda e: self._render_users())

        self._usr_role_var = ctk.StringVar(value="All Accounts")
        ctk.CTkComboBox(
            bar,
            values=["All Accounts", "Staff Only", "Students Only"],
            variable=self._usr_role_var,
            width=180,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
            command=lambda _: self._render_users(),
        ).pack(side="right")

        card = Card(page)
        card.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        self._usr_scroll = ctk.CTkScrollableFrame(card, fg_color="transparent")
        self._usr_scroll.pack(fill="both", expand=True, padx=10, pady=10)
        self._render_users()

    def _render_users(self):
        for w in self._usr_scroll.winfo_children():
            w.destroy()
        role_sel = self._usr_role_var.get()
        q = self._usr_query.get().strip().lower()
        users = self.db.get_all_users()
        filtered = []
        for u in users:
            if role_sel == "Staff Only" and u["role"] not in ("super_admin", "admin"):
                continue
            if role_sel == "Students Only" and u["role"] != "user":
                continue
            if q and q not in u["full_name"].lower() and q not in u["username"].lower():
                continue
            filtered.append(u)

        if not filtered:
            ctk.CTkLabel(self._usr_scroll, text="No user accounts match the filter.", text_color=C["muted"]).pack(
                pady=40
            )
            return

        for u in filtered:
            row = Card(self._usr_scroll, height=70)
            row.pack(fill="x", pady=4, padx=4)
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="both", expand=True, padx=14, pady=10)

            role_col = C["purple"] if u["role"] == "super_admin" else (C["blue"] if u["role"] == "admin" else C["green"])
            top = ctk.CTkFrame(info, fg_color="transparent")
            top.pack(anchor="w")
            ctk.CTkLabel(top, text=f"{u['full_name']} (@{u['username']})", font=BOLD, text_color=C["white"]).pack(
                side="left"
            )
            ctk.CTkLabel(top, text=f"  •  {ROLE_LABELS.get(u['role'], u['role'])}", font=TINY, text_color=role_col).pack(
                side="left"
            )
            if not u["is_active"]:
                ctk.CTkLabel(top, text="  •  DISABLED", font=TINY, text_color=C["red"]).pack(side="left")

            extra = (
                f"Classes: {u['assigned_classes'] or 'None'}"
                if u["role"] == "admin"
                else f"Last login: {u['last_login_at'] or 'Never'}"
            )
            ctk.CTkLabel(info, text=extra, font=TINY, text_color=C["muted"]).pack(anchor="w")

            uid = u["id"]
            active = bool(u["is_active"])
            GhostBtn(
                row,
                text="Disable" if active else "Enable",
                width=74,
                height=30,
                font=SMALL,
                text_color=C["red"] if active else C["green"],
                border_color=C["red"] if active else C["green"],
                command=lambda x=uid, a=active: self._toggle_user_active(x, not a),
            ).pack(side="right", padx=(4, 12))
            GhostBtn(
                row,
                text="Reset PW",
                width=80,
                height=30,
                font=SMALL,
                command=lambda x=uid, un=u["username"]: self._reset_staff_pw(x, un),
            ).pack(side="right", padx=4)
            if u["role"] == "admin":
                GhostBtn(
                    row,
                    text="Assign Classes",
                    width=115,
                    height=30,
                    font=SMALL,
                    command=lambda x=uid, fn=u["full_name"]: self.show_assign_classes(x, fn),
                ).pack(side="right", padx=4)

    def show_create_user(self):
        if self.current_user["role"] != "super_admin":
            return Toast(self, "Access denied", "error")
        self._clear()
        self._nav("Users")
        page = self._page(scrollable=True)

        hdr = self._header(page, "Create Staff Account", "Provision Teacher or Principal login and class access")
        GhostBtn(hdr, text="← Back to Users", width=150, command=self.show_users).pack(side="right")

        card = Card(page)
        card.pack(padx=80, pady=(0, 32), fill="x")
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=40, pady=28)

        ctk.CTkLabel(inner, text="Full Name", font=BOLD, text_color=C["white"]).pack(anchor="w")
        fn_e = Field(inner, placeholder_text="e.g. Prof. Meera Nair", width=460)
        fn_e.pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(inner, text="Username", font=BOLD, text_color=C["white"]).pack(anchor="w")
        un_e = Field(inner, placeholder_text="e.g. meera.nair", width=460)
        un_e.pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(inner, text="Initial Password (min 6 chars)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        pw_e = Field(inner, show="*", placeholder_text="Create temporary password", width=460)
        pw_e.pack(anchor="w", pady=(4, 12))

        ctk.CTkLabel(inner, text="Role", font=BOLD, text_color=C["white"]).pack(anchor="w")
        role_map = {"Teacher (Admin)": "admin", "Principal (Super Admin)": "super_admin"}
        role_var = ctk.StringVar(value="Teacher (Admin)")
        cls_section = ctk.CTkFrame(inner, fg_color="transparent")

        def on_role_change(choice):
            if role_map.get(choice) == "admin":
                cls_section.pack(fill="x", pady=(6, 14), before=btn_row)
            else:
                cls_section.pack_forget()

        ctk.CTkComboBox(
            inner,
            values=list(role_map.keys()),
            variable=role_var,
            width=460,
            fg_color=C["main"],
            border_color=C["border"],
            button_color=C["purple"],
            command=on_role_change,
        ).pack(anchor="w", pady=(4, 12))

        cls_section.pack(fill="x", pady=(6, 14))
        ctk.CTkLabel(cls_section, text="Assign Classes (Teacher scope)", font=BOLD, text_color=C["white"]).pack(
            anchor="w", pady=(0, 6)
        )
        cls_box = ctk.CTkScrollableFrame(cls_section, width=440, height=160, fg_color=C["main"])
        cls_box.pack(anchor="w")
        cls_vars = {}
        for cid, cname in self.db.get_all_classes():
            v = ctk.BooleanVar(value=False)
            ctk.CTkCheckBox(cls_box, text=cname, variable=v, fg_color=C["purple"]).pack(anchor="w", padx=10, pady=4)
            cls_vars[cid] = v

        def submit():
            if len(pw_e.get()) < 6:
                return Toast(self, "Password must be at least 6 characters", "error")
            db_role = role_map.get(role_var.get(), "admin")
            selected = [cid for cid, v in cls_vars.items() if v.get()]
            try:
                self.db.create_user(
                    un_e.get().strip(),
                    pw_e.get(),
                    db_role,
                    fn_e.get().strip(),
                    must_change_password=True,
                    class_ids=selected if db_role == "admin" else None,
                    actor=self.current_user,
                )
                Toast(self, "Staff account created!", "success")
                self.show_users()
            except Exception as ex:
                Toast(self, str(ex), "error")

        btn_row = ctk.CTkFrame(inner, fg_color="transparent")
        btn_row.pack(anchor="w", pady=(10, 0))
        Btn(btn_row, text="Create Account", width=220, command=submit).pack(side="left", padx=(0, 12))
        GhostBtn(btn_row, text="Cancel", width=130, command=self.show_users).pack(side="left")

    def show_assign_classes(self, user_id: int, full_name: str):
        if self.current_user["role"] != "super_admin":
            return Toast(self, "Access denied", "error")
        self._clear()
        self._nav("Users")
        page = self._page(scrollable=True)

        hdr = self._header(page, f"Assign Classes — {full_name}", "Select classes this teacher can manage and mark")
        GhostBtn(hdr, text="← Back to Users", width=150, command=self.show_users).pack(side="right")

        card = Card(page)
        card.pack(padx=80, pady=(0, 32), fill="x")
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=40, pady=28)

        current = set(self.db.get_teacher_class_ids(user_id))
        box = ctk.CTkScrollableFrame(inner, width=440, height=240, fg_color=C["main"])
        box.pack(anchor="w", pady=(0, 18))
        vars_map = {}
        for cid, cname in self.db.get_all_classes():
            v = ctk.BooleanVar(value=cid in current)
            ctk.CTkCheckBox(box, text=cname, variable=v, fg_color=C["purple"]).pack(anchor="w", padx=10, pady=4)
            vars_map[cid] = v

        def save():
            chosen = [cid for cid, v in vars_map.items() if v.get()]
            self.db.assign_teacher_classes(user_id, chosen, actor=self.current_user)
            Toast(self, "Classes updated!", "success")
            self.show_users()

        btns = ctk.CTkFrame(inner, fg_color="transparent")
        btns.pack(anchor="w")
        Btn(btns, text="Save Assignments", width=220, command=save).pack(side="left", padx=(0, 12))
        GhostBtn(btns, text="Cancel", width=130, command=self.show_users).pack(side="left")

    def _reset_staff_pw(self, user_id: int, username: str):
        temp_pw = self.db.generate_temp_password(8)
        try:
            self.db.admin_reset_password(user_id, temp_pw, actor=self.current_user, must_change=True)
            messagebox.showinfo("Password Reset", f"User: {username}\nNew Temporary Password: {temp_pw}")
        except Exception as ex:
            Toast(self, str(ex), "error")

    def _toggle_user_active(self, user_id: int, new_state: bool):
        try:
            self.db.set_user_active(user_id, new_state, actor=self.current_user)
            self.show_users()
        except Exception as ex:
            Toast(self, str(ex), "error")

    # ── Audit Logs (Super Admin) ──────────────────────────────────────────────

    def show_audit_logs(self):
        if self.current_user["role"] != "super_admin":
            return Toast(self, "Access denied", "error")
        self._clear()
        self._nav("Audit")
        page = self._page()

        self._header(page, "Audit Logs", "Security, login, attendance & terminal history")
        card = Card(page)
        card.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        scroll = ctk.CTkScrollableFrame(card, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=10, pady=10)

        logs = self.db.get_audit_logs(limit=200)
        if not logs:
            ctk.CTkLabel(scroll, text="No audit logs recorded yet.", text_color=C["muted"]).pack(pady=40)
            return
        for lg in logs:
            row = Card(scroll, height=54)
            row.pack(fill="x", pady=3, padx=4)
            ctk.CTkLabel(row, text=lg["timestamp"], font=TINY, text_color=C["muted"], width=140, anchor="w").pack(
                side="left", padx=10
            )
            ctk.CTkLabel(row, text=lg["action"], font=BOLD, text_color=C["purple"], width=190, anchor="w").pack(side="left")
            ctk.CTkLabel(
                row,
                text=f"by {lg['actor_username'] or 'system'} → {lg['target'] or '-'} ({lg['details'] or ''})",
                font=SMALL,
                text_color=C["white"],
                anchor="w",
            ).pack(side="left", fill="x", expand=True)

    # ── Student Read-Only Portal ──────────────────────────────────────────────

    def show_student_portal(self):
        self._clear()
        self._nav("MyAttendance")
        page = self._page(scrollable=True)

        sid = self.current_user.get("student_id")
        if not sid:
            self._header(page, "My Attendance", "No student profile linked.")
            return

        summary = self.db.get_student_attendance_summary(sid)
        st = summary["student"]
        pct = summary["percentage"]
        min_pct = float(self.db.get_setting("min_attendance_pct", "75"))
        eligible = pct >= min_pct

        self._header(
            page,
            f"Welcome, {st['name']}",
            f"{st['class_name']}  •  GR No: {st['grno']}  •  Roll No: {st['rollno']}",
        )

        kpi_row = ctk.CTkFrame(page, fg_color="transparent")
        kpi_row.pack(fill="x", padx=36, pady=(0, 20))
        for i, (icon, col, val, lbl) in enumerate(
            [
                ("📊", C["green"] if eligible else C["red"], f"{pct:.1f}%", "Overall Attendance"),
                ("✅", C["purple"], str(summary["present_days"]), "Days Present"),
                ("📅", C["blue"], str(summary["total_days"]), "Recorded Class Days"),
                ("🎓", C["green"] if eligible else C["gold"], "Eligible" if eligible else f"Below {int(min_pct)}%", "Exam Eligibility"),
            ]
        ):
            c = self._kpi_card(kpi_row, icon, col, val, lbl, "")
            c.grid(row=0, column=i, padx=(0, 14) if i < 3 else 0, sticky="ew")
            kpi_row.grid_columnconfigure(i, weight=1)

        hist = Card(page)
        hist.pack(fill="both", expand=True, padx=36, pady=(0, 32))
        ctk.CTkLabel(hist, text="My Attendance History (Read-Only)", font=HEAD, text_color=C["white"]).pack(
            anchor="w", padx=22, pady=(18, 10)
        )
        if not summary["logs"]:
            ctk.CTkLabel(hist, text="No attendance entries recorded yet.", text_color=C["muted"]).pack(pady=30)
        else:
            for lg in summary["logs"]:
                row = Card(hist, height=52)
                row.pack(fill="x", padx=18, pady=3)
                col = C["green"] if lg["status"] == "P" else C["red"]
                ctk.CTkLabel(row, text=f"{lg['date']}  at  {lg['time']}", font=BOLD, text_color=C["white"]).pack(
                    side="left", padx=14
                )
                campus_tag = "On Campus" if lg["campus_verified"] else "Campus Unverified"
                ctk.CTkLabel(row, text=f"{lg['verification_method']} • {campus_tag}", font=TINY, text_color=C["muted"]).pack(
                    side="left", padx=14
                )
                ctk.CTkLabel(row, text="Present" if lg["status"] == "P" else "Absent", font=BOLD, text_color=col).pack(
                    side="right", padx=14
                )

    # ── Editable Settings & Campus Terminals (Super Admin) ────────────────────

    def show_settings(self):
        if self.current_user["role"] != "super_admin":
            return Toast(self, "Access denied", "error")
        self._clear()
        self._nav("Settings")
        self._refresh_campus_status()
        page = self._page(scrollable=True)

        hdr = self._header(page, "Settings & Campus Security", "Editable AI, liveness, network geofence & backups")
        Btn(hdr, text="💾 Backup DB", width=130, command=self._backup_db_click).pack(side="right")

        s = self.db.get_all_settings()

        # AI + Camera Settings Card
        ai_card = Card(page)
        ai_card.pack(fill="x", padx=36, pady=(0, 18))
        ai_in = ctk.CTkFrame(ai_card, fg_color="transparent")
        ai_in.pack(fill="x", padx=24, pady=20)
        ctk.CTkLabel(ai_in, text="AI Recognition, Liveness & Camera Timers", font=HEAD, text_color=C["white"]).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12)
        )

        cam_e = Field(ai_in, width=220)
        cam_e.insert(0, str(self.cfg.get("camera_index", 0)))
        rec_e = Field(ai_in, width=220)
        rec_e.insert(0, s.get("recognition_threshold", "0.45"))
        live_t_e = Field(ai_in, width=220)
        live_t_e.insert(0, s.get("liveness_threshold", "0.65"))
        dwell_e = Field(ai_in, width=220)
        dwell_e.insert(0, s.get("verification_dwell_sec", "1.5"))
        idle_e = Field(ai_in, width=220)
        idle_e.insert(0, s.get("camera_idle_timeout_sec", "120"))
        min_pct_e = Field(ai_in, width=220)
        min_pct_e.insert(0, s.get("min_attendance_pct", "75"))

        live_mode_var = ctk.StringVar(value=s.get("liveness_mode", "standard"))
        auto_mark_var = ctk.BooleanVar(value=s.get("auto_mark_enabled", "1") == "1")

        rows = [
            ("Camera Device Index (0 = default)", cam_e),
            ("ArcFace Match Threshold (0.30–0.80)", rec_e),
            ("MiniFASNet Liveness Threshold (0.50–0.90)", live_t_e),
            ("Verification Dwell Time (seconds)", dwell_e),
            ("Camera Idle Pause Timeout (seconds)", idle_e),
            ("Minimum Exam Attendance (%)", min_pct_e),
        ]
        for idx, (lbl, widget) in enumerate(rows, start=1):
            ctk.CTkLabel(ai_in, text=lbl, font=BOLD, text_color=C["white"]).grid(row=idx, column=0, sticky="w", pady=6, padx=(0, 24))
            widget.grid(row=idx, column=1, sticky="w", pady=6)

        ctk.CTkLabel(ai_in, text="Liveness Strictness", font=BOLD, text_color=C["white"]).grid(row=7, column=0, sticky="w", pady=6)
        ctk.CTkComboBox(
            ai_in,
            values=["standard", "strict"],
            variable=live_mode_var,
            width=220,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
        ).grid(row=7, column=1, sticky="w", pady=6)

        ctk.CTkCheckBox(
            ai_in,
            text="Enable Auto-Mark after Verification Dwell completes",
            variable=auto_mark_var,
            fg_color=C["purple"],
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(10, 4))

        # Campus & Terminal Card
        net_card = Card(page)
        net_card.pack(fill="x", padx=36, pady=(0, 18))
        ni = ctk.CTkFrame(net_card, fg_color="transparent")
        ni.pack(fill="x", padx=24, pady=20)
        ctk.CTkLabel(ni, text="Campus Geofence (Wi-Fi BSSID + Ethernet LAN + Terminal)", font=HEAD, text_color=C["white"]).pack(
            anchor="w", pady=(0, 6)
        )
        tid = self.campus_status.get("terminal_id", "")
        cur_net = f"Current PC: {tid} | Wi-Fi BSSID: {self.campus_status.get('bssid') or 'None'} | IP: {self.campus_status.get('local_ip') or 'None'} | GW MAC: {self.campus_status.get('gateway_mac') or 'None'}"
        ctk.CTkLabel(ni, text=cur_net, font=SMALL, text_color=C["purple"]).pack(anchor="w", pady=(0, 12))

        ctk.CTkLabel(ni, text="Allowed Campus Wi-Fi BSSIDs (comma-separated)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        bssids_e = Field(ni, width=560)
        bssids_e.insert(0, s.get("campus_bssids", ""))
        bssids_e.pack(anchor="w", pady=(4, 10))

        ctk.CTkLabel(ni, text="Allowed Campus Ethernet/LAN Subnets (CIDR, comma-separated)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        subnets_e = Field(ni, width=560)
        subnets_e.insert(0, s.get("campus_subnets", ""))
        subnets_e.pack(anchor="w", pady=(4, 10))

        ctk.CTkLabel(ni, text="Allowed Gateway MACs (comma-separated)", font=BOLD, text_color=C["white"]).pack(anchor="w")
        gw_e = Field(ni, width=560)
        gw_e.insert(0, s.get("campus_gateway_macs", ""))
        gw_e.pack(anchor="w", pady=(4, 10))

        enf_var = ctk.StringVar(value=s.get("campus_enforcement", "warn"))
        ctk.CTkLabel(ni, text="Campus Enforcement Mode", font=BOLD, text_color=C["white"]).pack(anchor="w")
        ctk.CTkComboBox(
            ni,
            values=["warn", "strict"],
            variable=enf_var,
            width=220,
            fg_color=C["card"],
            border_color=C["border"],
            button_color=C["purple"],
        ).pack(anchor="w", pady=(4, 14))

        def fill_current_network():
            b = self.campus_status.get("bssid", "")
            sub = self.bk.current_network_subnet_cidr(self.campus_status.get("local_ip", ""))
            gm = self.campus_status.get("gateway_mac", "")
            if b and b not in bssids_e.get():
                bssids_e.insert("end", ("," if bssids_e.get().strip() else "") + b)
            if sub and sub not in subnets_e.get():
                subnets_e.insert("end", ("," if subnets_e.get().strip() else "") + sub)
            if gm and gm not in gw_e.get():
                gw_e.insert("end", ("," if gw_e.get().strip() else "") + gm)
            Toast(self, "Populated current network info — click Save Settings to apply", "info")

        def auth_this_terminal():
            self.db.register_terminal(tid, "Authorized Classroom PC", True, actor=self.current_user)
            Toast(self, f"Authorized {tid}", "success")
            self.show_settings()

        btn_strip = ctk.CTkFrame(ni, fg_color="transparent")
        btn_strip.pack(fill="x", pady=(4, 4))
        GhostBtn(btn_strip, text="Use Current Wi-Fi / LAN", width=190, command=fill_current_network).pack(side="left", padx=(0, 10))
        GhostBtn(btn_strip, text="Authorize This PC", width=160, command=auth_this_terminal).pack(side="left")

        def save_all_settings():
            try:
                cam_idx = int(cam_e.get().strip())
                rec_t = float(rec_e.get().strip())
                live_t = float(live_t_e.get().strip())
                dwell_t = float(dwell_e.get().strip())
                idle_t = float(idle_e.get().strip())
                min_p = float(min_pct_e.get().strip())

                if not (0 <= cam_idx <= 16):
                    return Toast(self, "Camera index must be between 0 and 16", "error")
                if not (0.10 <= rec_t <= 0.95):
                    return Toast(self, "Match threshold must be between 0.10 and 0.95", "error")
                if not (0.10 <= live_t <= 0.99):
                    return Toast(self, "Liveness threshold must be between 0.10 and 0.99", "error")
                if not (0.30 <= dwell_t <= 10.0):
                    return Toast(self, "Verification dwell must be between 0.3 and 10.0 seconds", "error")
                if not (0 <= idle_t <= 3600):
                    return Toast(self, "Camera idle timeout must be between 0 and 3600 seconds", "error")
                if not (1 <= min_p <= 100):
                    return Toast(self, "Min attendance % must be between 1 and 100", "error")

                self.cfg["camera_index"] = cam_idx
                self.cfg["verification_dwell_sec"] = dwell_t
                self.cfg["camera_idle_timeout_sec"] = idle_t
                self.bk.save_config(self.cfg)

                self.db.set_settings_bulk(
                    {
                        "recognition_threshold": f"{rec_t:.2f}",
                        "liveness_threshold": f"{live_t:.2f}",
                        "verification_dwell_sec": f"{dwell_t:.2f}",
                        "camera_idle_timeout_sec": f"{int(idle_t)}",
                        "liveness_mode": live_mode_var.get(),
                        "auto_mark_enabled": "1" if auto_mark_var.get() else "0",
                        "min_attendance_pct": f"{int(min_p)}",
                        "campus_bssids": bssids_e.get().strip(),
                        "campus_subnets": subnets_e.get().strip(),
                        "campus_gateway_macs": gw_e.get().strip(),
                        "campus_enforcement": enf_var.get(),
                    },
                    actor=self.current_user,
                )
                self._refresh_campus_status()
                Toast(self, "Settings saved!", "success")
                self.show_settings()
            except ValueError:
                Toast(self, "Enter valid numeric values for thresholds and timers", "error")
            except Exception as ex:
                Toast(self, str(ex), "error")

        Btn(page, text="💾 Save All Settings", width=220, command=save_all_settings).pack(anchor="w", padx=36, pady=(4, 32))

    def _backup_db_click(self):
        default_name = f"attendance_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        fp = filedialog.asksaveasfilename(initialfile=default_name, defaultextension=".db", filetypes=[("SQLite DB", "*.db")])
        if fp:
            try:
                self.db.backup_database(fp)
                self.db.log_audit("DB_BACKUP_CREATED", target=fp, actor=self.current_user)
                Toast(self, "WAL-safe backup created!", "success")
            except Exception as ex:
                Toast(self, str(ex), "error")

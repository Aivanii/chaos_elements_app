from __future__ import annotations

import json
import logging
import math
import faulthandler
import sys
import traceback
import os
import queue
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont, messagebox
from automation import DungeonAutomation, canonical_hotkey
from diagnostics import diagnostic_log_path, open_diagnostic_log

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
except Exception:
    Image = ImageDraw = ImageFilter = ImageTk = None

APP_NAME = "Хроники Хаоса — приоритет стихий"
DEFAULT_ORDER = ["earth", "fire", "water", "any"]


BG = "#020203"
WHITE = "#FAFBFF"
SOFT_WHITE = "#E5E8F0"
MUTED = "#AAB0BD"
DIM = "#707786"
LINE = "#272B35"

ELEMENTS = {
    "earth": {
        "name": "Земля", "subtitle": "СИЛА ПРИРОДЫ",
        "description": "Стойкость и мощь земли", "accent": "#69E6A8",
        "accent_bright": "#B7FFD8", "glow": (71, 222, 155),
    },
    "water": {
        "name": "Вода", "subtitle": "ПОТОК ЭНЕРГИИ",
        "description": "Гибкость и сила потока", "accent": "#70BBFF",
        "accent_bright": "#C6E6FF", "glow": (88, 174, 255),
    },
    "fire": {
        "name": "Огонь", "subtitle": "ПЛАМЯ СРАЖЕНИЯ",
        "description": "Ярость и энергия пламени", "accent": "#FF786C",
        "accent_bright": "#FFD0CA", "glow": (255, 104, 91),
    },
    "any": {
        "name": "Любая", "subtitle": "ВСЕ СТИХИИ",
        "description": "Все стихии одновременно", "accent": "#C4A5FF",
        "accent_bright": "#E7D9FF", "glow": (181, 143, 255),
    },
}


class ChaosPriorityApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1220x800")
        self.root.minsize(1020, 760)
        self.root.configure(bg=BG)

        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0, relief="flat")
        self.canvas.pack(fill="both", expand=True)

        self.order, self.hotkey = self.load_settings()
        self.drag_element: str | None = None
        self.drag_last_x = 0.0
        self.current_x: dict[str, float] = {}
        self.current_y: dict[str, float] = {}
        self.slot_x: dict[str, float] = {}
        self.card_positions: list[tuple[str, float, float]] = []
        self.card_images: dict[tuple[int, int], object] = {}
        self.hovered: str | None = None
        self.hover_progress: dict[str, float] = {key: 0.0 for key in ELEMENTS}
        self.hover_jobs: dict[str, str] = {}
        self.glint_items: dict[str, int] = {}
        self.hover_lines: dict[str, int] = {}
        self.icon_offsets: dict[str, float] = {key: 0.0 for key in ELEMENTS}
        self.shimmer_job: str | None = None
        self.shimmer_phase = 0.0
        self.resize_job: str | None = None
        self.motion_job: str | None = None
        self.motion_started = 0.0
        self.motion_data: dict[str, tuple[float, float, float, float]] = {}
        self.status_message = "Порядок автоматически сохраняется"
        self.status_color = "#CFD4DF"
        self.auto_state = "stopped"
        self.auto_detail = "Автовыбор выключен"
        self.automation_events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.next_scan_deadline: float | None = None
        self.timer_phase = "idle"
        self.timer_text: int | None = None
        self.font_family = self.choose_font()
        self.font_family_display = self.choose_display_font()


        self.save_queue: queue.Queue[tuple[int, dict[str, object]] | None] = queue.Queue(maxsize=1)
        self.save_results: queue.Queue[tuple[int, bool, str]] = queue.Queue()
        self.save_version = 0
        self.save_thread = threading.Thread(target=self.save_worker, daemon=True)
        self.save_thread.start()
        self.root.after(60, self.poll_save_results)

        self.automation = DungeonAutomation(
            get_order=lambda: self.order.copy(),
            on_status=lambda message: self.automation_events.put(("status", message)),
            on_state=lambda state: self.automation_events.put(("state", state)),
            on_countdown=lambda seconds: self.automation_events.put(("countdown", seconds)),
            on_error=self.on_automation_error,
            hotkey=self.hotkey,
        )
        self.root.after(100, self.poll_automation_events)
        self.root.after(450, self.enable_global_hotkey)
        self.root.after(100, self.update_countdown_display)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.canvas.bind("<Configure>", self.on_resize)
        self.canvas.bind("<B1-Motion>", self.drag_motion)
        self.canvas.bind("<ButtonRelease-1>", self.end_drag)
        self.root.bind("<Escape>", lambda _event: self.cancel_drag())
        self.render()
        self.start_shimmer()

    @property
    def config_path(self) -> Path:
        return Path.home() / ".chaos_elements_priority.json"

    def choose_font(self) -> str:
        families = set(tkfont.families(self.root))
        candidates = ("Inter", "SF Pro Text", "Avenir Next", "Segoe UI Variable",
                      "Segoe UI", "Aptos", "Helvetica Neue", "Arial")
        return next((name for name in candidates if name in families), "TkDefaultFont")

    def choose_display_font(self) -> str:
        families = set(tkfont.families(self.root))
        candidates = ("Inter Display", "SF Pro Display", "Avenir Next", "Segoe UI Variable",
                      "Segoe UI", "Aptos Display", "Helvetica Neue", "Arial")
        return next((name for name in candidates if name in families), self.font_family)

    def load_settings(self) -> tuple[list[str], str]:
        order = DEFAULT_ORDER.copy()
        hotkey = "Ё"
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            loaded = data.get("order", [])
            if isinstance(loaded, list) and len(loaded) == 4 and set(loaded) == set(ELEMENTS):
                order = loaded


            hotkey_version = int(data.get("hotkey_version", 1) or 1)
            if hotkey_version >= 3:
                try:
                    hotkey = canonical_hotkey(data.get("hotkey", "Ё"))
                except (TypeError, ValueError):
                    hotkey = "Ё"
            else:
                hotkey = "Ё"
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return order, hotkey

    def save_worker(self) -> None:

        while True:
            task = self.save_queue.get()
            if task is None:
                self.save_queue.task_done()
                return
            version, snapshot = task
            ok, message = True, "Настройки сохранены"
            tmp_name = None
            try:
                path = self.config_path
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=str(path.parent),
                    prefix=".chaos-priority-", suffix=".tmp", delete=False
                ) as temp:
                    tmp_name = temp.name
                    json.dump(snapshot, temp, ensure_ascii=False, indent=2)
                    temp.flush()
                    os.fsync(temp.fileno())
                os.replace(tmp_name, path)
            except OSError as exc:
                ok, message = False, f"Ошибка сохранения: {exc}"
                if tmp_name:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
            self.save_results.put((version, ok, message))
            self.save_queue.task_done()

    def save_settings(self) -> None:
        self.save_version += 1
        version = self.save_version
        snapshot = {"order": self.order.copy(), "hotkey": self.hotkey, "hotkey_version": 3}
        self.status_message = "Сохраняю изменения…"
        self.status_color = "#F1F3F8"
        try:
            while True:
                self.save_queue.get_nowait()
                self.save_queue.task_done()
        except queue.Empty:
            pass
        self.save_queue.put_nowait((version, snapshot))
        self.update_status()

    def save_order(self) -> None:
        self.save_settings()

    def poll_save_results(self) -> None:
        try:
            while True:
                version, ok, message = self.save_results.get_nowait()
                if version == self.save_version:
                    self.status_message = message if ok else message
                    self.status_color = "#D8FFE9" if ok else "#FF9B92"
                    self.update_status()
        except queue.Empty:
            pass
        try:
            self.root.after(60, self.poll_save_results)
        except tk.TclError:
            pass

    @staticmethod
    def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                     radius: float, *, fill: str, outline: str = "", width: int = 1,
                     tags=()) -> int:
        r = max(2, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
        points = [x1+r,y1,x2-r,y1,x2,y1,x2,y1+r,x2,y2-r,x2,y2,
                  x2-r,y2,x1+r,y2,x1,y2,x1,y2-r,x1,y1+r,x1,y1]
        return canvas.create_polygon(points, smooth=True, splinesteps=24,
                                     fill=fill, outline=outline, width=width, tags=tags)

    def draw_text(self, x: float, y: float, text: str, *, size: int = 12,
                  color: str = WHITE, weight: str = "normal", anchor: str = "nw",
                  display: bool = False, tags=()) -> int:
        family = self.font_family_display if display else self.font_family
        return self.canvas.create_text(x, y, text=text, fill=color, anchor=anchor,
                                       font=(family, size, weight), tags=tags)

    def draw_background(self, width: int, height: int) -> None:
        self.canvas.create_rectangle(0, 0, width, height, fill=BG, outline="")

        self.canvas.create_line(0, 1, width, 1, fill="#343946", width=1)
        self.canvas.create_line(0, height - 1, width, height - 1, fill="#101116", width=1)

    def draw_header(self, width: int) -> None:

        self.rounded_rect(self.canvas, 50, 34, 76, 60, 8,
                          fill="#08090D", outline="#535A68", width=1)
        self.canvas.create_line(56, 47, 63, 54, fill=WHITE, width=2, capstyle=tk.ROUND)
        self.canvas.create_line(63, 54, 70, 40, fill=WHITE, width=2, capstyle=tk.ROUND)
        self.draw_text(88, 37, "HEROES OF CHAOS   /   ELEMENTAL PRIORITY",
                       size=10, color="#D8DCE6", weight="bold")

        self.draw_text(48, 76, "Приоритет стихий", size=36,
                       color=WHITE, weight="bold", display=True)
        self.draw_text(51, 126, "Выстрой стихии по важности — слева направо",
                       size=14, color="#D7DBE5")

        badge_w, bx = 170, width - 220
        self.rounded_rect(self.canvas, bx, 84, bx + badge_w, 122, 13,
                          fill="#050609", outline="#3A3F4A", width=1)
        self.canvas.create_line(bx + 13, 85, bx + badge_w - 13, 85,
                                fill="#AEB5C3", width=1)
        self.draw_text(bx + 18, 93, "04", size=18, color=WHITE,
                       weight="bold", display=True)
        self.draw_text(bx + 53, 99, "СТИХИИ", size=10,
                       color="#E2E5EC", weight="bold")
        self.canvas.create_line(50, 166, width - 50, 166, fill="#252A34", width=1)
        self.draw_automation_controls(width)
        self.draw_text(50, 236, "ПРИОРИТЕТЫ СТИХИЙ", size=10,
                       color="#F0F2F7", weight="bold", tags=("section_heading",))
        self.draw_text(width - 50, 236, "ПЕРЕТАСКИВАЙ СЛЕВА НАПРАВО", size=9,
                       color="#9CA3B1", weight="bold", anchor="ne", tags=("section_heading",))

    def draw_automation_controls(self, width: int) -> None:
        self.canvas.delete("automation_ui")
        y1, y2 = 183, 229

        def control(x1: int, x2: int, label: str, tag: str, *, primary: bool = False,
                    enabled: bool = True) -> None:
            fill = "#F7F8FC" if primary and enabled else "#08090D"
            outline = "#F7F8FC" if primary and enabled else ("#555D6B" if enabled else "#292D36")
            text_color = "#050609" if primary and enabled else (WHITE if enabled else "#777E8B")
            self.rounded_rect(self.canvas, x1, y1, x2, y2, 13,
                              fill=fill, outline=outline, width=1,
                              tags=("automation_ui", tag))
            self.canvas.create_line(x1+12, y1+1, x2-12, y1+1,
                                    fill="#FFFFFF" if enabled else "#414650",
                                    width=1, tags=("automation_ui", tag))
            self.draw_text((x1+x2)/2, y1+13, label, size=10,
                           color=text_color, weight="bold", anchor="center",
                           tags=("automation_ui", tag))
            if enabled:
                self.canvas.tag_bind(tag, "<Button-1>", lambda _e, key=tag: self.on_automation_control(key))
                self.canvas.tag_bind(tag, "<Enter>", lambda _e: self.canvas.configure(cursor="hand2"))
                self.canvas.tag_bind(tag, "<Leave>", lambda _e: self.canvas.configure(cursor=""))

        running = self.automation.running if hasattr(self, "automation") else False
        paused = self.automation.paused if running else False
        control(50, 160, "ЗАПУЩЕНО" if running else "НАЧАТЬ", "auto_start",
                primary=True, enabled=not running)
        control(171, 281, "ПРОДОЛЖИТЬ" if paused else "ПАУЗА", "auto_pause",
                enabled=running)
        control(292, 368, "СТОП", "auto_stop", enabled=running)
        control(379, 493, "СВЕРНУТЬ", "auto_minimize", enabled=True)

        state_label = {
            "stopped": "АВТОВЫБОР ВЫКЛЮЧЕН",
            "running": "АВТОВЫБОР АКТИВЕН",
            "paused": "ПАУЗА",
            "waiting_ocr": "ОЖИДАЮ РАСПОЗНАВАНИЕ",
            "error": "ТРЕБУЕТСЯ ВНИМАНИЕ",
        }.get(self.auto_state, "АВТОВЫБОР")
        state_color = (
            "#FF9B92" if self.auto_state == "error"
            else ("#E7EAF1" if self.auto_state in ("running", "waiting_ocr") else "#AAB1BE")
        )
        self.draw_text(514, 188, state_label, size=10, color=state_color,
                       weight="bold", tags=("automation_ui",))
        detail = self.auto_detail
        if len(detail) > 34:
            detail = detail[:31] + "…"
        self.draw_text(514, 207, detail, size=9, color="#AEB5C2",
                       tags=("automation_ui",))


        key_x1, key_x2 = width-250, width-50
        self.rounded_rect(self.canvas, key_x1, y1, key_x2, y2, 13,
                          fill="#07080B", outline="#3D4350", width=1,
                          tags=("automation_ui", "auto_hotkey"))
        self.draw_text(key_x1+14, y1+7, "ЗАПУСК / ПАУЗА", size=8,
                       color="#C7CEDA", weight="bold", tags=("automation_ui", "auto_hotkey"))
        self.draw_text(key_x2-14, y1+6, self.hotkey, size=17,
                       color=WHITE, weight="bold", anchor="ne", display=True,
                       tags=("automation_ui", "auto_hotkey"))
        self.canvas.create_line(key_x1+12, y1+1, key_x2-12, y1+1,
                                fill="#FFFFFF", width=1, tags=("automation_ui", "auto_hotkey"))
        self.canvas.tag_bind("auto_hotkey", "<Button-1>", lambda _e: self.show_hotkey_menu())
        self.canvas.tag_bind("auto_hotkey", "<Enter>", lambda _e: self.canvas.configure(cursor="hand2"))
        self.canvas.tag_bind("auto_hotkey", "<Leave>", lambda _e: self.canvas.configure(cursor=""))

    def on_automation_control(self, control: str) -> None:

        try:
            if control == "auto_start":
                if not self.automation.running:
                    started = self.automation.start()
                    if not started:
                        self.auto_state = "error"
            elif control == "auto_pause":
                self.automation.toggle_pause()
            elif control == "auto_stop":
                self.automation.stop()
            elif control == "auto_minimize":
                self.root.iconify()
        except Exception as exc:
            self.auto_state = "error"
            self.auto_detail = f"Ошибка запуска: {exc}"
            self.status_message = self.auto_detail
            self.status_color = "#FF9B92"
            self.update_status()
            try:
                messagebox.showerror(
                    "Не удалось запустить автовыбор",
                    f"Приложение продолжит работать.\n\n{exc}",
                    parent=self.root,
                )
            except tk.TclError:
                pass
        self.draw_automation_controls(max(1020, self.canvas.winfo_width()))

    def show_hotkey_menu(self) -> None:

        dialog = tk.Toplevel(self.root)
        dialog.title("Горячая клавиша")
        dialog.configure(bg="#08090D")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("430x285")

        tk.Label(
            dialog, text="ГЛОБАЛЬНАЯ КЛАВИША", bg="#08090D", fg=WHITE,
            font=(self.font_family_display, 15, "bold"),
        ).pack(anchor="w", padx=24, pady=(22, 6))
        tk.Label(
            dialog,
            text="Нажми клавишу, когда окно свернуто или игра активна.\nЕсли автоматизация выключена — запустится; если работает — пауза / продолжение.",
            bg="#08090D", fg="#AAB0BD", justify="left",
            font=(self.font_family, 10),
        ).pack(anchor="w", padx=24, pady=(0, 14))

        value = tk.StringVar(value=self.hotkey)
        entry = tk.Entry(
            dialog, textvariable=value, bg="#111319", fg=WHITE,
            insertbackground=WHITE, relief="flat", bd=0,
            font=(self.font_family_display, 18, "bold"), justify="center",
            highlightthickness=1, highlightbackground="#343A47",
            highlightcolor="#F7F8FC",
        )
        entry.pack(fill="x", padx=24, ipady=10)
        entry.focus_set()

        hint = tk.Label(
            dialog, text="По умолчанию: Ё. Можно записать другую клавишу или сочетание.",
            bg="#08090D", fg="#7F8796", font=(self.font_family, 9),
        )
        hint.pack(anchor="w", padx=24, pady=(8, 12))

        capture_state = {"active": False, "pressed": set(), "recorded": []}
        capture_button = tk.Button(
            dialog, text="ЗАПИСАТЬ СОЧЕТАНИЕ С КЛАВИАТУРЫ",
            command=lambda: begin_capture(), bg="#171A22", fg=WHITE,
            activebackground="#252B37", activeforeground=WHITE,
            relief="flat", bd=0, cursor="hand2", font=(self.font_family, 9, "bold"),
        )
        capture_button.pack(fill="x", padx=24, ipady=9)

        def stop_capture() -> None:
            if capture_state["active"]:
                capture_state["active"] = False
                try:
                    dialog.unbind("<KeyPress>")
                    dialog.unbind("<KeyRelease>")
                except tk.TclError:
                    pass
            capture_button.configure(state="normal", text="ЗАПИСАТЬ СОЧЕТАНИЕ С КЛАВИАТУРЫ")

        def key_name(keysym: str, char: str = "") -> str | None:
            if char and char.casefold() == "ё":
                return "Ё"
            if keysym.casefold() in {"cyrillic_io", "ydiaeresis", "ё", "grave", "asciitilde"}:
                return "Ё"
            mapping = {
                "Control_L": "Ctrl", "Control_R": "Ctrl",
                "Alt_L": "Alt", "Alt_R": "Alt", "Option_L": "Alt", "Option_R": "Alt",
                "Shift_L": "Shift", "Shift_R": "Shift",
                "Meta_L": "Cmd", "Meta_R": "Cmd", "Command_L": "Cmd", "Command_R": "Cmd",
                "Super_L": "Cmd", "Super_R": "Cmd",
                "Escape": "Esc", "Return": "Enter", "KP_Enter": "Enter",
                "BackSpace": "Backspace",
                "space": "Space", "Prior": "PageUp", "Next": "PageDown",
            }
            if keysym in mapping:
                return mapping[keysym]
            if len(keysym) == 1 and keysym.isalnum():
                return keysym.upper()
            if keysym.upper().startswith("F") and keysym[1:].isdigit():
                return keysym.upper()
            candidate = keysym[:1].upper() + keysym[1:]
            return candidate if candidate in {
                "Tab", "BackSpace", "Delete", "Insert", "Home", "End",
                "Up", "Down", "Left", "Right",
            } else None

        def begin_capture() -> None:
            capture_state["active"] = True
            capture_state["pressed"].clear()
            capture_state["recorded"].clear()
            capture_button.configure(state="disabled", text="НАЖМИ И УДЕРЖИ НУЖНЫЕ КЛАВИШИ")
            hint.configure(text="Удерживай сочетание одновременно, затем отпусти все клавиши.", fg="#DDE2EC")
            dialog.focus_force()

            def key_down(event):
                name = key_name(event.keysym, getattr(event, "char", ""))
                if name:
                    capture_state["pressed"].add(name)
                    if name not in capture_state["recorded"]:
                        capture_state["recorded"].append(name)
                    value.set(" + ".join(capture_state["recorded"]))
                return "break"

            def key_up(event):
                name = key_name(event.keysym, getattr(event, "char", ""))
                if name:
                    capture_state["pressed"].discard(name)
                if not capture_state["pressed"] and capture_state["recorded"]:
                    try:
                        value.set(canonical_hotkey("+".join(capture_state["recorded"])))
                        hint.configure(text="Сочетание записано. Нажми «Сохранить».", fg="#B7FFD8")
                    except ValueError as exc:
                        hint.configure(text=str(exc), fg="#FF9B92")
                    stop_capture()
                    entry.focus_set()
                return "break"

            dialog.bind("<KeyPress>", key_down)
            dialog.bind("<KeyRelease>", key_up)

        def save() -> None:
            try:
                normalized = canonical_hotkey(value.get())
            except ValueError as exc:
                messagebox.showwarning("Неверное сочетание", str(exc), parent=dialog)
                return
            stop_capture()
            if self.set_hotkey(normalized):
                dialog.destroy()

        bottom = tk.Frame(dialog, bg="#08090D")
        bottom.pack(fill="x", padx=24, pady=(16, 20))
        tk.Button(
            bottom, text="ОТМЕНА", command=dialog.destroy, bg="#101218", fg="#B7BFCC",
            activebackground="#202530", activeforeground=WHITE, relief="flat", bd=0,
            cursor="hand2", font=(self.font_family, 9, "bold"), padx=16, pady=9,
        ).pack(side="left")
        tk.Button(
            bottom, text="СОХРАНИТЬ", command=save, bg="#F7F8FC", fg="#050609",
            activebackground="#FFFFFF", activeforeground="#050609", relief="flat", bd=0,
            cursor="hand2", font=(self.font_family, 9, "bold"), padx=18, pady=9,
        ).pack(side="right")
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.bind("<Return>", lambda _event: save())

    def set_hotkey(self, value: str) -> bool:
        try:
            value = canonical_hotkey(value)
        except ValueError as exc:
            messagebox.showwarning("Неверное сочетание", str(exc), parent=self.root)
            return False
        changed = self.automation.set_hotkey(value)
        if changed:
            self.hotkey = value
            self.save_settings()
        else:
            self.hotkey = self.automation.hotkey
        self.draw_automation_controls(max(1020, self.canvas.winfo_width()))
        return changed

    def on_automation_error(self, message: str) -> None:
        logging.error("Automation error: %s", message)
        self.automation_events.put(("error", message))

    def poll_automation_events(self) -> None:
        changed = False
        try:
            while True:
                kind, value = self.automation_events.get_nowait()
                if kind == "state":
                    self.auto_state = value
                    changed = True
                elif kind == "status":
                    self.auto_detail = value
                    changed = True
                elif kind == "countdown":
                    if value is None:
                        self.next_scan_deadline = None
                        self.timer_phase = "idle"
                    elif isinstance(value, (int, float)) and value <= 0:
                        self.next_scan_deadline = None
                        self.timer_phase = "scan"
                    else:
                        self.next_scan_deadline = time.monotonic() + float(value)
                        self.timer_phase = "countdown"
                    changed = True
                elif kind == "error":
                    self.auto_detail = str(value)
                    changed = True
                    try:
                        messagebox.showerror(
                            "Автоматизация не запущена или приостановлена",
                            value,
                            parent=self.root,
                        )
                    except tk.TclError:
                        pass
        except queue.Empty:
            pass
        if changed and not self.drag_element and not self.motion_job:
            self.draw_automation_controls(max(1020, self.canvas.winfo_width()))
        try:
            self.root.after(100, self.poll_automation_events)
        except tk.TclError:
            pass

    def enable_global_hotkey(self) -> None:
        try:
            if self.automation.enable_hotkey():
                self.auto_detail = f"Глобальная клавиша {self.hotkey} готова"
                self.draw_automation_controls(max(1020, self.canvas.winfo_width()))
            else:
                self.auto_state = "error"
                self.auto_detail = getattr(self.automation, "_hotkey_start_error", "Глобальная клавиша недоступна")
                self.draw_automation_controls(max(1020, self.canvas.winfo_width()))
        except Exception as exc:
            logging.exception("Could not enable global hotkey")
            self.auto_state = "error"
            self.auto_detail = str(exc)
            self.draw_automation_controls(max(1020, self.canvas.winfo_width()))

    def update_countdown_display(self) -> None:
        try:
            if self.timer_text is not None:
                if self.auto_state == "paused":
                    label = "АВТОВЫБОР НА ПАУЗЕ"
                elif self.auto_state == "stopped":
                    label = "НАЖМИ Ё ДЛЯ ЗАПУСКА"
                elif self.auto_state == "error":
                    label = "ПРОВЕРКА НЕ ВЫПОЛНЯЕТСЯ"
                elif self.timer_phase == "scan":
                    label = "ПРОВЕРКА ЭКРАНА…"
                elif self.next_scan_deadline is not None:
                    remaining = max(0.0, self.next_scan_deadline - time.monotonic())
                    label = f"СЛЕД. ПРОВЕРКА ЧЕРЕЗ {remaining:0.1f} С"
                else:
                    label = "ПОДГОТОВКА ПРОВЕРКИ…"
                self.canvas.itemconfigure(self.timer_text, text=label)
        except tk.TclError:
            return
        try:
            self.root.after(100, self.update_countdown_display)
        except tk.TclError:
            pass

    def on_close(self) -> None:
        try:
            self.automation.shutdown()
        except Exception:
            pass
        try:
            self.save_queue.put_nowait(None)
        except queue.Full:
            pass
        self.root.destroy()

    def draw_priority_direction(self, card_y: float) -> None:
        if len(self.card_positions) != 4:
            return
        centers = [(left + right) / 2 for _, left, right in self.card_positions]
        first, last = centers[0], centers[-1]
        label_y, line_y = card_y - 49, card_y - 17
        self.draw_text(first, label_y, "МАКСИМАЛЬНЫЙ", size=10,
                       color=WHITE, weight="bold", anchor="center")
        self.draw_text(last, label_y, "МИНИМАЛЬНЫЙ", size=10,
                       color="#AEB4C0", weight="bold", anchor="center")
        self.canvas.create_line(first - 2, line_y, last + 10, line_y,
                                fill="#424957", width=2, capstyle=tk.ROUND)
        self.canvas.create_line(first - 2, line_y, last + 10, line_y,
                                fill="#F2F4F8", width=1, arrow=tk.LAST,
                                arrowshape=(9, 10, 4), capstyle=tk.ROUND)
        for element_id, cx in zip(self.order, centers):
            self.canvas.create_line(cx, line_y - 4, cx, line_y + 4,
                                    fill=ELEMENTS[element_id]["accent"], width=2,
                                    capstyle=tk.ROUND)

    def make_glass_card(self, width: int, height: int):

        if Image is None or ImageDraw is None or ImageTk is None:
            return None
        scale = 2
        w, h = width * scale, height * scale
        radius = 24 * scale
        image = Image.new("RGBA", (w, h), (0, 0, 0, 0))


        shadow_mask = Image.new("L", (w, h), 0)
        smd = ImageDraw.Draw(shadow_mask)
        smd.rounded_rectangle((8*scale, 10*scale, w-2*scale, h-2*scale),
                              radius=radius, fill=150)
        shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(9 * scale))
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 210))
        shadow.putalpha(shadow_mask)
        image.alpha_composite(shadow)


        panel = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        pd = ImageDraw.Draw(panel)
        pd.rounded_rectangle((1, 1, w-2, h-2), radius=radius,
                             fill=(5, 6, 9, 246))

        sheen = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sheen)
        sd.rounded_rectangle((2*scale, 2*scale, w-3*scale, int(h*.29)),
                             radius=radius, fill=(255, 255, 255, 7))
        sd.line((24*scale, 2*scale, w-45*scale, 2*scale),
                fill=(255, 255, 255, 100), width=1*scale)
        sd.line((28*scale, 5*scale, w-70*scale, 5*scale),
                fill=(255, 255, 255, 24), width=1*scale)
        sheen = sheen.filter(ImageFilter.GaussianBlur(3 * scale))
        panel.alpha_composite(sheen)


        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((1, 1, w-2, h-2), radius=radius, fill=255)
        panel.putalpha(Image.composite(panel.getchannel("A"), Image.new("L", (w, h), 0), mask))
        image.alpha_composite(panel)
        border = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(border)
        bd.rounded_rectangle((1*scale, 1*scale, w-2*scale, h-2*scale),
                             radius=radius, outline=(239, 243, 252, 82), width=1*scale)
        bd.rounded_rectangle((5*scale, 5*scale, w-6*scale, h-6*scale),
                             radius=20*scale, outline=(255, 255, 255, 13), width=1*scale)
        image.alpha_composite(border)
        return ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.LANCZOS))

    def draw_icon(self, element_id: str, cx: float, cy: float,
                  card_tag: str, icon_tag: str) -> None:

        d = ELEMENTS[element_id]
        white, accent = "#F8FAFF", d["accent"]
        w = 3
        tags = (card_tag, icon_tag)

        if element_id == "water":

            pts = [cx, cy-28, cx+18, cy-3, cx+18, cy+10, cx+11, cy+22,
                   cx, cy+27, cx-11, cy+22, cx-18, cy+10, cx-18, cy-3]
            self.canvas.create_polygon(pts, smooth=True, splinesteps=28,
                                       fill="", outline=white, width=w, tags=tags)
            self.canvas.create_arc(cx-9, cy+4, cx+9, cy+17, start=205, extent=130,
                                   style="arc", outline=accent, width=2, tags=tags)

        elif element_id == "fire":

            pts = [cx+1, cy-29, cx+14, cy-9, cx+17, cy+7, cx+10, cy+22,
                   cx, cy+27, cx-13, cy+20, cx-17, cy+6, cx-10, cy-8,
                   cx-6, cy+2, cx-2, cy-13]
            self.canvas.create_polygon(pts, smooth=True, splinesteps=28,
                                       fill="", outline=white, width=w, tags=tags)
            self.canvas.create_line(cx+1, cy+17, cx+5, cy+7,
                                    fill=accent, width=3, capstyle=tk.ROUND, tags=tags)

        elif element_id == "earth":

            self.canvas.create_line(cx-27, cy+20, cx-9, cy-9, cx+1, cy+6,
                                    cx+13, cy-18, cx+28, cy+20,
                                    fill=white, width=w, capstyle=tk.ROUND,
                                    joinstyle=tk.ROUND, tags=tags)
            self.canvas.create_line(cx-20, cy+20, cx+23, cy+20,
                                    fill=accent, width=2, capstyle=tk.ROUND, tags=tags)
            self.canvas.create_line(cx+1, cy+6, cx+13, cy-18,
                                    fill=accent, width=2, capstyle=tk.ROUND, tags=tags)

        else:

            colors = ("#70E8AD", "#78BEFF", "#FF8175", "#C7A8FF")
            positions = ((-12, -12), (12, -12), (-12, 12), (12, 12))
            for (dx, dy), color in zip(positions, colors):
                self.canvas.create_polygon(cx+dx, cy+dy-7, cx+dx+7, cy+dy,
                                           cx+dx, cy+dy+7, cx+dx-7, cy+dy,
                                           fill="", outline=color, width=2, tags=tags)
            self.canvas.create_line(cx-3, cy, cx+3, cy, fill=white, width=2, tags=tags)

    def draw_card(self, element_id: str, index: int, x: float, y: float,
                  card_w: float, card_h: float) -> None:
        data = ELEMENTS[element_id]
        accent = data["accent"]
        tag = f"card_{element_id}"
        icon_tag = f"icon_{element_id}"
        self.card_positions.append((element_id, x, x + card_w))
        self.current_x[element_id], self.current_y[element_id] = x, y
        self.slot_x[element_id] = x

        cache_key = (int(card_w), int(card_h))
        panel = self.card_images.get(cache_key)
        if panel is None:
            panel = self.make_glass_card(*cache_key)
            if panel is not None:
                self.card_images[cache_key] = panel
        if panel is not None:
            self.canvas.create_image(x, y, image=panel, anchor="nw", tags=(tag,))
        else:
            self.rounded_rect(self.canvas, x, y, x+card_w, y+card_h, 24,
                              fill="#050609", outline="#555D6B", width=1, tags=(tag,))


        self.rounded_rect(self.canvas, x+1, y+76, x+3, y+card_h-26, 1,
                          fill=accent, outline="", tags=(tag,))
        self.canvas.create_line(x+20, y+77, x+card_w-20, y+77,
                                fill="#202530", width=1, tags=(tag,))


        self.draw_text(x+23, y+19, f"{index+1:02d}", size=29,
                       color=WHITE, weight="bold", display=True, tags=(tag,))
        self.draw_text(x+25, y+59, "ПРИОРИТЕТ", size=9,
                       color="#AAB2C1", weight="bold", tags=(tag,))


        gx, gy = x+card_w-29, y+28
        for row in range(3):
            for col in range(2):
                px, py = gx+col*6, gy+row*6
                self.canvas.create_oval(px-1.35, py-1.35, px+1.35, py+1.35,
                                        fill="#E1E5EE", outline="", tags=(tag,))


        cx, cy = x+card_w/2, y+145
        self.rounded_rect(self.canvas, cx-45, cy-43, cx+45, cy+47, 18,
                          fill="#07090D", outline="#3C4350", width=1, tags=(tag,))
        self.canvas.create_line(cx-26, cy-41, cx+15, cy-41,
                                fill="#B8C0CF", width=1, tags=(tag,))
        self.rounded_rect(self.canvas, cx-39, cy-37, cx+39, cy+41, 15,
                          fill="#05070A", outline="#171C25", width=1, tags=(tag,))
        self.draw_icon(element_id, cx, cy+1, tag, icon_tag)

        self.draw_text(cx, y+213, data["name"], size=24,
                       color=WHITE, weight="bold", display=True, anchor="n", tags=(tag,))
        self.draw_text(cx, y+246, data["subtitle"], size=10,
                       color=accent, weight="bold", anchor="n", tags=(tag,))
        self.draw_text(cx, y+272, data["description"], size=11,
                       color="#D8DCE5", anchor="n", tags=(tag,))


        bar_y = y+card_h-22
        left, right = x+22, x+card_w-22
        self.rounded_rect(self.canvas, left, bar_y, right, bar_y+3, 1.5,
                          fill="#252B36", outline="", tags=(tag,))
        ratio = (4-index)/4
        self.rounded_rect(self.canvas, left, bar_y, left+(right-left)*ratio,
                          bar_y+3, 1.5, fill=accent, outline="", tags=(tag,))


        self.glint_items[element_id] = self.canvas.create_line(
            x+18, y+2, x+58, y+2, fill="#7D8798", width=1.2,
            capstyle=tk.ROUND, tags=(tag, "glass_glint"))
        self.hover_lines[element_id] = self.canvas.create_line(
            x+18, y+4, x+18, y+4, fill=accent, width=1.5,
            capstyle=tk.ROUND, state="hidden", tags=(tag, "hover_glint"))


        self.canvas.tag_bind(tag, "<Enter>", lambda _e, key=element_id: self.set_hover(key, True))
        self.canvas.tag_bind(tag, "<Leave>", lambda _e, key=element_id: self.set_hover(key, False))
        self.canvas.tag_bind(tag, "<ButtonPress-1>",
                             lambda event, key=element_id: self.start_drag(event, key))

    def render(self) -> None:
        width = max(1020, self.canvas.winfo_width())
        height = max(700, self.canvas.winfo_height())
        for job in list(self.hover_jobs.values()):
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        self.hover_jobs.clear()
        self.canvas.delete("all")
        self.card_positions = []
        self.current_x, self.current_y, self.slot_x = {}, {}, {}
        self.glint_items = {}
        self.hover_lines = {}
        self.icon_offsets = {key: 0.0 for key in ELEMENTS}
        self.draw_background(width, height)
        self.draw_header(width)

        margin, gap = 50, 16
        card_w = min(252, (width-2*margin-3*gap)/4)
        card_h = 324
        total = card_w*4 + gap*3
        start_x = (width-total)/2
        card_y = 316 + min(12, max(0, (height - 700) * 0.12))
        self.card_w, self.card_h, self.card_y = card_w, card_h, card_y
        self.base_x = start_x
        self.slot_gap = card_w+gap

        for index, element_id in enumerate(self.order):
            self.draw_card(element_id, index, start_x+index*(card_w+gap), card_y,
                           card_w, card_h)
        self.draw_priority_direction(card_y)

        hint_y = card_y+card_h+26
        self.canvas.create_line(55, hint_y+1, 62, hint_y+14, fill=WHITE,
                                width=2, capstyle=tk.ROUND)
        self.canvas.create_line(62, hint_y+14, 67, hint_y+9, fill=WHITE,
                                width=2, capstyle=tk.ROUND)
        self.draw_text(79, hint_y, "ПЕРЕТАЩИ КАРТОЧКУ  ·  ПОРЯДОК СОХРАНИТСЯ АВТОМАТИЧЕСКИ",
                       size=10, color="#D5D9E2", weight="bold")

        panel_y = height-58
        self.canvas.create_line(50, panel_y-17, width-50, panel_y-17,
                                fill="#242A34", width=1)
        self.status_dot = self.canvas.create_oval(52, panel_y+3, 59, panel_y+10,
                                                   fill="#D9FFE9", outline="")
        self.status_text = self.draw_text(72, panel_y, self.status_message,
                                          size=11, color=self.status_color, anchor="w")
        self.timer_text = self.draw_text(width-50, panel_y, "СЛЕДУЮЩАЯ ПРОВЕРКА: —", size=9,
                                         color="#D3D7E0", weight="bold", anchor="e")

        self.hover_progress = {key: 0.0 for key in ELEMENTS}

    def update_status(self) -> None:
        if not hasattr(self, "status_text"):
            return
        try:
            self.canvas.itemconfigure(self.status_text, text=self.status_message,
                                      fill=self.status_color)
            self.canvas.itemconfigure(self.status_dot,
                                      fill="#D9FFE9" if "сохран" in self.status_message.lower()
                                      else "#FFFFFF")
        except tk.TclError:
            pass

    def on_resize(self, _event=None) -> None:
        if self.drag_element or self.motion_job:
            return
        if self.resize_job:
            try:
                self.root.after_cancel(self.resize_job)
            except tk.TclError:
                pass
        self.resize_job = self.root.after(100, self.render)


    def start_shimmer(self) -> None:

        self.shimmer_phase = (self.shimmer_phase + 0.012) % 1.0
        if self.drag_element is None and self.motion_job is None:
            for idx, element_id in enumerate(self.order):
                item = self.glint_items.get(element_id)
                if not item:
                    continue
                left = self.slot_x.get(element_id, self.base_x+idx*self.slot_gap)
                t = (self.shimmer_phase + idx*0.23) % 1.0
                glint_x = left + 18 + t * max(30, self.card_w-74)
                y = self.card_y+2
                self.canvas.coords(item, glint_x, y, glint_x+42, y)
        try:
            self.shimmer_job = self.root.after(48, self.start_shimmer)
        except tk.TclError:
            self.shimmer_job = None

    def set_hover(self, element_id: str, active: bool) -> None:
        if self.drag_element or self.motion_job:
            return
        self.hovered = element_id if active else (None if self.hovered == element_id else self.hovered)
        if element_id in self.hover_jobs:
            try:
                self.root.after_cancel(self.hover_jobs[element_id])
            except tk.TclError:
                pass
        start = self.hover_progress.get(element_id, 0.0)
        target = 1.0 if active else 0.0
        started = time.monotonic()
        duration = 0.16
        tag = f"card_{element_id}"
        icon_tag = f"icon_{element_id}"

        def tick() -> None:
            t = min(1.0, (time.monotonic()-started)/duration)
            eased = 1-(1-t)**3
            value = start+(target-start)*eased
            self.hover_progress[element_id] = value

            try:
                bbox = self.canvas.bbox(tag)
                if bbox:
                    x1, y1, x2, _ = bbox
                    line_id = getattr(self, "hover_lines", {}).get(element_id)
                    end_x = x1+18+(x2-x1-36)*value
                    if line_id:
                        self.canvas.coords(line_id, x1+18, y1+4, end_x, y1+4)
                        self.canvas.itemconfigure(line_id, state="normal" if value > .01 else "hidden")

                    offset = -1.8*value
                    previous = getattr(self, "icon_offsets", {}).get(element_id, 0.0)
                    self.canvas.move(icon_tag, 0, offset-previous)
                    self.icon_offsets[element_id] = offset
            except tk.TclError:
                return
            if t < 1.0:
                self.hover_jobs[element_id] = self.root.after(16, tick)
            else:
                self.hover_jobs.pop(element_id, None)

        tick()

    def start_drag(self, event: tk.Event, element_id: str) -> None:
        if self.motion_job:
            return
        self.drag_element = element_id
        self.drag_last_x = float(event.x)
        self.canvas.configure(cursor="fleur")
        self.canvas.tag_raise(f"card_{element_id}")
        self.canvas.move(f"card_{element_id}", 0, -5)
        self.current_y[element_id] -= 5

        self.status_message = "Перемещение приоритета…"
        self.status_color = "#F4F6FB"
        self.update_status()

    def drag_motion(self, event: tk.Event) -> None:
        if not self.drag_element:
            return
        dx = float(event.x)-self.drag_last_x
        if abs(dx) < 0.1:
            return
        self.canvas.move(f"card_{self.drag_element}", dx, 0)
        self.current_x[self.drag_element] = self.current_x.get(self.drag_element, 0)+dx
        self.drag_last_x = float(event.x)

    def animate_layout(self, targets: dict[str, tuple[float, float]]) -> None:

        self.motion_data = {}
        for element_id, (target_x, target_y) in targets.items():
            self.motion_data[element_id] = (
                self.current_x.get(element_id, target_x),
                self.current_y.get(element_id, target_y), target_x, target_y
            )
        self.motion_started = time.monotonic()
        duration = 0.22

        def tick() -> None:
            t = min(1.0, (time.monotonic()-self.motion_started)/duration)


            c1 = 1.12
            eased = 1+(c1+1)*math.pow(t-1, 3)+c1*math.pow(t-1, 2)
            for element_id, (sx, sy, tx, ty) in self.motion_data.items():
                x = sx+(tx-sx)*eased
                y = sy+(ty-sy)*eased
                prev_x = self.current_x.get(element_id, sx)
                prev_y = self.current_y.get(element_id, sy)
                self.canvas.move(f"card_{element_id}", x-prev_x, y-prev_y)
                self.current_x[element_id], self.current_y[element_id] = x, y
            if t < 1.0:
                self.motion_job = self.root.after(16, tick)
            else:
                self.motion_job = None
                self.render()

        tick()

    def end_drag(self, event: tk.Event) -> None:
        if not self.drag_element:
            return
        dragged = self.drag_element
        self.drag_element = None
        self.canvas.configure(cursor="")
        actual_left = self.current_x.get(dragged, self.slot_x.get(dragged, 0))
        actual_center = actual_left+self.card_w/2
        centers = [self.base_x+i*self.slot_gap+self.card_w/2 for i in range(4)]
        target_index = min(range(4), key=lambda idx: abs(actual_center-centers[idx]))
        old_index = self.order.index(dragged)

        if target_index != old_index:
            self.order.pop(old_index)
            self.order.insert(target_index, dragged)
            self.save_order()
        else:
            self.status_message = "Порядок без изменений"
            self.status_color = "#C9CFDA"
            self.update_status()

        targets: dict[str, tuple[float, float]] = {}
        for index, element_id in enumerate(self.order):
            targets[element_id] = (self.base_x+index*self.slot_gap, self.card_y)
        self.animate_layout(targets)

    def cancel_drag(self) -> None:
        if self.drag_element:
            dragged = self.drag_element
            self.drag_element = None
            self.canvas.configure(cursor="")
            targets = {key: (self.slot_x[key], self.card_y) for key in self.slot_x}
            self.animate_layout(targets)


_LOG_HANDLER = None
_LOG_STREAM = None
_DIAGNOSTIC_PATH: Path | None = None


def setup_diagnostics() -> Path | None:
    global _LOG_HANDLER, _LOG_STREAM, _DIAGNOSTIC_PATH
    path, stream, errors = open_diagnostic_log()
    if stream is None:
        handler = logging.StreamHandler(sys.stderr)
        _DIAGNOSTIC_PATH = None
    else:
        handler = logging.StreamHandler(stream)
        _LOG_STREAM = stream
        _DIAGNOSTIC_PATH = path
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [%(processName)s/%(threadName)s] %(message)s"
    ))
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    _LOG_HANDLER = handler
    try:
        faulthandler.enable(file=stream if stream is not None else sys.stderr, all_threads=True)
    except (RuntimeError, OSError, AttributeError):
        logging.exception("Could not enable faulthandler")
    if errors:
        logging.warning("Some diagnostic log locations were unavailable: %s", " | ".join(errors))
    if path is None:
        logging.warning("File logging is unavailable; diagnostics are written to the launch console")
    else:
        logging.info("Diagnostic log: %s", path)
    logging.info("Chaos Elements started; Python=%s; platform=%s", sys.version, sys.platform)

    def handle_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logging.critical("Uncaught main-thread exception", exc_info=(exc_type, exc_value, exc_tb))

    sys.excepthook = handle_exception

    def handle_thread_exception(args):
        logging.critical(
            "Uncaught thread exception in %s", getattr(args.thread, "name", "thread"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    if hasattr(threading, "excepthook"):
        threading.excepthook = handle_thread_exception
    return path


def configure_error_reporting(root: tk.Tk) -> None:

    log_path = _DIAGNOSTIC_PATH or diagnostic_log_path()

    def report_callback_exception(exc, value, tb) -> None:
        logging.error("Tk callback exception", exc_info=(exc, value, tb))
        try:
            messagebox.showerror(
                "Ошибка приложения",
                "Произошла ошибка, но окно приложения останется открытым.\n\n"
                f"{value}\n\nЖурнал: {log_path}",
                parent=root,
            )
        except tk.TclError:
            pass

    root.report_callback_exception = report_callback_exception


def main() -> None:
    log_path = None
    try:
        log_path = setup_diagnostics()
        logging.info("Creating Tk window")
        root = tk.Tk()
        configure_error_reporting(root)
        ChaosPriorityApp(root)
        logging.info("Tk mainloop started")
        root.mainloop()
        logging.info("Application closed normally")
    except Exception as exc:
        logging.exception("Application startup/runtime failure")
        try:
            messagebox.showerror(
                "Не удалось открыть приложение",
                f"{exc}\n\nПодробности: {log_path or 'смотрите вывод окна запуска'}",
            )
        except Exception:
            print(f"Не удалось открыть приложение: {exc}. Журнал: {log_path or 'вывод консоли'}")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()

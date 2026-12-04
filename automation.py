from __future__ import annotations

import random
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import multiprocessing as mp
import queue as queue_module
import faulthandler
import sys
import os
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from diagnostics import diagnostic_log_path, open_diagnostic_log

ELEMENT_IDS = ("earth", "water", "fire", "any")


@dataclass(frozen=True)
class Match:
    x: int
    y: int
    width: int
    height: int
    score: float

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.width // 2, self.y + self.height // 2


@dataclass(frozen=True)
class ScanResult:
    attack_buttons: tuple[Match, ...]
    element_matches: dict[str, tuple[Match, ...]]
    screenshot_size: tuple[int, int]
    auto_battle_buttons: tuple[Match, ...] = ()
    ok_buttons: tuple[Match, ...] = ()
    activate_buttons: tuple[Match, ...] = ()
    claim_buttons: tuple[Match, ...] = ()
    enter_battle_buttons: tuple[Match, ...] = ()
    ok_anywhere_buttons: tuple[Match, ...] = ()
    green_button_candidates: tuple[Match, ...] = ()
    claim_text_matches: tuple[Match, ...] = ()


@dataclass(frozen=True)
class Decision:
    target: tuple[int, int]
    label: str
    button_count: int


class MacMainDisplayController:


    def __init__(self) -> None:
        try:
            import Quartz
            import AppKit
            import Foundation
        except Exception as exc:
            raise RuntimeError(
                "Для работы с несколькими мониторами macOS нужны PyObjC Frameworks "
                "(Quartz и Cocoa). Переустанови зависимости приложения."
            ) from exc

        self.Quartz = Quartz
        self.AppKit = AppKit
        self.Foundation = Foundation
        self.display_id = int(Quartz.CGMainDisplayID())
        bounds = Quartz.CGDisplayBounds(self.display_id)
        self.origin_x = float(bounds.origin.x)
        self.origin_y = float(bounds.origin.y)
        self.point_width = float(bounds.size.width)
        self.point_height = float(bounds.size.height)
        self.pixel_width = int(Quartz.CGDisplayPixelsWide(self.display_id))
        self.pixel_height = int(Quartz.CGDisplayPixelsHigh(self.display_id))
        self.is_builtin = bool(Quartz.CGDisplayIsBuiltin(self.display_id))

        if min(self.point_width, self.point_height, self.pixel_width, self.pixel_height) <= 0:
            raise RuntimeError("macOS вернула некорректные размеры основного дисплея")

        self.description = (
            f"display_id={self.display_id}, builtin={self.is_builtin}, "
            f"pixels={self.pixel_width}x{self.pixel_height}, "
            f"points={self.point_width:g}x{self.point_height:g}, "
            f"origin=({self.origin_x:g},{self.origin_y:g}), "
            f"scale=({self.point_width/self.pixel_width:.4f},"
            f"{self.point_height/self.pixel_height:.4f})"
        )
        logging.info("macOS target display: %s", self.description)
        logging.info(
            "macOS cursor API: CGDisplayMoveCursorToPoint (display-local upper-left origin) "
            "+ CGEvent mouse events (global coordinates)"
        )
        if self.is_builtin:
            logging.warning(
                "macOS reports the built-in MacBook panel as Main Display. "
                "If the game is on the external monitor, set that monitor to Main Display in System Settings > Displays."
            )

    def capture(self):

        from io import BytesIO
        from PIL import Image

        pool = self.Foundation.NSAutoreleasePool.alloc().init()
        try:
            cg_image = self.Quartz.CGDisplayCreateImage(self.display_id)
            if cg_image is None:
                raise RuntimeError(
                    "CoreGraphics не смог сделать снимок основного монитора. "
                    "Проверь разрешение Screen Recording для Terminal/Python."
                )
            bitmap = self.AppKit.NSBitmapImageRep.alloc().initWithCGImage_(cg_image)
            tiff_data = bitmap.TIFFRepresentation()
            if tiff_data is None:
                raise RuntimeError("macOS не смогла преобразовать снимок монитора в изображение")
            with Image.open(BytesIO(bytes(tiff_data))) as image:
                result = image.convert("RGB")
            if result.size != (self.pixel_width, self.pixel_height):
                logging.warning(
                    "CGImage dimensions differ from display pixel dimensions: image=%s display=%s",
                    result.size, (self.pixel_width, self.pixel_height),
                )
            return result
        finally:
            pool.drain()

    def pixel_to_display_local(self, point: tuple[int, int]) -> tuple[float, float]:


        px, py = point
        x = float(px) * self.point_width / self.pixel_width
        y = float(py) * self.point_height / self.pixel_height
        return x, y

    def pixel_to_global(self, point: tuple[int, int]) -> tuple[int, int]:

        local_x, local_y = self.pixel_to_display_local(point)
        return round(self.origin_x + local_x), round(self.origin_y + local_y)

    def global_to_display_local(self, point: tuple[int, int]) -> tuple[float, float]:

        return float(point[0]) - self.origin_x, float(point[1]) - self.origin_y

    def position(self) -> tuple[int, int]:
        event = self.Quartz.CGEventCreate(None)
        if event is None:
            raise RuntimeError("CoreGraphics не смог прочитать положение курсора")
        point = self.Quartz.CGEventGetLocation(event)
        return round(float(point.x)), round(float(point.y))

    def _post_mouse_event(self, event_type: int, point: tuple[int, int]) -> None:
        q = self.Quartz
        event = q.CGEventCreateMouseEvent(
            None, event_type, (float(point[0]), float(point[1])), q.kCGMouseButtonLeft
        )
        if event is None:
            raise RuntimeError("CoreGraphics не смог создать событие мыши")
        q.CGEventPost(q.kCGHIDEventTap, event)

    def _move_display_local(self, local_point: tuple[float, float]) -> tuple[int, int]:


        q = self.Quartz
        local_x, local_y = local_point
        result = q.CGDisplayMoveCursorToPoint(
            self.display_id, (float(local_x), float(local_y))
        )
        try:
            result_code = int(result)
        except (TypeError, ValueError):
            result_code = 0 if result is None else -1
        success_code = int(getattr(q, "kCGErrorSuccess", 0))
        if result_code != success_code:
            raise RuntimeError(
                "CGDisplayMoveCursorToPoint не смог переместить курсор на выбранном мониторе "
                f"(CGError={result_code}, display_id={self.display_id}, "
                f"local=({local_x:.1f},{local_y:.1f})). Проверь разрешение «Универсальный доступ» "
                "для Terminal/Python."
            )

        global_point = (
            round(self.origin_x + local_x),
            round(self.origin_y + local_y),
        )
        self._post_mouse_event(q.kCGEventMouseMoved, global_point)
        return global_point

    def move_to(self, target: tuple[int, int], duration: float = 0.12,
                should_abort: Callable[[], bool] | None = None) -> None:

        start_global = self.position()
        start_x, start_y = self.global_to_display_local(start_global)
        end_x, end_y = self.global_to_display_local(target)


        max_x = max(0.0, self.point_width - 1.0)
        max_y = max(0.0, self.point_height - 1.0)
        clamped_start = (
            min(max(start_x, 0.0), max_x),
            min(max(start_y, 0.0), max_y),
        )
        if clamped_start != (start_x, start_y):
            logging.info(
                "Pointer starts outside target display; glide begins from nearest edge: "
                "original_local=(%.1f,%.1f), clamped_local=(%.1f,%.1f)",
                start_x, start_y, clamped_start[0], clamped_start[1],
            )
            start_x, start_y = clamped_start
        steps = max(12, int(max(0.1, duration) * 60))
        delay = max(0.001, duration / steps)
        logging.info(
            "Pointer movement: start_global=%s start_local=(%.1f,%.1f) "
            "target_global=%s target_local=(%.1f,%.1f) display_id=%s",
            start_global, start_x, start_y, target, end_x, end_y, self.display_id,
        )
        for step in range(1, steps + 1):
            if should_abort and should_abort():
                return
            t = step / steps
            eased = t * t * (3.0 - 2.0 * t)
            x = start_x + (end_x - start_x) * eased
            y = start_y + (end_y - start_y) * eased
            self._move_display_local((x, y))
            time.sleep(delay)

    def click(self, point: tuple[int, int]) -> None:

        q = self.Quartz
        self._post_mouse_event(q.kCGEventLeftMouseDown, point)
        time.sleep(0.03)
        self._post_mouse_event(q.kCGEventLeftMouseUp, point)


class GameScreenRecognizer:

    def __init__(self) -> None:
        self._pytesseract = None
        self._cv2 = None
        self._np = None
        self._available_languages: set[str] = set()
        self._ready = False
        self._init_error = ""
        self._tessdata_config = ""
        self._tesseract_path = ""
        self.refresh(force=True)

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def missing_files(self) -> list[str]:
        if self._ready:
            return []
        return [self._init_error or "Tesseract OCR с русским языковым пакетом"]

    @staticmethod
    def _find_tesseract() -> Path | None:
        import shutil

        candidates: list[Path] = []
        configured = os.environ.get("TESSERACT_CMD")
        if configured:
            candidates.append(Path(configured).expanduser())
        for command in ("tesseract.exe", "tesseract"):
            located = shutil.which(command)
            if located:
                candidates.append(Path(located))

        if os.name == "nt":
            program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
            program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
            local_app_data = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
            candidates.extend([
                Path(program_files) / "Tesseract-OCR" / "tesseract.exe",
                Path(program_files_x86) / "Tesseract-OCR" / "tesseract.exe",
                Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
                Path(local_app_data) / "Tesseract-OCR" / "tesseract.exe",
                Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "tesseract.exe",
                Path(r"C:\tools\tesseract\tesseract.exe"),
            ])
            try:
                import winreg
                registry_paths = [
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\tesseract.exe",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\tesseract.exe",
                ]
                for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                    for registry_path in registry_paths:
                        try:
                            with winreg.OpenKey(hive, registry_path) as key:
                                value, _ = winreg.QueryValueEx(key, "")
                                if value:
                                    candidates.append(Path(value))
                        except OSError:
                            pass
                for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                    for base in (
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
                    ):
                        try:
                            with winreg.OpenKey(root, base) as parent:
                                for index in range(winreg.QueryInfoKey(parent)[0]):
                                    try:
                                        sub_name = winreg.EnumKey(parent, index)
                                        with winreg.OpenKey(parent, sub_name) as item:
                                            display_name = str(winreg.QueryValueEx(item, "DisplayName")[0])
                                            if "tesseract" not in display_name.casefold():
                                                continue
                                            install_location = winreg.QueryValueEx(item, "InstallLocation")[0]
                                            if install_location:
                                                candidates.append(Path(install_location) / "tesseract.exe")
                                    except OSError:
                                        pass
                        except OSError:
                            pass
            except ImportError:
                pass

        seen: set[str] = set()
        for candidate in candidates:
            try:
                candidate = candidate.resolve()
                key = os.path.normcase(str(candidate))
                if key not in seen and candidate.is_file():
                    return candidate
                seen.add(key)
            except OSError:
                continue
        return None

    @staticmethod
    def _find_tessdata(executable: Path) -> Path | None:
        candidates: list[Path] = []
        configured = os.environ.get("CHAOS_ELEMENTS_TESSDATA", "")
        if configured:
            configured = configured.strip().strip('"').strip("'")
            if configured and '"' not in configured:
                candidates.append(Path(configured).expanduser())
        if os.name == "nt":
            local_app_data = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
            candidates.append(Path(local_app_data) / "ChaosElements" / "tessdata")
        candidates.append(executable.parent / "tessdata")
        prefix = os.environ.get("TESSDATA_PREFIX", "")
        if prefix:
            prefix = prefix.strip().strip('"').strip("'")
            if prefix and '"' not in prefix:
                prefix_path = Path(prefix).expanduser()
                candidates.extend([prefix_path, prefix_path / "tessdata"])

        for candidate in candidates:
            try:
                if (candidate / "rus.traineddata").is_file():
                    return candidate.resolve()
            except OSError:
                continue
        return None

    def refresh(self, force: bool = False) -> bool:
        if self._ready and not force:
            return True
        try:
            import pytesseract
            import cv2
            import numpy as np

            executable = self._find_tesseract()
            if executable is None:
                if os.name == "nt":
                    self._init_error = (
                        "Tesseract OCR не установлен. Запусти файл «install_ocr_windows.bat» "
                        "в папке приложения, дождись завершения и перезапусти Chaos Elements."
                    )
                else:
                    self._init_error = "Tesseract OCR не найден. Установи Tesseract и русский языковой пакет rus."
                self._ready = False
                return False

            pytesseract.pytesseract.tesseract_cmd = str(executable)
            tessdata_dir = self._find_tessdata(executable)
            tessdata_config = ""
            if os.name == "nt":
                if tessdata_dir:
                    clean_tessdata = os.path.normpath(str(tessdata_dir.resolve()))
                    clean_tessdata = clean_tessdata.strip().strip('"').strip("'")
                    if '"' in clean_tessdata:
                        raise RuntimeError("The OCR data folder path contains an invalid quote character")
                    os.environ["TESSDATA_PREFIX"] = clean_tessdata
                    logging.info(
                    "Tesseract language data directory: %s; TESSDATA_PREFIX=%r; rus.traineddata bytes=%s",
                    clean_tessdata,
                    os.environ["TESSDATA_PREFIX"],
                    (tessdata_dir / "rus.traineddata").stat().st_size,
                )
                else:
                    os.environ.pop("TESSDATA_PREFIX", None)
                    logging.warning("No local rus.traineddata was found; cleared inherited TESSDATA_PREFIX")
            elif tessdata_dir:
                tessdata_config = f'--tessdata-dir "{tessdata_dir.as_posix()}"'
            languages = set(pytesseract.get_languages(config=tessdata_config))
            if "rus" not in languages:
                self._pytesseract = pytesseract
                self._available_languages = languages
                self._tesseract_path = str(executable)
                self._ready = False
                if os.name == "nt":
                    self._init_error = (
                        f"Tesseract найден ({executable}), но русский языковой файл rus.traineddata отсутствует. "
                        "Запусти «install_ocr_windows.bat» для установки русского языка."
                    )
                else:
                    self._init_error = "Установи русский языковой пакет Tesseract (rus.traineddata)"
                return False

            self._pytesseract = pytesseract
            self._cv2 = cv2
            self._np = np
            self._available_languages = languages
            self._tessdata_config = tessdata_config
            self._tesseract_path = str(executable)
            self._ready = True
            self._init_error = ""
            logging.info(
                "Tesseract ready: executable=%s languages=%s tessdata=%s",
                executable, sorted(languages), tessdata_dir or "system default",
            )
            return True
        except ImportError:
            self._ready = False
            self._init_error = "Не установлены Python-зависимости OCR. Перезапусти run_windows.bat."
            return False
        except Exception as exc:
            self._ready = False
            self._init_error = f"Tesseract OCR найден, но не запускается: {type(exc).__name__}: {exc}"
            logging.exception("Tesseract initialization failed")
            return False

    @staticmethod
    def _normalize(value: str) -> str:
        import re
        value = value.lower().replace("ё", "е")
        return " ".join(re.findall(r"[а-яa-z0-9]+", value))

    @classmethod
    def _element_from_allowed_line(cls, value: str) -> str | None:

        from difflib import SequenceMatcher

        normalized = cls._normalize(value)
        tokens = normalized.split()
        if not tokens:
            return None


        has_participate = any(
            token.startswith("участв")
            or SequenceMatcher(None, token, "участвовать").ratio() >= 0.72
            for token in tokens
        )
        has_titan = any(token.startswith("титан") for token in tokens)
        if not (has_participate and has_titan):
            return None

        if any(token.startswith("земл") for token in tokens):
            return "earth"
        if any(token.startswith("вод") for token in tokens):
            return "water"
        if any(token.startswith("огн") for token in tokens):
            return "fire"
        if any(token.startswith("люб") for token in tokens) and any(
            token.startswith("стих") for token in tokens
        ):
            return "any"
        return None

    @classmethod
    def _is_auto_battle_line(cls, value: str) -> bool:
        from difflib import SequenceMatcher

        normalized = cls._normalize(value)
        tokens = normalized.split()
        compact = "".join(tokens)
        confusable = compact.translate(str.maketrans({
            "a": "а", "b": "б", "t": "т", "o": "о",
            "i": "и", "y": "й", "e": "е",
        }))
        if "автобой" in compact or "автобой" in confusable:
            return True
        if "авто" in tokens and any(token.startswith("бой") for token in tokens):
            return True
        return any(
            SequenceMatcher(None, token, "автобой").ratio() >= 0.76
            or SequenceMatcher(None, token, "автобои").ratio() >= 0.78
            for token in tokens
        )

    @classmethod
    def _is_ok_line(cls, value: str) -> bool:
        tokens = cls._normalize(value).split()
        compact = "".join(tokens)
        if compact in {"ок", "ok", "oк", "оk", "0к", "0k"}:
            return True
        return (
            len(tokens) == 2
            and tokens[0] in {"о", "o", "0"}
            and tokens[1] in {"к", "k"}
        )

    @classmethod
    def _ok_matches_from_ocr_data(cls, data, scale: float) -> list[Match]:
        groups: dict[tuple[int, int, int], list[int]] = {}
        count = len(data.get("text", []))
        glyphs: list[tuple[str, int, int, int, int, float]] = []

        for i in range(count):
            raw = (data["text"][i] or "").strip()
            normalized = cls._normalize(raw).replace(" ", "")
            if not normalized:
                continue
            try:
                confidence = float(data["conf"][i])
            except (TypeError, ValueError, KeyError):
                confidence = -1.0

            x = int(data["left"][i])
            y = int(data["top"][i])
            w = max(1, int(data["width"][i]))
            h = max(1, int(data["height"][i]))

            if normalized in {"о", "o", "0", "к", "k"}:
                glyphs.append((normalized, x, y, w, h, confidence))

            key = (
                int(data["block_num"][i]),
                int(data["par_num"][i]),
                int(data["line_num"][i]),
            )
            groups.setdefault(key, []).append(i)

        matches: list[Match] = []
        for indices in groups.values():
            line = " ".join((data["text"][i] or "").strip() for i in indices)
            if not cls._is_ok_line(line):
                continue

            left = min(int(data["left"][i]) for i in indices)
            top = min(int(data["top"][i]) for i in indices)
            right = max(int(data["left"][i]) + int(data["width"][i]) for i in indices)
            bottom = max(int(data["top"][i]) + int(data["height"][i]) for i in indices)
            confidence_values = []
            for i in indices:
                try:
                    value = float(data["conf"][i])
                    if value >= 0:
                        confidence_values.append(value)
                except (TypeError, ValueError):
                    pass
            score = sum(confidence_values) / max(1, len(confidence_values)) / 100.0
            matches.append(Match(
                round(left / scale),
                round(top / scale),
                max(1, round((right - left) / scale)),
                max(1, round((bottom - top) / scale)),
                max(0.0, min(1.0, score)),
            ))

        o_glyphs = [g for g in glyphs if g[0] in {"о", "o", "0"}]
        k_glyphs = [g for g in glyphs if g[0] in {"к", "k"}]
        for first in o_glyphs:
            _, x1, y1, w1, h1, c1 = first
            for second in k_glyphs:
                _, x2, y2, w2, h2, c2 = second
                center_y1 = y1 + h1 / 2
                center_y2 = y2 + h2 / 2
                gap = x2 - (x1 + w1)
                max_height = max(h1, h2)
                if (
                    -2 <= gap <= max(28, max_height * 1.6)
                    and abs(center_y1 - center_y2) <= max(10, max_height * 0.55)
                ):
                    left = min(x1, x2)
                    top = min(y1, y2)
                    right = max(x1 + w1, x2 + w2)
                    bottom = max(y1 + h1, y2 + h2)
                    matches.append(Match(
                        round(left / scale),
                        round(top / scale),
                        max(1, round((right - left) / scale)),
                        max(1, round((bottom - top) / scale)),
                        max(0.0, min(1.0, (max(0.0, c1) + max(0.0, c2)) / 200.0)),
                    ))

        unique: list[Match] = []
        for match in sorted(
            matches, key=lambda item: (item.score, item.center[1], item.center[0]), reverse=True
        ):
            if any(
                abs(match.center[0] - previous.center[0]) <= max(12, match.width * 0.55)
                and abs(match.center[1] - previous.center[1]) <= max(10, match.height)
                for previous in unique
            ):
                continue
            unique.append(match)
        return unique

    @classmethod
    def _is_activate_line(cls, value: str) -> bool:
        from difflib import SequenceMatcher

        compact = "".join(cls._normalize(value).split())
        if compact.startswith("активир") or compact.startswith("activate"):
            return True
        return (
            SequenceMatcher(None, compact, "активировать").ratio() >= 0.72
            or SequenceMatcher(None, compact, "активируй").ratio() >= 0.76
        )

    @classmethod
    def _is_claim_line(cls, value: str) -> bool:
        from difflib import SequenceMatcher

        tokens = cls._normalize(value).split()
        if any(token.startswith(("забрат", "забер")) for token in tokens):
            return True
        compact = "".join(tokens)
        return (
            SequenceMatcher(None, compact, "забрать").ratio() >= 0.62
            or any(
                SequenceMatcher(None, token, "забрать").ratio() >= 0.62
                for token in tokens
            )
        )

    @classmethod
    def _is_enter_battle_line(cls, value: str) -> bool:
        from difflib import SequenceMatcher

        tokens = cls._normalize(value).split()
        compact = "".join(tokens)
        if compact.startswith(("вбой", "вбои", "в6ой", "в6ои")):
            return True

        # Tesseract often drops the tiny first "В" and leaves only "БОЙ".
        # This recognizer is only used during the dedicated Enter Battle stage.
        has_battle = any(
            token.startswith(("бой", "бои", "boi", "boy"))
            or (
                len(token) <= 4
                and SequenceMatcher(None, token, "бой").ratio() >= 0.66
            )
            for token in tokens
        )
        has_in = any(token in {"в", "b", "v", "6"} for token in tokens)
        return has_battle and (has_in or len(compact) <= 5)

    @staticmethod
    def _find_enter_battle_buttons(
        screenshot,
        green_buttons: tuple[Match, ...],
        text_matches: tuple[Match, ...],
    ) -> tuple[Match, ...]:
        width, height = screenshot.size
        candidates = [
            button for button in green_buttons
            if button.width >= width * 0.055
            and button.height >= height * 0.025
            and 2.2 <= button.width / max(1, button.height) <= 6.2
        ]

        matched = []
        for button in candidates:
            margin_x = max(10, int(button.width * 0.15))
            margin_y = max(8, int(button.height * 0.25))
            for text_match in text_matches:
                tx, ty = text_match.center
                if (
                    button.x - margin_x <= tx <= button.x + button.width + margin_x
                    and button.y - margin_y <= ty <= button.y + button.height + margin_y
                ):
                    matched.append(button)
                    break

        if len(matched) == 1:
            selected = matched[0]
            logging.info(
                "Enter battle text matched a green button anywhere on screen: "
                "bounds=(%s,%s,%s,%s)",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        if len(matched) > 1:
            logging.warning(
                "Several green buttons match the Enter battle text; refusing ambiguous click: %s",
                [(m.x, m.y, m.width, m.height) for m in matched],
            )
            return ()

        if len(text_matches) == 1:
            selected = text_matches[0]
            logging.info(
                "Using unique Enter battle OCR target because no green contour matched: "
                "bounds=(%s,%s,%s,%s)",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        logging.warning(
            "No unique Enter battle target; OCR=%s green_buttons=%s",
            [(m.x, m.y, m.width, m.height) for m in text_matches],
            [(m.x, m.y, m.width, m.height) for m in candidates],
        )
        return ()

    @staticmethod
    def _claim_matches_from_ocr_data(data, scale: float) -> list[Match]:
        from difflib import SequenceMatcher

        groups: dict[tuple[int, int, int], list[int]] = {}
        for i, raw in enumerate(data.get("text", [])):
            token = (raw or "").strip()
            if not token:
                continue
            key = (
                int(data["block_num"][i]),
                int(data["par_num"][i]),
                int(data["line_num"][i]),
            )
            groups.setdefault(key, []).append(i)

        matches: list[Match] = []
        for indices in groups.values():
            line = " ".join((data["text"][i] or "").strip() for i in indices)
            normalized = GameScreenRecognizer._normalize(line)
            compact = "".join(normalized.split())
            close_match = (
                compact.startswith("забрат")
                or compact.startswith("забер")
                or SequenceMatcher(None, compact, "забрать").ratio() >= 0.62
            )
            if not close_match:
                continue

            left = min(int(data["left"][i]) for i in indices)
            top = min(int(data["top"][i]) for i in indices)
            right = max(int(data["left"][i]) + int(data["width"][i]) for i in indices)
            bottom = max(int(data["top"][i]) + int(data["height"][i]) for i in indices)
            confidences = []
            for i in indices:
                try:
                    value = float(data["conf"][i])
                    if value >= 0:
                        confidences.append(value)
                except (TypeError, ValueError):
                    pass
            score = sum(confidences) / max(1, len(confidences)) / 100.0
            matches.append(Match(
                round(left / scale),
                round(top / scale),
                max(1, round((right - left) / scale)),
                max(1, round((bottom - top) / scale)),
                max(0.0, min(1.0, score)),
            ))
        return matches

    @staticmethod
    def _find_claim_button(
        screenshot,
        green_buttons: tuple[Match, ...],
        text_matches: tuple[Match, ...],
    ) -> tuple[Match, ...]:
        width, height = screenshot.size

        # The reward dialog is centered. Only consider large, horizontal green
        # controls in its central/right area; this excludes the Discord toast
        # and unrelated green details elsewhere on the desktop.
        candidates = [
            button for button in green_buttons
            if button.width >= max(70, width * 0.065)
            and button.height >= max(20, height * 0.025)
            and 1.8 <= button.width / max(1, button.height) <= 5.2
            and width * 0.38 <= button.center[0] <= width * 0.88
            and height * 0.35 <= button.center[1] <= height * 0.93
        ]

        # OCR is useful to disambiguate multiple buttons, but must not be a
        # prerequisite when the reward dialog contains exactly one plausible
        # green CTA. Tesseract can miss the stylized text or see the same word
        # in an unrelated desktop notification.
        if len(candidates) == 1:
            selected = candidates[0]
            logging.info(
                "Claim selected by unique green reward button; OCR labels=%s "
                "button=(%s,%s,%s,%s) frame=%sx%s",
                [(m.x, m.y, m.width, m.height) for m in text_matches],
                selected.x, selected.y, selected.width, selected.height,
                width, height,
            )
            return (selected,)

        matched: list[tuple[float, Match, Match]] = []
        for text_match in text_matches:
            tx, ty = text_match.center
            for button in candidates:
                margin_x = max(4, int(button.width * 0.06))
                margin_y = max(3, int(button.height * 0.08))
                if not (
                    button.x - margin_x <= tx <= button.x + button.width + margin_x
                    and button.y - margin_y <= ty <= button.y + button.height + margin_y
                ):
                    continue
                distance = (
                    abs(button.center[0] - tx) / max(1, button.width)
                    + abs(button.center[1] - ty) / max(1, button.height)
                )
                matched.append((distance, button, text_match))

        matched.sort(key=lambda item: item[0])
        if matched:
            best_distance, selected, selected_text = matched[0]
            if len(matched) == 1 or matched[1][0] - best_distance >= 0.12:
                logging.info(
                    "Claim selected by OCR inside green button: label=%s "
                    "button=(%s,%s,%s,%s) distance=%.3f",
                    selected_text.center, selected.x, selected.y,
                    selected.width, selected.height, best_distance,
                )
                return (selected,)

        logging.warning(
            "Claim target not safely identified; no click. "
            "OCR=%s green_candidates=%s",
            [(m.x, m.y, m.width, m.height) for m in text_matches],
            [(m.x, m.y, m.width, m.height) for m in candidates],
        )
        return ()

    
    def _find_activate_button(
        self, screenshot, text_label: Match,
    ) -> Match | None:
        """
        Find the round gold/orange activation control positioned next to the
        OCR-recognized Activate label. The search follows the label, so the
        control may appear anywhere on the screen.
        """
        if self._cv2 is None or self._np is None:
            logging.warning("OpenCV is unavailable; cannot safely locate Activate control")
            return None

        cv2, np = self._cv2, self._np
        width, height = screenshot.size
        label_center_x = text_label.center[0]
        label_bottom = text_label.y + text_label.height

        # Inspect a compact area immediately below the label. This area moves
        # with the label instead of assuming a fixed position on the display.
        half_width = max(48, int(text_label.width * 1.15), int(width * 0.075))
        search_left = max(0, label_center_x - half_width)
        search_right = min(width, label_center_x + half_width)
        search_top = max(0, label_bottom - max(3, int(height * 0.01)))
        search_bottom = min(height, label_bottom + max(80, int(height * 0.22)))
        if search_right - search_left < 12 or search_bottom - search_top < 12:
            return None

        rgb = np.asarray(screenshot.convert("RGB"))
        roi_rgb = rgb[search_top:search_bottom, search_left:search_right]
        hsv = cv2.cvtColor(roi_rgb, cv2.COLOR_RGB2HSV)

        # The control in the supplied game screen is a glowing gold/orange
        # circular disc, not a green rectangular CTA.
        gold_mask = cv2.inRange(
            hsv,
            np.array([0, 65, 65], dtype=np.uint8),
            np.array([40, 255, 255], dtype=np.uint8),
        )
        red_mask = cv2.inRange(
            hsv,
            np.array([170, 65, 65], dtype=np.uint8),
            np.array([179, 255, 255], dtype=np.uint8),
        )
        mask = cv2.bitwise_or(gold_mask, red_mask)
        close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, close_kernel, iterations=1)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, open_kernel, iterations=1)

        min_diameter = max(14, int(height * 0.025))
        max_diameter = max(min_diameter + 1, int(height * 0.18))
        max_dx = max(42, int(text_label.width * 0.65), int(width * 0.055))
        min_dy = -max(5, int(text_label.height * 0.25))
        max_dy = int(height * 0.20)
        candidates: list[tuple[float, Match]] = []

        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if min(w, h) < min_diameter or max(w, h) > max_diameter:
                continue
            aspect = w / max(1.0, float(h))
            if not 0.62 <= aspect <= 1.48:
                continue

            area = float(cv2.contourArea(contour))
            perimeter = float(cv2.arcLength(contour, True))
            if area < 45 or perimeter <= 0:
                continue
            circularity = (4.0 * np.pi * area) / (perimeter * perimeter)
            if circularity < 0.28:
                continue

            center_x = search_left + x + w // 2
            center_y = search_top + y + h // 2
            dx = abs(center_x - label_center_x)
            dy = center_y - label_bottom
            if dx > max_dx or not min_dy <= dy <= max_dy:
                continue

            # Prefer a nearly round, centered disc just beneath the label.
            score = (
                dx / max(1.0, max_dx)
                + abs(dy - height * 0.07) / max(1.0, height * 0.12)
                + (1.0 - min(1.0, circularity)) * 0.65
            )
            candidates.append((
                score,
                Match(
                    search_left + x, search_top + y, w, h,
                    max(0.0, min(1.0, circularity)),
                ),
            ))

        # If the glow's color is washed out by animation, try its circular rim
        # in grayscale, but only in the same small area adjacent to the label.
        if not candidates:
            gray = cv2.cvtColor(roi_rgb, cv2.COLOR_RGB2GRAY)
            gray = cv2.GaussianBlur(gray, (9, 9), 2)
            circles = cv2.HoughCircles(
                gray, cv2.HOUGH_GRADIENT, dp=1.2,
                minDist=max(16, min_diameter),
                param1=90, param2=22,
                minRadius=max(8, min_diameter // 2),
                maxRadius=max(10, max_diameter // 2),
            )
            if circles is not None:
                for circle_x, circle_y, radius in np.round(circles[0]).astype(int):
                    center_x = search_left + int(circle_x)
                    center_y = search_top + int(circle_y)
                    dx = abs(center_x - label_center_x)
                    dy = center_y - label_bottom
                    diameter = int(radius * 2)
                    if (
                        dx > max_dx
                        or not min_dy <= dy <= max_dy
                        or not min_diameter <= diameter <= max_diameter
                    ):
                        continue
                    score = (
                        dx / max(1.0, max_dx)
                        + abs(dy - height * 0.07) / max(1.0, height * 0.12)
                    )
                    candidates.append((
                        score,
                        Match(
                            center_x - int(radius), center_y - int(radius),
                            diameter, diameter, 0.5,
                        ),
                    ))

        if not candidates:
            logging.warning(
                "Activate label found, but no round gold/orange control was detected: "
                "label=%s search_region=(%s,%s,%s,%s)",
                (text_label.x, text_label.y, text_label.width, text_label.height),
                search_left, search_top, search_right, search_bottom,
            )
            return None

        candidates.sort(key=lambda item: item[0])
        if len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 0.16:
            logging.warning(
                "Several similar round controls near Activate; refusing ambiguous click: %s",
                [(round(score, 3), (m.x, m.y, m.width, m.height))
                 for score, m in candidates[:4]],
            )
            return None

        selected_score, selected = candidates[0]
        logging.info(
            "Activate OCR label matched round gold/orange control: "
            "label=%s button=(%s,%s,%s,%s) confidence=%.3f rank=%.3f",
            (text_label.x, text_label.y, text_label.width, text_label.height),
            selected.x, selected.y, selected.width, selected.height,
            selected.score, selected_score,
        )
        return selected

    def detect_terminal_state(
        self, screenshot, *, strict: bool = False,
    ) -> tuple[str, str, tuple[int, int, int, int]] | None:
        """
        Detect a lost battle independently of the active OCR region.
        Returns ("defeat"|"dead", recognized_text, bounds) when a terminal
        state is visible. Red text is OCR-checked so unrelated red artwork
        cannot stop the automation.
        """
        if (
            not self.ready or self._pytesseract is None
            or self._cv2 is None or self._np is None
        ):
            if strict:
                raise RuntimeError(
                    self._init_error or "OCR недоступен для проверки экрана перед нажатием «ОК»"
                )
            return None

        from difflib import SequenceMatcher
        from PIL import Image, ImageOps

        cv2, np = self._cv2, self._np
        width, height = screenshot.size
        try:
            rgb = np.asarray(screenshot.convert("RGB"))
            hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)

            red_low = cv2.bitwise_or(
                cv2.inRange(
                    hsv, np.array([0, 85, 55], dtype=np.uint8),
                    np.array([13, 255, 255], dtype=np.uint8),
                ),
                cv2.inRange(
                    hsv, np.array([167, 85, 55], dtype=np.uint8),
                    np.array([179, 255, 255], dtype=np.uint8),
                ),
            )

            def ocr_region(bounds, psm: int, scale: int) -> str:
                left, top, right, bottom = bounds
                left = max(0, min(width - 1, int(left)))
                top = max(0, min(height - 1, int(top)))
                right = max(left + 1, min(width, int(right)))
                bottom = max(top + 1, min(height, int(bottom)))
                crop = screenshot.crop((left, top, right, bottom))
                crop = ImageOps.autocontrast(crop.convert("L"))
                crop = crop.resize(
                    (max(1, crop.width * scale), max(1, crop.height * scale)),
                    Image.Resampling.LANCZOS,
                )
                config = (
                    f"{self._tessdata_config} --oem 1 --psm {psm}"
                ).strip()
                return self._pytesseract.image_to_string(
                    crop,
                    lang="rus",
                    config=config,
                )

            def is_defeat_text(value: str) -> bool:
                normalized = self._normalize(value)
                compact = normalized.replace(" ", "")
                if "поражен" in compact:
                    return True
                return any(
                    SequenceMatcher(None, token, "поражение").ratio() >= 0.74
                    for token in normalized.split()
                )

            # "ПОРАЖЕНИЕ" is white text on a wide red banner. Find broad red
            # regions first, then OCR only bright text rows contained in them.
            _, _, red_stats, _ = cv2.connectedComponentsWithStats(red_low, 8)
            banner_regions = []
            for x, y, w, h, area in red_stats[1:]:
                x, y, w, h, area = map(int, (x, y, w, h, area))
                if (
                    w >= width * 0.20
                    and h >= height * 0.08
                    and w / max(1, h) >= 2.0
                    and area >= width * height * 0.005
                    and width * 0.20 <= x + w / 2 <= width * 0.80
                ):
                    banner_regions.append((x, y, w, h, area))

            if banner_regions:
                white_mask = cv2.inRange(
                    hsv,
                    np.array([0, 0, 150], dtype=np.uint8),
                    np.array([179, 105, 255], dtype=np.uint8),
                )
                for bx, by, bw, bh, _ in sorted(
                    banner_regions, key=lambda item: item[4], reverse=True
                ):
                    white_roi = white_mask[by:by + bh, bx:bx + bw]
                    _, _, white_stats, _ = cv2.connectedComponentsWithStats(
                        white_roi, 8
                    )
                    text_components = []
                    for x, y, w, h, area in white_stats[1:]:
                        x, y, w, h, area = map(int, (x, y, w, h, area))
                        if (
                            h >= max(6, int(height * 0.012))
                            and h <= height * 0.10
                            and w >= 2
                            and area >= 8
                        ):
                            text_components.append((bx + x, by + y, w, h))

                    rows: list[list[tuple[int, int, int, int]]] = []
                    for component in sorted(
                        text_components, key=lambda item: item[1] + item[3] / 2
                    ):
                        _, y, _, h = component
                        center_y = y + h / 2
                        row_index = None
                        for index, row in enumerate(rows):
                            row_center = sum(
                                item[1] + item[3] / 2 for item in row
                            ) / len(row)
                            if abs(center_y - row_center) <= max(
                                7, int(height * 0.02)
                            ):
                                row_index = index
                                break
                        if row_index is None:
                            rows.append([component])
                        else:
                            rows[row_index].append(component)

                    for row in rows:
                        left = min(item[0] for item in row)
                        top = min(item[1] for item in row)
                        right = max(item[0] + item[2] for item in row)
                        bottom = max(item[1] + item[3] for item in row)
                        if (
                            right - left < width * 0.10
                            or bottom - top < height * 0.012
                        ):
                            continue
                        pad_x = max(8, int((right - left) * 0.03))
                        pad_y = max(7, int((bottom - top) * 0.22))
                        bounds = (
                            left - pad_x, top - pad_y,
                            right + pad_x, bottom + pad_y,
                        )
                        recognized = ocr_region(bounds, psm=7, scale=2)
                        if is_defeat_text(recognized):
                            match_bounds = (left, top, right - left, bottom - top)
                            logging.warning(
                                "Defeat screen detected: OCR=%r bounds=%s",
                                recognized.strip(), match_bounds,
                            )
                            return ("defeat", recognized.strip(), match_bounds)

            # Dead status labels appear in red below the hero portraits.
            # OCR the isolated red layer for this whole band in one Tesseract
            # pass instead of launching a process for each red component.
            red_bright = cv2.bitwise_or(
                cv2.inRange(
                    hsv, np.array([0, 95, 90], dtype=np.uint8),
                    np.array([13, 255, 255], dtype=np.uint8),
                ),
                cv2.inRange(
                    hsv, np.array([167, 95, 90], dtype=np.uint8),
                    np.array([179, 255, 255], dtype=np.uint8),
                ),
            )

            # The status may be shown in any part of the game window, not
            # only below the hero portraits. Scan the full frame.
            search_left = 0
            search_right = width
            search_top = 0
            search_bottom = height
            red_roi = red_bright
            red_pixel_count = int(np.count_nonzero(red_roi))

            # Skip OCR entirely when the portrait/status area contains almost
            # no red pixels. This check is cheap and runs on a small ROI.
            min_red_pixels = max(80, int(red_roi.size * 0.00012))
            if red_pixel_count >= min_red_pixels:
                isolated_red = cv2.bitwise_not(red_roi)
                isolated_red = cv2.resize(
                    isolated_red,
                    (max(1, int(isolated_red.shape[1] * 1.3)),
                     max(1, int(isolated_red.shape[0] * 1.3))),
                    interpolation=cv2.INTER_CUBIC,
                )
                config = (
                    f"{self._tessdata_config} --oem 1 --psm 6"
                ).strip()
                recognized = self._pytesseract.image_to_string(
                    Image.fromarray(isolated_red),
                    lang="rus",
                    config=config,
                )
                normalized = self._normalize(recognized)
                # Tesseract can return visually similar Latin glyphs
                # (MEPTB) instead of Cyrillic characters. Convert them and
                # also check joined fragments such as "МЕ РТВ".
                visual_normalized = normalized.translate(str.maketrans({
                    "m": "м", "e": "е", "p": "р", "t": "т", "b": "в",
                    "o": "о", "c": "с", "x": "х", "a": "а", "y": "у",
                    "k": "к", "h": "н",
                }))
                normalized_tokens = visual_normalized.split()
                dead_tokens = [
                    token for token in normalized_tokens
                    if len(token) >= 3 and (
                        "мертв" in token
                        or SequenceMatcher(None, token, "мертв").ratio() >= 0.62
                    )
                ]
                if not dead_tokens and "мертв" in "".join(normalized_tokens):
                    dead_tokens = ["мертв (склеено из фрагментов)"]
                if dead_tokens:
                    match_bounds = (
                        search_left, search_top,
                        search_right - search_left,
                        search_bottom - search_top,
                    )
                    logging.warning(
                        "Dead hero label detected anywhere on screen: OCR=%r "
                        "matched=%s red_pixels=%s frame_bounds=%s",
                        recognized.strip(), dead_tokens, red_pixel_count,
                        match_bounds,
                    )
                    return ("dead", recognized.strip(), match_bounds)

        except Exception:
            logging.exception("Could not check the screen for defeat/dead labels")
            if strict:
                raise
        return None

    def _ocr(
        self, screenshot, detect_claim: bool = False,
        region: tuple[int, int, int, int] | None = None,
        mode: str = "full", psm: int = 11,
    ) -> tuple[
        dict[str, tuple[Match, ...]],
        tuple[Match, ...],
        tuple[Match, ...],
        tuple[Match, ...],
        tuple[Match, ...],
        tuple[Match, ...],
    ]:
        if not self.ready or self._pytesseract is None:
            raise RuntimeError(self._init_error or "Tesseract OCR недоступен")

        from PIL import Image, ImageOps
        import pytesseract


        screen_width, screen_height = screenshot.size
        image = screenshot
        origin_x = origin_y = 0
        if region is not None:
            left, top, right, bottom = (int(value) for value in region)
            left = max(0, min(screen_width - 1, left))
            top = max(0, min(screen_height - 1, top))
            right = max(left + 1, min(screen_width, right))
            bottom = max(top + 1, min(screen_height, bottom))
            origin_x, origin_y = left, top
            image = image.crop((left, top, right, bottom))

        # Convert to one channel before resizing; most buttons have large text,
        # so the dedicated stages do not need the old 1.15x enlargement.
        scales = {
            "choices": 1.10,
            "auto": 1.00,
            "ok": 1.00,
            "activate": 1.05,
            "claim": 1.05,
            "enter_battle": 1.00,
        }
        scale = scales.get(mode, 1.05)
        working = image.convert("L")
        if scale != 1.0:
            working = working.resize(
                (max(1, int(working.width * scale)),
                 max(1, int(working.height * scale))),
                Image.Resampling.BILINEAR,
            )

        # The game is normally played in Russian; only the OK stage also
        # keeps English recognition because that button may be Latin "OK".
        ocr_language = (
            "rus+eng"
            if mode == "ok" and "eng" in self._available_languages
            else "rus"
        )
        ocr_started = time.perf_counter()
        data = self._pytesseract.image_to_data(
            working,
            lang=ocr_language,
            config=(f"{self._tessdata_config} --oem 1 --psm {psm} -c preserve_interword_spaces=1").strip(),
            output_type=pytesseract.Output.DICT,
        )
        logging.debug(
            "OCR mode=%s region=%s image=%sx%s scale=%.2f lang=%s elapsed_ms=%.1f",
            mode, region, image.width, image.height, scale, ocr_language,
            (time.perf_counter() - ocr_started) * 1000.0,
        )


        groups: dict[tuple[int, int, int], list[int]] = {}
        count = len(data.get("text", []))
        for i in range(count):
            token = (data["text"][i] or "").strip()
            try:
                confidence = float(data["conf"][i])
            except (TypeError, ValueError, KeyError):
                confidence = -1
            normalized_token = self._normalize(token).replace(" ", "")
            short_ok_token = normalized_token in {
                "ок", "ok", "oк", "оk", "0к", "0k", "о", "o", "0", "к", "k"
            }
            activate_token = (
                normalized_token.startswith("активир")
                or normalized_token.startswith("activate")
            )
            claim_token = (
                normalized_token.startswith("забрат")
                or normalized_token.startswith("забер")
            )
            enter_battle_token = (
                normalized_token in {"в", "b", "v"}
                or normalized_token.startswith(("бой", "бои", "boi", "boy"))
            )
            if not token or (
                confidence < 12
                and not short_ok_token
                and not activate_token
                and not claim_token
                and not enter_battle_token
            ):
                continue
            key = (
                int(data["block_num"][i]),
                int(data["par_num"][i]),
                int(data["line_num"][i]),
            )
            groups.setdefault(key, []).append(i)

        elements: dict[str, list[Match]] = {key: [] for key in ELEMENT_IDS}
        auto_battle: list[Match] = []
        ok_buttons: list[Match] = []
        activate_buttons: list[Match] = []
        claim_buttons: list[Match] = []
        enter_battle_buttons: list[Match] = []
        for indices in groups.values():
            text = " ".join((data["text"][i] or "").strip() for i in indices)
            left = min(int(data["left"][i]) for i in indices)
            top = min(int(data["top"][i]) for i in indices)
            right = max(int(data["left"][i]) + int(data["width"][i]) for i in indices)
            bottom = max(int(data["top"][i]) + int(data["height"][i]) for i in indices)
            confidence_values = []
            for i in indices:
                try:
                    confidence_values.append(float(data["conf"][i]))
                except (TypeError, ValueError):
                    pass
            confidence = sum(confidence_values) / max(1, len(confidence_values)) / 100.0
            match = Match(
                round(left / scale) + origin_x, round(top / scale) + origin_y,
                max(1, round((right - left) / scale)),
                max(1, round((bottom - top) / scale)),
                max(0.0, min(1.0, confidence)),
            )

            element = self._element_from_allowed_line(text)
            if element:
                elements[element].append(match)

            center_x, center_y = match.center
            in_lower_right = center_x >= screen_width * 0.48 and center_y >= screen_height * 0.48
            if in_lower_right and self._is_auto_battle_line(text):
                auto_battle.append(match)
            if self._is_ok_line(text):
                ok_buttons.append(match)
                logging.info(
                    "OK candidate recognized: text=%r bounds=(%s,%s,%s,%s) confidence=%.2f",
                    text, match.x, match.y, match.width, match.height, match.score,
                )
            if self._is_activate_line(text):
                activate_buttons.append(match)
            if self._is_claim_line(text):
                claim_buttons.append(match)
            if self._is_enter_battle_line(text):
                enter_battle_buttons.append(match)

        if detect_claim and not claim_buttons:
            # Reuse the current frame instead of launching Tesseract again.
            claim_buttons.extend(
                Match(
                    match.x + origin_x, match.y + origin_y,
                    match.width, match.height, match.score,
                )
                for match in self._claim_matches_from_ocr_data(data, scale)
            )

        if not ok_buttons:
            # Reuse split "О" + "К" glyphs from the current OCR result.
            ok_buttons.extend(
                Match(
                    match.x + origin_x, match.y + origin_y,
                    match.width, match.height, match.score,
                )
                for match in self._ok_matches_from_ocr_data(data, scale)
            )

        clean_elements = {key: tuple(value) for key, value in elements.items() if value}
        auto_battle.sort(key=lambda item: (item.score, item.center[1], item.center[0]), reverse=True)
        ok_buttons.sort(key=lambda item: (item.score, item.center[1], item.center[0]), reverse=True)
        activate_buttons.sort(
            key=lambda item: (item.score, item.center[1], item.center[0]), reverse=True
        )
        claim_buttons.sort(
            key=lambda item: (item.score, item.center[1], item.center[0]), reverse=True
        )
        enter_battle_buttons.sort(
            key=lambda item: (item.score, item.width * item.height), reverse=True
        )
        return (
            clean_elements,
            tuple(auto_battle),
            tuple(ok_buttons),
            tuple(activate_buttons),
            tuple(claim_buttons),
            tuple(enter_battle_buttons),
        )

    def _find_attack_buttons(self, screenshot) -> tuple[Match, ...]:

        if self._cv2 is None or self._np is None:
            return ()
        cv2, np = self._cv2, self._np
        rgb_image = screenshot if screenshot.mode == "RGB" else screenshot.convert("RGB")
        rgb = np.asarray(rgb_image)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)

        mask = cv2.inRange(
            hsv,
            np.array([34, 65, 55], dtype=np.uint8),
            np.array([96, 255, 255], dtype=np.uint8),
        )
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 5))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
        contours, _hierarchy = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        height, width = rgb.shape[:2]
        found: list[Match] = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            ratio = w / max(1, h)
            area = cv2.contourArea(contour)
            if w < width * 0.055 or h < height * 0.025:
                continue
            if not 2.2 <= ratio <= 6.2 or area < width * height * 0.0012:
                continue
            found.append(Match(int(x), int(y), int(w), int(h), 0.95))


        found.sort(key=lambda item: (item.x, item.y))
        deduped: list[Match] = []
        for match in found:
            if any(
                abs(match.center[0] - previous.center[0]) < min(match.width, previous.width) * 0.55
                and abs(match.center[1] - previous.center[1]) < max(match.height, previous.height)
                for previous in deduped
            ):
                continue
            deduped.append(match)
        return tuple(deduped)

    @staticmethod
    def _find_auto_battle_buttons(
        screenshot,
        green_buttons: tuple[Match, ...],
        text_matches: tuple[Match, ...],
    ) -> tuple[Match, ...]:
        width, height = screenshot.size
        candidates = [
            match for match in green_buttons
            if match.center[0] >= width * 0.74
            and height * 0.58 <= match.center[1] <= height * 0.95
            and match.width >= width * 0.055
            and match.height >= height * 0.025
            and 2.2 <= match.width / max(1, match.height) <= 6.2
        ]

        for text_match in text_matches:
            tx, ty = text_match.center
            matching_buttons = [
                button for button in candidates
                if button.x - 18 <= tx <= button.x + button.width + 18
                and button.y - 16 <= ty <= button.y + button.height + 16
            ]
            if matching_buttons:
                selected = min(
                    matching_buttons,
                    key=lambda button: (
                        abs(button.center[0] - tx) + abs(button.center[1] - ty)
                    ),
                )
                logging.info(
                    "Auto-battle OCR text matched green button: bounds=(%s,%s,%s,%s)",
                    selected.x, selected.y, selected.width, selected.height,
                )
                return (selected,)

        if text_matches:
            return text_matches

        upper_zone = [
            match for match in candidates
            if width * 0.76 <= match.center[0] <= width * 0.98
            and height * 0.66 <= match.center[1] <= height * 0.82
        ]
        if len(upper_zone) == 1:
            selected = upper_zone[0]
            logging.info(
                "Auto-battle detected by green button position: bounds=(%s,%s,%s,%s)",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        ordered = sorted(candidates, key=lambda match: match.center[1])
        for upper in ordered:
            for lower in ordered:
                if lower.center[1] <= upper.center[1]:
                    continue
                overlap = max(
                    0,
                    min(upper.x + upper.width, lower.x + lower.width)
                    - max(upper.x, lower.x),
                ) / max(1, min(upper.width, lower.width))
                width_similarity = min(upper.width, lower.width) / max(
                    1, max(upper.width, lower.width)
                )
                height_similarity = min(upper.height, lower.height) / max(
                    1, max(upper.height, lower.height)
                )
                gap = lower.y - (upper.y + upper.height)
                max_height = max(upper.height, lower.height)
                if (
                    overlap >= 0.72
                    and abs(upper.center[0] - lower.center[0]) <= width * 0.035
                    and width_similarity >= 0.75
                    and height_similarity >= 0.65
                    and 0.15 * max_height <= gap <= 2.0 * max_height
                ):
                    logging.info(
                        "Auto-battle detected as upper of two stacked green buttons: "
                        "upper=(%s,%s,%s,%s), lower=(%s,%s,%s,%s)",
                        upper.x, upper.y, upper.width, upper.height,
                        lower.x, lower.y, lower.width, lower.height,
                    )
                    return (upper,)

        logging.info(
            "No safe visual Auto-battle match; green candidates=%s",
            [(m.x, m.y, m.width, m.height) for m in candidates],
        )
        return ()

    @staticmethod
    def _find_ok_button(
        screenshot,
        green_buttons: tuple[Match, ...],
        text_matches: tuple[Match, ...],
    ) -> tuple[Match, ...]:
        width, height = screenshot.size
        candidates = [
            button for button in green_buttons
            if width * 0.48 <= button.center[0] <= width * 0.84
            and height * 0.68 <= button.center[1] <= height * 0.96
            and button.width >= width * 0.075
            and button.height >= height * 0.035
            and 2.2 <= button.width / max(1, button.height) <= 4.8
        ]

        matched = []
        for button in candidates:
            margin_x = max(10, int(button.width * 0.12))
            margin_y = max(8, int(button.height * 0.22))
            for text_match in text_matches:
                tx, ty = text_match.center
                if (
                    button.x - margin_x <= tx <= button.x + button.width + margin_x
                    and button.y - margin_y <= ty <= button.y + button.height + margin_y
                ):
                    matched.append(button)
                    break

        if len(matched) == 1:
            selected = matched[0]
            logging.info(
                "OK selected by text inside green confirmation button: bounds=(%s,%s,%s,%s)",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        if len(matched) > 1:
            logging.warning(
                "Several green buttons contain an OK OCR match; refusing ambiguous click: %s",
                [(m.x, m.y, m.width, m.height) for m in matched],
            )
            return ()

        if len(candidates) == 1:
            selected = candidates[0]
            logging.info(
                "OK selected by unique lower-center green confirmation button: "
                "bounds=(%s,%s,%s,%s); OCR text not required",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        if candidates:
            logging.warning(
                "Several possible green OK buttons in confirmation area; refusing ambiguous click: %s",
                [(m.x, m.y, m.width, m.height) for m in candidates],
            )
            return ()

        visible_text = [
            match for match in text_matches
            if width * 0.48 <= match.center[0] <= width * 0.84
            and height * 0.68 <= match.center[1] <= height * 0.96
        ]
        if len(visible_text) == 1:
            selected = visible_text[0]
            logging.info(
                "OK selected by unique OCR match in confirmation area: "
                "bounds=(%s,%s,%s,%s)",
                selected.x, selected.y, selected.width, selected.height,
            )
            return (selected,)

        if visible_text:
            target_x = width * 0.645
            target_y = height * 0.835
            visible_text.sort(
                key=lambda match: (
                    abs(match.center[0] - target_x) / max(1, width)
                    + abs(match.center[1] - target_y) / max(1, height)
                )
            )
            first = visible_text[0]
            first_distance = (
                abs(first.center[0] - target_x) / max(1, width)
                + abs(first.center[1] - target_y) / max(1, height)
            )
            if first_distance <= 0.12:
                logging.info(
                    "OK selected by lower confirmation-row position: "
                    "bounds=(%s,%s,%s,%s)",
                    first.x, first.y, first.width, first.height,
                )
                return (first,)

        logging.warning(
            "No unambiguous OK target in lower confirmation area; "
            "OCR candidates=%s green candidates=%s",
            [(m.x, m.y, m.width, m.height) for m in text_matches],
            [(m.x, m.y, m.width, m.height) for m in green_buttons],
        )
        return ()

    @staticmethod
    def _find_ok_button_anywhere(
        green_buttons: tuple[Match, ...],
        text_matches: tuple[Match, ...],
    ) -> tuple[Match, ...]:
        matched: list[Match] = []
        for button in green_buttons:
            margin_x = max(10, int(button.width * 0.12))
            margin_y = max(8, int(button.height * 0.22))
            if any(
                button.x - margin_x <= text.center[0] <= button.x + button.width + margin_x
                and button.y - margin_y <= text.center[1] <= button.y + button.height + margin_y
                for text in text_matches
            ):
                matched.append(button)

        if len(matched) == 1:
            return (matched[0],)
        if len(matched) > 1:
            logging.warning(
                "Several green buttons contain an OK text; refusing ambiguous reward click: %s",
                [(m.x, m.y, m.width, m.height) for m in matched],
            )
        return ()

    @staticmethod
    def _ocr_region_for_mode(
        screenshot, green_buttons: tuple[Match, ...], mode: str,
    ) -> tuple[int, int, int, int] | None:
        width, height = screenshot.size
        button_candidates = [
            button for button in green_buttons
            if button.width >= width * 0.055
            and button.height >= height * 0.025
            and 2.2 <= button.width / max(1, button.height) <= 6.2
        ]

        if mode == "choices":
            # The titan-element labels sit immediately above the green attack controls.
            if not button_candidates:
                return None
            pad_x = max(140, int(width * 0.14))
            pad_y = max(200, int(height * 0.30))
            return (
                max(0, min(button.x - pad_x for button in button_candidates)),
                max(0, min(button.y - pad_y for button in button_candidates)),
                min(width, max(button.x + button.width + pad_x for button in button_candidates)),
                min(height, max(button.y + max(8, int(button.height * 0.22))
                                for button in button_candidates)),
            )

        if mode == "enter_battle":
            # The CTA can move and its green shade is not always detected
            # (brightness, translation, browser scaling). Always OCR the full
            # game frame instead of cropping around unrelated green shapes.
            return (0, 0, width, height)

        regions = {
            "auto": (0.52, 0.50, 1.00, 1.00),
            "ok": (0.40, 0.62, 0.90, 0.99),
            # The Activate dialog can appear in different screen areas.
            "activate": (0.00, 0.00, 1.00, 1.00),
            "claim": (0.43, 0.47, 0.85, 0.90),
        }
        if mode in regions:
            left, top, right, bottom = regions[mode]
            return (
                int(width * left), int(height * top),
                int(width * right), int(height * bottom),
            )

        return (0, 0, width, height)

    def scan(
        self, screenshot, detect_claim: bool = False, mode: str | None = None,
    ) -> ScanResult:
        raw_buttons = self._find_attack_buttons(screenshot)
        scan_mode = mode or ("claim" if detect_claim else "full")
        region = self._ocr_region_for_mode(screenshot, raw_buttons, scan_mode)
        if region is None:
            elements = {}
            auto_battle_text = ()
            ok_text_matches = ()
            activate_buttons = ()
            claim_buttons = ()
            enter_battle_text_matches = ()
        else:
            (
                elements, auto_battle_text, ok_text_matches,
                activate_buttons, claim_buttons, enter_battle_text_matches,
            ) = self._ocr(
                screenshot, detect_claim=detect_claim,
                region=region, mode=scan_mode,
                psm=6 if scan_mode in {"ok", "claim"} else 11,
            )
        auto_battle_buttons = self._find_auto_battle_buttons(
            screenshot, raw_buttons, auto_battle_text
        )
        enter_battle_buttons = self._find_enter_battle_buttons(
            screenshot, raw_buttons, enter_battle_text_matches
        )
        ok_buttons = self._find_ok_button(
            screenshot, raw_buttons, ok_text_matches
        )
        ok_anywhere_buttons = self._find_ok_button_anywhere(
            raw_buttons, ok_text_matches
        )
        claim_text_matches = tuple(claim_buttons)
        claim_buttons = self._find_claim_button(
            screenshot, raw_buttons, claim_text_matches
        )


        buttons = []
        for button in raw_buttons:
            bx, by = button.center
            aligned = False
            for matches in elements.values():
                for line in matches:
                    ex, ey = line.center
                    if ey < by and abs(ex - bx) <= max(140, int(screenshot.width * 0.14)):
                        aligned = True
                        break
                if aligned:
                    break
            if aligned:
                buttons.append(button)
        return ScanResult(
            tuple(buttons), elements, screenshot.size,
            auto_battle_buttons, ok_buttons, activate_buttons, claim_buttons,
            enter_battle_buttons, ok_anywhere_buttons, raw_buttons,
            claim_text_matches,
        )

def choose_decision(result: ScanResult, order: Iterable[str],
                    screen_size: tuple[int, int] | None = None) -> Decision | None:

    buttons = list(result.attack_buttons)
    if len(buttons) == 0 or len(buttons) > 2:
        return None

    screenshot_w, screenshot_h = result.screenshot_size
    if screen_size is None:


        scale_x = scale_y = 1.0
    else:
        logical_w, logical_h = screen_size
        scale_x = logical_w / max(1, screenshot_w)
        scale_y = logical_h / max(1, screenshot_h)

    if len(buttons) == 1:
        bx, by = buttons[0].center
        return Decision((round(bx * scale_x), round(by * scale_y)),
                        "Найден единственный вариант", 1)


    ranking = {element_id: index for index, element_id in enumerate(order)}
    choices: list[tuple[int, Match, str]] = []
    used_lines: set[tuple[str, int, int]] = set()
    for button in buttons:
        bx, by = button.center
        candidates: list[tuple[float, str, Match]] = []
        for element_id, matches in result.element_matches.items():
            for match in matches:
                ex, ey = match.center
                key = (element_id, match.x, match.y)
                if key in used_lines or ey >= by:
                    continue

                allowed_dx = max(140, int(screenshot_w * 0.14))
                if abs(ex - bx) <= allowed_dx:
                    candidates.append((abs(ex - bx) + (by - ey) * 0.04, element_id, match))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])


        nearest_distance = candidates[0][0]
        nearest_cluster = [item for item in candidates if item[0] <= nearest_distance + 18]
        _distance, element_id, match = min(nearest_cluster, key=lambda item: item[0])
        used_lines.add((element_id, match.x, match.y))
        if element_id not in ranking:
            return None
        choices.append((ranking[element_id], button, element_id))

    choices.sort(key=lambda item: item[0])
    _priority, best_button, best_element = choices[0]
    bx, by = best_button.center
    element_names = {"earth": "Земля", "water": "Вода", "fire": "Огонь", "any": "Любая"}
    return Decision((round(bx * scale_x), round(by * scale_y)),
                    f"Выбрана стихия: {element_names.get(best_element, best_element)}", 2)


def canonical_hotkey(value: str) -> str:

    if not isinstance(value, str):
        raise ValueError("Клавиша должна быть текстом")
    value = value.strip()
    if value.casefold() in {"ё", "yo", "cyrillic_io"}:
        return "Ё"
    parts = [part.strip() for part in value.split("+") if part.strip()]
    if not 1 <= len(parts) <= 4:
        raise ValueError("Укажи от одной до четырёх клавиш")

    aliases = {
        "control": "Ctrl", "ctrl": "Ctrl", "option": "Alt", "alt": "Alt",
        "shift": "Shift", "cmd": "Cmd", "command": "Cmd", "win": "Cmd",
        "windows": "Cmd", "esc": "Esc", "escape": "Esc", "return": "Enter",
        "spacebar": "Space", "page_up": "PageUp", "page_down": "PageDown",
    }
    allowed_named = {
        "Space", "Tab", "Enter", "Esc", "Backspace", "Delete", "Insert",
        "Home", "End", "PageUp", "PageDown", "Up", "Down", "Left", "Right",
    }
    normalized: list[str] = []
    for raw in parts:
        lowered = raw.casefold()
        if lowered in aliases:
            part = aliases[lowered]
        elif len(raw) == 1 and raw.isalnum():
            part = raw.upper()
        elif lowered.startswith("f") and lowered[1:].isdigit() and 1 <= int(lowered[1:]) <= 20:
            part = lowered.upper()
        else:
            part = raw[:1].upper() + raw[1:]
            if part not in allowed_named:
                raise ValueError(f"Неизвестная клавиша: {raw}")
        if part.casefold() in {item.casefold() for item in normalized}:
            raise ValueError("Одна и та же клавиша указана несколько раз")
        normalized.append(part)

    modifiers = {"Ctrl", "Alt", "Shift", "Cmd"}
    if all(part in modifiers for part in normalized):
        raise ValueError("Добавь обычную клавишу к модификаторам")

    modifier_order = {"Cmd": 0, "Ctrl": 1, "Alt": 2, "Shift": 3}
    original_order = {item: index for index, item in enumerate(normalized)}
    normalized.sort(key=lambda item: (modifier_order.get(item, 10), original_order[item]))
    return "+".join(normalized)


def normalize_hotkey(value: str) -> str:

    display = canonical_hotkey(value)
    parts = [part.lower() for part in display.split("+")]
    aliases = {
        "ctrl": "<ctrl>", "alt": "<alt>", "shift": "<shift>",
        "cmd": "<cmd>", "esc": "<esc>", "space": "<space>",
        "tab": "<tab>", "enter": "<enter>", "backspace": "<backspace>",
        "delete": "<delete>", "insert": "<insert>", "home": "<home>",
        "end": "<end>", "pageup": "<page_up>", "pagedown": "<page_down>",
        "up": "<up>", "down": "<down>", "left": "<left>", "right": "<right>",
    }
    converted = []
    for part in parts:
        if part in aliases:
            converted.append(aliases[part])
        elif part.startswith("f") and part[1:].isdigit():
            converted.append(f"<{part}>")
        elif len(part) == 1:
            converted.append(part)
        else:
            converted.append(f"<{part}>")
    return "+".join(converted)


def is_yo_key_event(key, platform_name: str | None = None, os_name_value: str | None = None) -> bool:
    platform_name = platform_name or sys.platform
    os_name_value = os_name_value or os.name
    char = getattr(key, "char", None)
    if isinstance(char, str) and char.casefold() == "ё":
        return True
    vk = getattr(key, "vk", None)
    if os_name_value == "nt" and vk == 0xC0:
        return True
    if platform_name == "darwin" and vk == 50:
        return True
    return False


def _diagnostic_log_path() -> Path:
    return diagnostic_log_path()


def _macos_hotkey_permission_report(request_prompt: bool = True) -> tuple[bool, bool, str]:


    import Quartz

    input_allowed = None
    input_note = "Input Monitoring API unavailable"
    try:
        preflight = getattr(Quartz, "CGPreflightListenEventAccess", None)
        request = getattr(Quartz, "CGRequestListenEventAccess", None)
        if callable(preflight):
            input_allowed = bool(preflight())
            input_note = f"Input Monitoring={'granted' if input_allowed else 'not granted'}"
            if not input_allowed and request_prompt and callable(request):
                try:
                    request_result = bool(request())
                    logging.info("CGRequestListenEventAccess returned %s", request_result)
                except Exception:
                    logging.exception("CGRequestListenEventAccess failed")
                time.sleep(0.35)
                input_allowed = bool(preflight())
                input_note = f"Input Monitoring={'granted' if input_allowed else 'not granted'}"
        else:


            input_allowed = True
            input_note = "Input Monitoring preflight unavailable; listener will verify"
    except Exception as exc:
        input_allowed = False
        input_note = f"Input Monitoring check failed: {type(exc).__name__}: {exc}"

    accessibility_allowed = None
    accessibility_note = "Accessibility API unavailable"
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )
        try:
            accessibility_allowed = bool(
                AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: bool(request_prompt)})
            )
        except Exception:
            logging.exception("AXIsProcessTrustedWithOptions failed; trying non-prompt check")
            from ApplicationServices import AXIsProcessTrusted
            accessibility_allowed = bool(AXIsProcessTrusted())
        accessibility_note = (
            f"Accessibility={'granted' if accessibility_allowed else 'not granted'}"
        )
    except Exception as exc:


        accessibility_allowed = True
        accessibility_note = f"Accessibility preflight unavailable ({type(exc).__name__}: {exc})"

    report = f"{input_note}; {accessibility_note}"
    return bool(input_allowed), bool(accessibility_allowed), report


def _global_hotkey_listener_process(hotkey: str, messages) -> None:

    log_stream = None
    try:
        log_path, log_stream, log_errors = open_diagnostic_log()
        log_handler = logging.StreamHandler(log_stream if log_stream is not None else sys.stderr)
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [%(processName)s/%(threadName)s] %(message)s",
            handlers=[log_handler],
            force=True,
        )
        faulthandler.enable(file=log_stream if log_stream is not None else sys.stderr, all_threads=True)
        if log_errors:
            logging.warning("Some diagnostic log locations were unavailable: %s", " | ".join(log_errors))
        if log_path is None:
            logging.warning("File logging is unavailable in the hotkey process; using stderr")
        else:
            logging.info("Diagnostic log: %s", log_path)
        executable = str(Path(sys.executable).resolve())
        logging.info(
            "Global hotkey child starting: pid=%s ppid=%s executable=%s argv0=%s hotkey=%s",
            os.getpid(), os.getppid(), executable, sys.argv[0], hotkey,
        )

        if sys.platform == "darwin":
            input_allowed, accessibility_allowed, permission_report = _macos_hotkey_permission_report(
                request_prompt=True
            )
            logging.info("macOS keyboard permission report: %s", permission_report)
            if not input_allowed or not accessibility_allowed:
                raise PermissionError(
                    f"{permission_report}. Исполняемый Python: {executable}. "
                    "Добавь этот Python в Настройки системы → Конфиденциальность и безопасность "
                    "→ Мониторинг ввода и Универсальный доступ. Также оставь включённым Terminal. "
                    "После выдачи разрешений полностью закрой Terminal (Cmd+Q) и запусти снова."
                )

        from pynput import keyboard

        if hotkey == "Ё":
            key_is_down = {"value": False}

            def on_press(key):
                if is_yo_key_event(key) and not key_is_down["value"]:
                    key_is_down["value"] = True
                    messages.put(("pressed", ""))

            def on_release(key):
                if is_yo_key_event(key):
                    key_is_down["value"] = False

            listener = keyboard.Listener(on_press=on_press, on_release=on_release)
            listener.start()
            listener.wait()
            if not listener.is_alive():
                raise RuntimeError("Глобальный обработчик клавиши Ё не запустился")
            messages.put(("ready", f"pid={os.getpid()}; python={executable}; hotkey=Ё"))
            logging.info("Global single-key listener ready: Ё")
            listener.join()
        else:
            from pynput.keyboard import GlobalHotKeys
            listener = GlobalHotKeys({normalize_hotkey(hotkey): lambda: messages.put(("pressed", ""))})
            listener.start()
            listener.wait()
            if not listener.is_alive():
                raise RuntimeError("Глобальный обработчик клавиш не запустился")
            messages.put(("ready", f"pid={os.getpid()}; python={executable}; hotkey={normalize_hotkey(hotkey)}"))
            logging.info("Global hotkey listener ready: %s", normalize_hotkey(hotkey))
            listener.join()
        messages.put(("listener_stopped", "Глобальный обработчик клавиш завершился"))
    except BaseException as exc:
        logging.exception("Global hotkey listener process failed")
        detail = f"{type(exc).__name__}: {exc}"
        try:
            messages.put(("error", detail))
        except Exception:
            pass
        if log_stream:
            import traceback
            traceback.print_exc(file=log_stream)
    finally:
        if log_stream:
            try:
                log_stream.flush()
                log_stream.close()
            except Exception:
                pass


class DungeonAutomation:


    def __init__(self, *, get_order: Callable[[], list[str]],
                 on_status: Callable[[str], None], on_state: Callable[[str], None],
                 hotkey: str = "Ё", on_countdown: Callable[[float | None], None] | None = None,
                 on_error: Callable[[str], None] | None = None) -> None:
        self.get_order = get_order
        self.on_status = on_status
        self.on_state = on_state
        self.on_countdown = on_countdown or (lambda _seconds: None)
        self.on_error = on_error or (lambda _message: None)
        self.hotkey = canonical_hotkey(hotkey)
        self.recognizer = GameScreenRecognizer()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._thread: threading.Thread | None = None
        self._hotkey_process = None
        self._hotkey_queue = None
        self._hotkey_monitor_stop = None
        self._hotkey_monitor_thread = None
        self._lock = threading.RLock()
        self._running = False
        self._waiting_transition = False
        self._last_choice_signature = None
        self._last_error = ""
        self._hotkey_start_error = ""
        self._click_sent_at: float | None = None
        self._auto_battle_pending = False
        self._auto_battle_stage: str | None = None
        self._completed_cycles = 0
        self._auto_battle_due_at: float | None = None
        self._auto_battle_deadline: float | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def hotkey_ready(self) -> bool:
        process = self._hotkey_process
        return process is not None and process.is_alive()

    def enable_hotkey(self) -> bool:
        if self.hotkey_ready:
            return True
        started = self._start_hotkey_listener()
        if started:
            self.on_status(f"Глобальная клавиша {self.hotkey}: запуск / пауза / продолжить")
            logging.info("Global toggle hotkey enabled: %s", self.hotkey)
        return started

    def toggle_global(self) -> None:
        if self.running:
            self.toggle_pause()
        else:
            self.start()

    def start(self) -> bool:

        with self._lock:
            if self._running:
                return True

        old_thread = self._thread
        if old_thread is not None and old_thread.is_alive():
            old_thread.join(timeout=0.8)
            if old_thread.is_alive():
                self.on_status("Предыдущий цикл ещё завершается. Повтори запуск через мгновение.")
                return False

        with self._lock:
            if self._running:
                return True
            self._stop.clear()
            self._paused.clear()
            self._waiting_transition = False
            self._last_choice_signature = None
            self._last_error = ""
            self._hotkey_start_error = ""
            self._click_sent_at = None
            self._auto_battle_pending = False
            self._auto_battle_stage = None
            self._completed_cycles = 0
            self._auto_battle_due_at = None
            self._auto_battle_deadline = None

        logging.info("Starting automation; global toggle hotkey: %s", self.hotkey)
        if not self.enable_hotkey():
            executable = str(Path(sys.executable).resolve())
            detail = getattr(self, "_hotkey_start_error", "причина не вернулась от системного обработчика")
            if sys.platform == "darwin":
                message = (
                    f"Не удалось включить глобальную клавишу {self.hotkey}.\n\n"
                    f"Диагностика: {detail}\n\n"
                    "macOS может требовать разрешение отдельно для Terminal и Python. "
                    "Включи Terminal и указанный исполняемый файл Python в обоих разделах: "
                    "Настройки системы → Конфиденциальность и безопасность → Мониторинг ввода "
                    "и Универсальный доступ. Затем полностью закрой Terminal (Cmd+Q) и запусти снова.\n\n"
                    f"Исполняемый Python: {executable}\n"
                    f"Журнал: {_diagnostic_log_path()}\n"
                    "Автоклики не запущены."
                )
            else:
                message = (
                    f"Не удалось включить глобальную клавишу {self.hotkey}: {detail}. "
                    f"Журнал: {_diagnostic_log_path()}. Автоклики не запущены."
                )
            self.on_status(message)
            self.on_state("error")
            self.on_error(message)
            return False

        with self._lock:
            self._running = True
            self._auto_battle_pending = True
            self._auto_battle_stage = "enter_battle"
            self._auto_battle_deadline = time.monotonic() + 30.0
        self.on_countdown(None)
        self.on_status(f"Активно. {self.hotkey} — пауза / продолжение; из остановки — запуск")
        self.on_state("running")
        self._thread = threading.Thread(
            target=self._run, name="ChaosDungeonAutomation", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._paused.clear()
        self._auto_battle_pending = False
        self._auto_battle_stage = None
        self._auto_battle_due_at = None
        self._auto_battle_deadline = None
        with self._lock:
            was_running = self._running
            self._running = False
        self.on_countdown(None)
        if was_running:
            self.on_state("stopped")
            self.on_status(f"Автовыбор остановлен. Нажми {self.hotkey}, чтобы запустить снова")

    def shutdown(self) -> None:
        self.stop()
        self._stop_hotkey_listener()

    def toggle_pause(self) -> None:
        if not self.running:
            return
        if self._paused.is_set():
            self._paused.clear()
            self.on_countdown(None)
            self.on_state("running")
            self.on_status(f"Продолжаю. {self.hotkey} — снова пауза")
        else:
            self._paused.set()
            self.on_countdown(None)
            self.on_state("paused")
            self.on_status(f"Пауза включена. {self.hotkey} — продолжить")

    def set_hotkey(self, value: str) -> bool:
        try:
            value = canonical_hotkey(value)
        except ValueError as exc:
            self.on_status(str(exc))
            self.on_error(str(exc))
            return False
        old_value = self.hotkey
        was_ready = self.hotkey_ready
        self.hotkey = value
        if not was_ready:
            if self._start_hotkey_listener():
                self.on_status(f"Глобальная клавиша: {self.hotkey}")
                return True
            self.hotkey = old_value
            return False
        self._stop_hotkey_listener()
        if self._start_hotkey_listener():
            self.on_status(f"Глобальная клавиша: {self.hotkey}")
            return True
        self.hotkey = old_value
        restored = self._start_hotkey_listener()
        message = f"Не удалось зарегистрировать {value}; оставлено прежнее сочетание {old_value}."
        if not restored:
            message += " Аварийная клавиша тоже недоступна — автоматизация полностью остановлена."
            self._stop.set()
            self._paused.clear()
            with self._lock:
                self._running = False
            self.on_state("error")
        self.on_status(message)
        self.on_error(message)
        return False

    def _start_hotkey_listener(self) -> bool:

        process = None
        messages = None
        try:
            context = mp.get_context("spawn")
            messages = context.Queue()
            process = context.Process(
                target=_global_hotkey_listener_process,
                args=(self.hotkey, messages),
                name="ChaosElementsHotkey",
                daemon=True,
            )
            process.start()
            try:
                kind, detail = messages.get(timeout=5.0)
            except queue_module.Empty:
                raise RuntimeError("обработчик не подтвердил запуск за 5 секунд")
            if kind != "ready":
                raise RuntimeError(detail or "обработчик клавиш не запустился")
            if not process.is_alive():
                raise RuntimeError(f"процесс сочетания клавиш завершился (код {process.exitcode})")

            self._hotkey_process = process
            self._hotkey_queue = messages
            stop_event = threading.Event()
            self._hotkey_monitor_stop = stop_event
            monitor = threading.Thread(
                target=self._monitor_hotkey_process,
                args=(process, messages, stop_event),
                name="ChaosHotkeyMonitor",
                daemon=True,
            )
            self._hotkey_monitor_thread = monitor
            monitor.start()
            return True
        except Exception as exc:
            self._hotkey_start_error = str(exc)
            if process is not None:
                try:
                    if process.is_alive():
                        process.terminate()
                    process.join(timeout=1.0)
                except Exception:
                    pass
            if messages is not None:
                try:
                    messages.close()
                except Exception:
                    pass
            self._hotkey_process = None
            self._hotkey_queue = None
            self._hotkey_monitor_stop = None
            self._hotkey_monitor_thread = None
            logging.exception("Could not start global hotkey child process")
            self.on_status(f"Горячая клавиша недоступна: {exc}")
            return False

    def _monitor_hotkey_process(self, process, messages, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                kind, detail = messages.get(timeout=0.2)
            except queue_module.Empty:
                kind, detail = "", ""
            except (EOFError, OSError, ValueError):
                kind, detail = "listener_stopped", "Связь с обработчиком клавиш потеряна"

            if kind == "pressed":
                self.toggle_global()
            elif kind in ("error", "listener_stopped"):
                if not stop_event.is_set():
                    message = (
                        f"Горячая клавиша перестала работать: {detail}. "
                        "Автовыбор полностью остановлен ради безопасности. "
                        f"Журнал: {_diagnostic_log_path()}"
                    )
                    self._abort_after_hotkey_loss(message)
                return

            if not process.is_alive():
                if not stop_event.is_set():
                    message = (
                        "Системный обработчик клавиш аварийно завершился "
                        f"(код {process.exitcode}). Автовыбор полностью остановлен. "
                        "Проверь разрешение «Мониторинг ввода» в macOS. "
                        f"Журнал: {_diagnostic_log_path()}"
                    )
                    self._abort_after_hotkey_loss(message)
                return

    def _abort_after_hotkey_loss(self, message: str) -> None:

        logging.error(message)
        self._stop.set()
        self._paused.clear()
        self.on_countdown(None)
        with self._lock:
            self._running = False
        self.on_state("error")
        self.on_status(message)
        self.on_error(message)
        self._stop_hotkey_listener()

    def _stop_hotkey_listener(self) -> None:
        stop_event, self._hotkey_monitor_stop = self._hotkey_monitor_stop, None
        if stop_event is not None:
            stop_event.set()
        monitor, self._hotkey_monitor_thread = self._hotkey_monitor_thread, None
        process, self._hotkey_process = self._hotkey_process, None
        messages, self._hotkey_queue = self._hotkey_queue, None
        if process is not None:
            try:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=1.0)
            except Exception:
                pass
        if monitor is not None and monitor is not threading.current_thread():
            monitor.join(timeout=0.5)
        if messages is not None:
            try:
                messages.close()
                messages.cancel_join_thread()
            except Exception:
                pass

    @staticmethod
    def _choice_signature(result: ScanResult):
        buttons = tuple(sorted((m.center[0] // 12, m.center[1] // 12) for m in result.attack_buttons))
        elements = tuple(sorted(
            (key, tuple(sorted((m.center[0] // 12, m.center[1] // 12) for m in matches)))
            for key, matches in result.element_matches.items()
        ))
        return buttons, elements

    def _report_fatal(self, message: str) -> None:
        logging.error("Fatal automation state: %s", message)
        self._last_error = message
        self.on_status(message)
        self.on_state("error")
        self.on_error(message)

    @staticmethod
    def _save_scan_debug(
        screenshot, result: ScanResult, target: tuple[int, int] | None = None,
        screen_size: tuple[int, int] | None = None,
    ) -> Path | None:

        try:
            from PIL import ImageDraw

            image = screenshot.convert("RGB").copy()
            draw = ImageDraw.Draw(image)

            element_colors = {
                "earth": "#65E69A", "water": "#63B8FF",
                "fire": "#FF786C", "any": "#D5C6FF",
            }
            for element_id, matches in result.element_matches.items():
                for match in matches:
                    draw.rectangle(
                        (match.x, match.y, match.x + match.width, match.y + match.height),
                        outline=element_colors.get(element_id, "#FFFFFF"), width=3,
                    )
                    draw.text((match.x, max(0, match.y - 18)), element_id.upper(),
                              fill=element_colors.get(element_id, "#FFFFFF"))

            for index, match in enumerate(result.attack_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#35E6FF", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"ATTACK {index}", fill="#35E6FF")
            for index, match in enumerate(result.auto_battle_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#FF4FD8", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"AUTO BATTLE {index}", fill="#FF4FD8")
            for index, match in enumerate(result.ok_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#FFE066", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"OK {index}", fill="#FFE066")
            for index, match in enumerate(result.activate_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#74F0A5", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"ACTIVATE {index}", fill="#74F0A5")
            for index, match in enumerate(result.claim_text_matches, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#FF5CC8", width=3,
                )
                draw.text((match.x, max(0, match.y - 20)), f"CLAIM OCR {index}", fill="#FF5CC8")
            for index, match in enumerate(result.claim_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#63D7FF", width=5,
                )
                draw.text((match.x, max(0, match.y - 20)), f"CLAIM TARGET {index}", fill="#63D7FF")
            for index, match in enumerate(result.enter_battle_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#FFB347", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"ENTER BATTLE {index}", fill="#FFB347")
            for index, match in enumerate(result.ok_anywhere_buttons, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#59E0C2", width=4,
                )
                draw.text((match.x, max(0, match.y - 20)), f"REWARD OK {index}", fill="#59E0C2")
            for index, match in enumerate(result.green_button_candidates, start=1):
                draw.rectangle(
                    (match.x, match.y, match.x + match.width, match.y + match.height),
                    outline="#B7FF35", width=2,
                )
                draw.text((match.x, max(0, match.y - 16)), f"GREEN {index}", fill="#B7FF35")
            if target is not None:
                x, y = target


                if screen_size:
                    x = round(x * image.width / max(1, screen_size[0]))
                    y = round(y * image.height / max(1, screen_size[1]))
                radius = 18
                draw.ellipse((x-radius, y-radius, x+radius, y+radius),
                             outline="#FF3030", width=5)
                draw.line((x-28, y, x+28, y), fill="#FF3030", width=3)
                draw.line((x, y-28, x, y+28), fill="#FF3030", width=3)
                draw.text((min(image.width - 160, x + 22), max(0, y - 20)),
                          f"CLICK {x},{y}", fill="#FF5555")

            path = _diagnostic_log_path().with_name("last_scan_debug.png")
            temp_path = path.with_suffix(".tmp.png")
            image.save(temp_path, format="PNG")
            temp_path.replace(path)
            return path
        except Exception:
            logging.exception("Could not save annotated screen frame")
            return None

    def _pause_for_terminal_state(
        self, terminal, *, click_suppressed: bool = False,
    ) -> None:
        terminal_kind, recognized_text, bounds = terminal
        self._paused.set()
        self._auto_battle_pending = False
        self._auto_battle_stage = None
        self._auto_battle_due_at = None
        self._auto_battle_deadline = None
        self._waiting_transition = False
        self._last_choice_signature = None
        self._click_sent_at = None
        if terminal_kind == "defeat":
            message = "Обнаружено «ПОРАЖЕНИЕ» • автоматизация остановлена"
        else:
            message = "Обнаружен красный статус «МЁРТВ» • автоматизация остановлена"
        if click_suppressed:
            message += " • клик «ОК» отменён"
        logging.warning(
            "%s: OCR=%r bounds=%s; no further clicks will be sent",
            message, recognized_text, bounds,
        )
        self.on_countdown(None)
        self.on_state("paused")
        self.on_status(message)

    def _move_and_click(
        self, *, screenshot, result: ScanResult, target_pixel: tuple[int, int],
        screen_size: tuple[int, int] | None, mac_display, pyautogui, label: str,
        target_is_screen_coordinate: bool = False,
    ) -> tuple[int, int]:
        if mac_display is not None:
            target_global = mac_display.pixel_to_global(target_pixel)
            x, y = target_global
            debug_target = target_pixel
            debug_screen_size = None
        else:
            if screen_size is None:
                raise RuntimeError("Неизвестен размер экрана для преобразования координат")
            if target_is_screen_coordinate:
                x, y = target_pixel
            else:
                x = round(target_pixel[0] * screen_size[0] / max(1, screenshot.width))
                y = round(target_pixel[1] * screen_size[1] / max(1, screenshot.height))
            debug_target = (x, y)
            debug_screen_size = screen_size

        debug_path = self._save_scan_debug(
            screenshot, result, debug_target, debug_screen_size
        )
        self.on_status(f"{label} • цель {x},{y}")

        if mac_display is not None:
            mac_display.move_to(
                (x, y), duration=0.06,
                should_abort=lambda: self._paused.is_set() or self._stop.is_set(),
            )
            if self._paused.is_set() or self._stop.is_set():
                return mac_display.position()
            time.sleep(0.01)
            actual_position = mac_display.position()
        else:
            if pyautogui is None:
                raise RuntimeError("Модуль управления мышью недоступен")
            pyautogui.moveTo(
                x, y, duration=0.06, tween=pyautogui.easeInOutQuad
            )
            time.sleep(0.01)
            actual_position = tuple(pyautogui.position())

        delta = (abs(actual_position[0] - x), abs(actual_position[1] - y))
        logging.info(
            "Pointer after move: actual=%s expected=(%s,%s) delta=%s; action=%s; debug=%s",
            actual_position, x, y, delta, label, debug_path,
        )
        if max(delta) > 12:
            raise RuntimeError(
                "Курсор не совпал с целью после преобразования координат экрана. "
                f"Ожидалось=({x}, {y}), фактически={actual_position}, расхождение={delta}. "
                f"Диагностика: {debug_path}"
            )

        if not self._paused.is_set() and not self._stop.is_set():
            if mac_display is not None:
                mac_display.click(actual_position)
            else:
                pyautogui.click(button="left")
            logging.info("Click dispatched at %s for %s", actual_position, label)
            self.on_status(f"{label} • клик отправлен")
        return actual_position

    def _run(self) -> None:

        pyautogui = None
        mac_display = None
        terminal_executor = None
        terminal_future = None
        try:
            if sys.platform == "darwin":


                mac_display = MacMainDisplayController()
                screenshot = mac_display.capture()
                logging.info("macOS preflight capture succeeded: %s", mac_display.description)
                display_kind = "встроенный экран MacBook" if mac_display.is_builtin else "внешний монитор"
                self.on_status(
                    f"Захват игры: основной дисплей macOS — {display_kind}, "
                    f"{mac_display.pixel_width}×{mac_display.pixel_height} px"
                )
            else:
                import pyautogui as _pyautogui
                pyautogui = _pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.PAUSE = 0.005
                screenshot = pyautogui.screenshot()

            last_ocr_warning = 0.0
            last_no_button_notice = 0.0
            last_claim_diagnostic = 0.0
            next_terminal_check = 0.0
            terminal_executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="ChaosTerminalOCR"
            )
            while not self._stop.is_set():
                if self._paused.is_set():
                    self._stop.wait(0.04)
                    continue

                if terminal_future is not None and terminal_future.done():
                    try:
                        terminal = terminal_future.result()
                    except Exception:
                        logging.exception("Background terminal-state OCR failed")
                        terminal = None
                    terminal_future = None
                    if terminal is not None:
                        self._pause_for_terminal_state(terminal)
                        continue

                now = time.monotonic()
                if self._auto_battle_pending:
                    if self._auto_battle_due_at and now < self._auto_battle_due_at:
                        delay = self._auto_battle_due_at - now
                    else:
                        delay = random.uniform(0.015, 0.035)
                else:
                    delay = random.uniform(0.025, 0.05)
                deadline = time.monotonic() + delay
                self.on_countdown(delay)
                while not self._stop.is_set() and not self._paused.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._stop.wait(min(0.01, remaining))
                if self._stop.is_set():
                    break
                if self._paused.is_set():
                    self.on_countdown(None)
                    continue

                self.on_countdown(0.0)
                if not self.recognizer.refresh():
                    now = time.monotonic()
                    if now - last_ocr_warning > 5:
                        missing = ", ".join(self.recognizer.missing_files)
                        self.on_state("waiting_ocr")
                        self.on_status(f"Жду OCR: {missing}")
                        last_ocr_warning = now
                    continue

                self.on_state("running")
                try:
                    if mac_display is not None:
                        screenshot = mac_display.capture()
                        screen_size = None
                    else:
                        assert pyautogui is not None
                        screenshot = pyautogui.screenshot()
                        screen_size = tuple(pyautogui.size())

                    now = time.monotonic()
                    if terminal_future is None and now >= next_terminal_check:
                        next_terminal_check = now + 0.90
                        terminal_future = terminal_executor.submit(
                            self.recognizer.detect_terminal_state, screenshot.copy()
                        )

                    detect_claim = (
                        self._auto_battle_pending
                        and self._auto_battle_stage == "claim"
                    )
                    scan_mode = (
                        self._auto_battle_stage
                        if self._auto_battle_pending and self._auto_battle_stage
                        else "choices"
                    )
                    result = self.recognizer.scan(
                        screenshot, detect_claim=detect_claim, mode=scan_mode
                    )
                    if (
                        detect_claim
                        and self._auto_battle_due_at is not None
                        and time.monotonic() >= self._auto_battle_due_at
                    ):
                        self._auto_battle_due_at = None
                        logging.info("Initial Claim screenshot completed after the 1-second delay")
                    logging.debug(
                        "Screen scan: frame=%sx%s logical_screen=%s target_display=%s attack_buttons=%s elements=%s",
                        screenshot.width, screenshot.height, screen_size,
                        mac_display.description if mac_display else "PyAutoGUI default",
                        [(m.x, m.y, m.width, m.height, m.score) for m in result.attack_buttons],
                        {key: [(m.x, m.y, m.width, m.height, round(m.score, 2)) for m in matches]
                         for key, matches in result.element_matches.items()},
                    )
                    if result.auto_battle_buttons:
                        logging.info(
                            "Auto-battle detected: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.auto_battle_buttons],
                        )
                    if result.ok_buttons:
                        logging.info(
                            "OK text detected anywhere on screen: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.ok_buttons],
                        )
                    if result.activate_buttons:
                        logging.info(
                            "Activate text detected anywhere on screen: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.activate_buttons],
                        )
                    if result.claim_buttons:
                        logging.info(
                            "Claim text detected anywhere on screen: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.claim_buttons],
                        )
                    if result.enter_battle_buttons:
                        logging.info(
                            "Enter battle text detected anywhere on screen: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.enter_battle_buttons],
                        )
                    if result.ok_anywhere_buttons:
                        logging.info(
                            "Green OK button detected anywhere on screen: %s",
                            [(m.x, m.y, m.width, m.height, round(m.score, 2))
                             for m in result.ok_anywhere_buttons],
                        )

                    if self._auto_battle_pending:
                        now = time.monotonic()
                        stage = self._auto_battle_stage or "auto"

                        if stage == "enter_battle":
                            if result.enter_battle_buttons:
                                self.on_status(
                                    "«В бой!» обнаружена • проверяю свежий кадр"
                                )
                                if self._stop.wait(0.08) or self._paused.is_set():
                                    continue

                                if mac_display is not None:
                                    screenshot = mac_display.capture()
                                else:
                                    assert pyautogui is not None
                                    screenshot = pyautogui.screenshot()

                                result = self.recognizer.scan(screenshot, mode="enter_battle")
                                if not result.enter_battle_buttons:
                                    logging.info(
                                        "В бой! moved or disappeared during the 0.08-second settle; "
                                        "waiting for a fresh detection"
                                    )
                                    self.on_status(
                                        "Обновляю поиск «В бой!» после задержки"
                                    )
                                    continue

                                enter_button = result.enter_battle_buttons[0]
                                logging.info(
                                    "Fresh В бой! frame captured after 0.15-second settle; "
                                    "selected bounds=(%s,%s,%s,%s)",
                                    enter_button.x, enter_button.y,
                                    enter_button.width, enter_button.height,
                                )
                                self.on_status("Найдена кнопка «В бой!» на свежем кадре")
                                self._move_and_click(
                                    screenshot=screenshot,
                                    result=result,
                                    target_pixel=enter_button.center,
                                    screen_size=screen_size,
                                    mac_display=mac_display,
                                    pyautogui=pyautogui,
                                    label="В бой!",
                                )
                                if self._paused.is_set() or self._stop.is_set():
                                    continue
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                self._waiting_transition = False
                                self._last_choice_signature = None
                                self._click_sent_at = None
                                logging.info("Enter battle button clicked; searching for dungeon choices")
                                self.on_status("«В бой!» нажато • ищу варианты «Напасть»")
                                continue

                            if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                debug_path = self._save_scan_debug(screenshot, result)
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                raise RuntimeError(
                                    "Не удалось найти кнопку «В бой!» за 30 секунд. "
                                    f"Диагностика: {debug_path}"
                                )
                            self.on_status("Ищу «В бой!» по всему экрану…")
                            continue

                        if stage == "auto":
                            if result.attack_buttons:
                                if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                    debug_path = self._save_scan_debug(screenshot, result)
                                    self._auto_battle_pending = False
                                    self._auto_battle_stage = None
                                    self._auto_battle_due_at = None
                                    self._auto_battle_deadline = None
                                    self._waiting_transition = False
                                    self._click_sent_at = None
                                    raise RuntimeError(
                                        "После нажатия «Напасть» игровой экран не перешёл к бою. "
                                        f"Кнопка «Автобой» не обнаружена. Диагностика: {debug_path}"
                                    )
                                self.on_status("Ожидаю перехода на экран боя…")
                                continue

                            if result.auto_battle_buttons:
                                auto_button = max(
                                    result.auto_battle_buttons,
                                    key=lambda item: (item.score, item.center[1], item.center[0]),
                                )
                                self.on_status("Найдена кнопка «Автобой»")
                                self._move_and_click(
                                    screenshot=screenshot,
                                    result=result,
                                    target_pixel=auto_button.center,
                                    screen_size=screen_size,
                                    mac_display=mac_display,
                                    pyautogui=pyautogui,
                                    label="Автобой",
                                )
                                if self._paused.is_set() or self._stop.is_set():
                                    continue
                                self._auto_battle_stage = "ok"
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = time.monotonic() + 180.0
                                self._click_sent_at = None
                                logging.info("Auto-battle button clicked; waiting for OK anywhere on screen")
                                self.on_status("«Автобой» нажато • ищу «ОК» по всему экрану")
                                continue

                            if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                debug_path = self._save_scan_debug(screenshot, result)
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                self._waiting_transition = False
                                self._click_sent_at = None
                                raise RuntimeError(
                                    "Не удалось найти кнопку «Автобой» в правой нижней части экрана. "
                                    f"Диагностика: {debug_path}"
                                )
                            self.on_status("Жду появления кнопки «Автобой»…")
                            continue

                        if stage == "ok":
                            if result.ok_buttons:
                                # Re-capture and re-detect the OK control immediately
                                # before moving the mouse. This avoids clicking a stale
                                # location when the result panel shifts or animates.
                                if mac_display is not None:
                                    screenshot = mac_display.capture()
                                else:
                                    assert pyautogui is not None
                                    screenshot = pyautogui.screenshot()
                                    screen_size = tuple(pyautogui.size())

                                fresh_result = self.recognizer.scan(
                                    screenshot, mode="ok"
                                )
                                if not fresh_result.ok_buttons:
                                    logging.info(
                                        "OK target was not present on the fresh frame; "
                                        "discarding stale target and scanning again"
                                    )
                                    self.on_status(
                                        "Проверяю новое положение кнопки «ОК»…"
                                    )
                                    continue

                                result = fresh_result
                                ok_button = result.ok_buttons[0]
                                logging.info(
                                    "Fresh OK target confirmed: bounds=(%s,%s,%s,%s) "
                                    "center=%s green_candidates=%s",
                                    ok_button.x, ok_button.y,
                                    ok_button.width, ok_button.height,
                                    ok_button.center,
                                    [(m.x, m.y, m.width, m.height)
                                     for m in result.green_button_candidates],
                                )

                                try:
                                    terminal = self.recognizer.detect_terminal_state(
                                        screenshot, strict=True
                                    )
                                except Exception as exc:
                                    self._paused.set()
                                    self._auto_battle_pending = False
                                    self._auto_battle_stage = None
                                    self._auto_battle_due_at = None
                                    self._auto_battle_deadline = None
                                    self._waiting_transition = False
                                    self._last_choice_signature = None
                                    self._click_sent_at = None
                                    message = (
                                        "Не удалось проверить экран на «ПОРАЖЕНИЕ»/«МЁРТВ» "
                                        "• клик «ОК» отменён, автоматизация остановлена"
                                    )
                                    logging.exception(
                                        "OK click blocked because terminal-state verification failed: %s",
                                        exc,
                                    )
                                    self.on_countdown(None)
                                    self.on_state("paused")
                                    self.on_status(message)
                                    continue
                                if terminal is not None:
                                    self._pause_for_terminal_state(
                                        terminal, click_suppressed=True
                                    )
                                    continue

                                self.on_status("Кнопка «ОК» подтверждена на свежем снимке")
                                self._move_and_click(
                                    screenshot=screenshot,
                                    result=result,
                                    target_pixel=ok_button.center,
                                    screen_size=screen_size,
                                    mac_display=mac_display,
                                    pyautogui=pyautogui,
                                    label="ОК",
                                )
                                if self._paused.is_set() or self._stop.is_set():
                                    continue

                                self._completed_cycles += 1
                                logging.info(
                                    "Cycle completed: %s/5",
                                    self._completed_cycles,
                                )

                                if self._completed_cycles >= 5:
                                    self._auto_battle_stage = "activate"
                                    self._auto_battle_deadline = time.monotonic() + 30.0
                                    logging.info(
                                        "Five battles completed; waiting for Activate"
                                    )
                                    self.on_status(
                                        "Пять боёв завершено • ищу «Активировать»"
                                    )
                                else:
                                    completed = self._completed_cycles
                                    self._auto_battle_stage = "enter_battle"
                                    self._auto_battle_deadline = time.monotonic() + 30.0
                                    self._waiting_transition = False
                                    self._last_choice_signature = None
                                    self._click_sent_at = None
                                    self.on_status(
                                        f"Цикл {completed}/5 завершён • ищу «В бой!» для следующего боя"
                                    )
                                continue

                            if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                debug_path = self._save_scan_debug(screenshot, result)
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                self._waiting_transition = False
                                self._click_sent_at = None
                                raise RuntimeError(
                                    "После нажатия «Автобой» не появилась кнопка «ОК» "
                                    f"за 180 секунд. Диагностика: {debug_path}"
                                )
                            self.on_status("Ищу «ОК» по всему экрану…")
                            continue

                        if stage == "activate":
                            if result.activate_buttons:
                                activate_label = max(
                                    result.activate_buttons,
                                    key=lambda item: (item.score, item.width * item.height),
                                )
                                activate_button = self.recognizer._find_activate_button(
                                    screenshot, activate_label
                                )
                                if activate_button is None:
                                    self.on_status(
                                        "Надпись «Активировать» найдена • уточняю положение самой кнопки"
                                    )
                                    continue

                                activate_target = activate_button.center
                                logging.info(
                                    "Activate label detected at %s; actual green button center=%s",
                                    activate_label.center, activate_target,
                                )
                                self.on_status("Найдена кнопка «Активировать»")
                                self._move_and_click(
                                    screenshot=screenshot,
                                    result=result,
                                    target_pixel=activate_target,
                                    screen_size=screen_size,
                                    mac_display=mac_display,
                                    pyautogui=pyautogui,
                                    label="Активировать",
                                )
                                if self._paused.is_set() or self._stop.is_set():
                                    continue
                                self._auto_battle_stage = "claim"
                                self._auto_battle_due_at = time.monotonic() + 2.0
                                self._auto_battle_deadline = time.monotonic() + 32.0
                                logging.info(
                                    "Activate clicked; waiting 1 second before the first Claim screenshot"
                                )
                                self.on_status(
                                    "«Активировать» нажато • жду 1 секунду перед снимком «Забрать»"
                                )
                                continue

                            if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                debug_path = self._save_scan_debug(screenshot, result)
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                self._waiting_transition = False
                                self._click_sent_at = None
                                raise RuntimeError(
                                    "После пятого боя не найдена кнопка «Активировать» "
                                    f"за 30 секунд. Диагностика: {debug_path}"
                                )
                            self.on_status("Ищу «Активировать» по всему экрану…")
                            continue

                        if stage == "claim":
                            if result.claim_buttons:
                                claim_button = max(
                                    result.claim_buttons,
                                    key=lambda item: (item.score, item.center[1], item.center[0]),
                                )
                                self.on_status("Найдена кнопка «Забрать»")
                                self._move_and_click(
                                    screenshot=screenshot,
                                    result=result,
                                    target_pixel=claim_button.center,
                                    screen_size=screen_size,
                                    mac_display=mac_display,
                                    pyautogui=pyautogui,
                                    label="Забрать",
                                )
                                if self._paused.is_set() or self._stop.is_set():
                                    continue
                                self._completed_cycles = 0
                                self._auto_battle_stage = "enter_battle"
                                self._auto_battle_due_at = time.monotonic() + 1.0
                                self._auto_battle_deadline = time.monotonic() + 31.0
                                self._waiting_transition = False
                                self._last_choice_signature = None
                                self._click_sent_at = None
                                logging.info(
                                    "Claim clicked; waiting 2 seconds before taking the next screenshot "
                                    "and searching for В бой!"
                                )
                                self.on_status(
                                    "«Забрать» нажато • жду 2 секунды перед следующим действием"
                                )
                                continue

                            if self._auto_battle_deadline and now >= self._auto_battle_deadline:
                                debug_path = self._save_scan_debug(screenshot, result)
                                self._auto_battle_pending = False
                                self._auto_battle_stage = None
                                self._auto_battle_due_at = None
                                self._auto_battle_deadline = None
                                self._waiting_transition = False
                                self._click_sent_at = None
                                raise RuntimeError(
                                    "После пятого боя не появилась кнопка «Забрать» "
                                    f"за 30 секунд. Диагностика: {debug_path}"
                                )
                            self.on_status(
                                "Ищу «Забрать»: проверяю текст и зелёную кнопку в окне награды…"
                            )
                            if now - last_claim_diagnostic >= 1.5:
                                debug_path = self._save_scan_debug(screenshot, result)
                                logging.warning(
                                    "Claim is not clickable yet: raw_ocr=%s selected_targets=%s "
                                    "green_contours=%s debug=%s",
                                    [(m.x, m.y, m.width, m.height, round(m.score, 2))
                                     for m in result.claim_text_matches],
                                    [(m.x, m.y, m.width, m.height)
                                     for m in result.claim_buttons],
                                    [(m.x, m.y, m.width, m.height)
                                     for m in result.green_button_candidates],
                                    debug_path,
                                )
                                last_claim_diagnostic = now
                            continue

                        raise RuntimeError(f"Неизвестный этап автоматизации: {stage}")

                    if self._waiting_transition:
                        if not result.attack_buttons:
                            self._waiting_transition = False
                            self._last_choice_signature = None
                            self._click_sent_at = None
                            self.on_status("Экран изменился — ищу следующий выбор")
                            continue
                        current_signature = self._choice_signature(result)
                        if current_signature == self._last_choice_signature:
                            if self._click_sent_at and time.monotonic() - self._click_sent_at > 8.0:
                                self._paused.set()
                                message = (
                                    "После клика экран не изменился. Автовыбор поставлен на паузу. "
                                    "Проверь, что игра открыта на выбранном основном мониторе, "
                                    "и разрешение Accessibility для Terminal/Python."
                                    f" Последний диагностический снимок: {_diagnostic_log_path().with_name('last_scan_debug.png')}"
                                )
                                logging.warning(message)
                                self.on_state("paused")
                                self.on_status(message)
                                self.on_error(message)
                                self._click_sent_at = None
                            continue
                        self._waiting_transition = False
                        self._click_sent_at = None

                    decision = choose_decision(result, self.get_order(), screen_size)
                    if decision is None:
                        now = time.monotonic()
                        if result.element_matches and not result.attack_buttons and now - last_no_button_notice > 4:
                            self.on_status(
                                "Стихия распознана, но кнопка «Напасть» не найдена. "
                                "Проверь масштаб/расположение игрового окна."
                            )
                            debug_path = self._save_scan_debug(screenshot, result)
                            logging.warning("No attack button detected. Debug frame: %s", debug_path)
                            last_no_button_notice = now
                        continue
                    if self._paused.is_set() or self._stop.is_set():
                        continue

                    self._move_and_click(
                        screenshot=screenshot,
                        result=result,
                        target_pixel=decision.target,
                        screen_size=screen_size,
                        mac_display=mac_display,
                        pyautogui=pyautogui,
                        label=decision.label,
                        target_is_screen_coordinate=True,
                    )
                    if self._paused.is_set() or self._stop.is_set():
                        continue
                    self._waiting_transition = True
                    self._last_choice_signature = self._choice_signature(result)
                    self._click_sent_at = time.monotonic()
                    self._auto_battle_pending = True
                    self._auto_battle_stage = "auto"
                    auto_battle_delay = random.uniform(0.02, 0.07)
                    self._auto_battle_due_at = self._click_sent_at + auto_battle_delay
                    self._auto_battle_deadline = self._auto_battle_due_at + 10.0
                    self.on_countdown(auto_battle_delay)
                    self.on_status(
                        f"«Напасть» нажато • ищу «Автобой» через {auto_battle_delay:.1f} с"
                    )
                    logging.info(
                        "Attack selected; auto-battle search scheduled after %.3f seconds",
                        auto_battle_delay,
                    )
                except Exception as exc:
                    logging.exception("Screen capture, OCR, or input action failed")
                    self._paused.set()
                    message = f"Автовыбор поставлен на паузу из-за ошибки: {exc}"
                    self.on_status(message)
                    self.on_state("paused")
                    self.on_error(message)

        except Exception as exc:
            self._report_fatal(f"Не удалось запустить автоматизацию: {exc}")
        finally:
            if terminal_executor is not None:
                terminal_executor.shutdown(wait=False, cancel_futures=True)
            self._auto_battle_pending = False
            self._auto_battle_stage = None
            self._auto_battle_due_at = None
            self._auto_battle_deadline = None
            with self._lock:
                self._running = False
            self.on_countdown(None)
            if not self._last_error and not self._stop.is_set():
                self.on_status("Автоматизация завершена")
                self.on_state("stopped")
